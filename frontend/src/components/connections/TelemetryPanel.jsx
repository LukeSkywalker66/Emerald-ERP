import React, { useCallback, useState } from 'react';
import { Activity, AlertCircle, BarChart3, Loader, X } from 'lucide-react';
import connectionsService from '@/services/connections.service';

/**
 * Telemetría / consumos (InfluxDB vía Oráculo).
 *
 * Refactor del botón "Cargar Historial de Tráfico y Sesiones" del Beholder,
 * separado en su propio panel: navegación por períodos, resumen (total/pico)
 * y gráfico de descarga/subida. El gráfico es SVG puro (sin dependencias).
 */

const RANGES = [
  ['15m', '15 min'],
  ['24h', '24 h'],
  ['7d', '7 días'],
  ['30d', '30 días'],
];

const RANGE_MS = {
  '15m': 15 * 60 * 1000,
  '24h': 24 * 60 * 60 * 1000,
  '7d': 7 * 24 * 60 * 60 * 1000,
  '30d': 30 * 24 * 60 * 60 * 1000,
};

function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
  const val = n / Math.pow(1024, i);
  return `${val.toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
}

/**
 * Arma una serie con relleno de ceros en el lapso pedido. Agrupa en buckets y
 * promedia los Mbps por bucket (corrige el bug del Beholder, que sumaba tasas).
 */
function buildSeries(puntos, rango) {
  const bucketMs =
    rango === '15m' ? 60 * 1000
      : rango === '24h' ? 5 * 60 * 1000
        : rango === '7d' ? 30 * 60 * 1000
          : 2 * 60 * 60 * 1000;

  const rangeMs = RANGE_MS[rango] || 24 * 60 * 60 * 1000;
  const now = Date.now();
  const start = Math.floor((now - rangeMs) / bucketMs) * bucketMs;
  const end = Math.floor(now / bucketMs) * bucketMs;

  const slots = new Map();
  for (const t of puntos || []) {
    const ts = new Date(t.tiempo).getTime();
    if (Number.isNaN(ts)) continue;
    const slot = Math.floor(ts / bucketMs) * bucketMs;
    const cur = slots.get(slot) || { d: 0, s: 0, n: 0 };
    cur.d += Number(t.descarga_mbps) || 0;
    cur.s += Number(t.subida_mbps) || 0;
    cur.n += 1;
    slots.set(slot, cur);
  }

  const labels = [];
  const descarga = [];
  const subida = [];
  const longRange = rango === '7d' || rango === '30d';

  for (let slot = start; slot <= end; slot += bucketMs) {
    const d = new Date(slot);
    labels.push(
      longRange
        ? d.toLocaleDateString('es-AR', { day: '2-digit', month: '2-digit' })
        : d.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit' })
    );
    const v = slots.get(slot);
    descarga.push(v && v.n ? Number((v.d / v.n).toFixed(2)) : 0);
    subida.push(v && v.n ? Number((v.s / v.n).toFixed(2)) : 0);
  }

  return { labels, descarga, subida };
}

function AreaChart({ labels, series }) {
  const width = 760;
  const height = 240;
  const padL = 46;
  const padR = 12;
  const padT = 14;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  let max = 0;
  series.forEach((s) => s.data.forEach((v) => { if (v > max) max = v; }));
  if (max <= 0) max = 1;

  const x = (i) => (labels.length <= 1 ? padL + plotW / 2 : padL + (i / (labels.length - 1)) * plotW);
  const y = (v) => padT + plotH - (v / max) * plotH;

  const buildLine = (data) =>
    data.map((v, i) => `${i === 0 ? 'M' : 'L'} ${x(i).toFixed(2)} ${y(v).toFixed(2)}`).join(' ');

  const buildArea = (data) => {
    if (!data.length) return '';
    return `${buildLine(data)} L ${x(data.length - 1).toFixed(2)} ${(padT + plotH).toFixed(2)} L ${x(0).toFixed(2)} ${(padT + plotH).toFixed(2)} Z`;
  };

  const labelStep = Math.max(1, Math.floor(labels.length / 6));

  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="w-full" role="img" aria-label="Gráfico de consumo">
      {[0, 0.25, 0.5, 0.75, 1].map((g) => {
        const gy = padT + plotH - g * plotH;
        return (
          <g key={g}>
            <line x1={padL} y1={gy} x2={width - padR} y2={gy} stroke="#3f3f46" strokeWidth="1" />
            <text x={padL - 6} y={gy + 3} textAnchor="end" fontSize="10" fill="#71717a">
              {(max * g).toFixed(1)}
            </text>
          </g>
        );
      })}

      {series.map((s) => (
        <g key={s.name}>
          <path d={buildArea(s.data)} fill={s.fill} />
          <path d={buildLine(s.data)} fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
        </g>
      ))}

      {labels.map((l, i) => {
        if (i % labelStep !== 0 && i !== labels.length - 1) return null;
        return (
          <text key={i} x={x(i)} y={height - 8} textAnchor="middle" fontSize="10" fill="#71717a">
            {l}
          </text>
        );
      })}
    </svg>
  );
}

function SummaryCard({ label, value, tone }) {
  return (
    <div className="p-3 rounded-lg bg-zinc-800/50 border border-zinc-700/60">
      <p className="text-xs text-zinc-400">{label}</p>
      <p className={`font-bold text-sm mt-0.5 ${tone}`}>{value}</p>
    </div>
  );
}

export default function TelemetryPanel({ pppoe }) {
  const [open, setOpen] = useState(false);
  const [rango, setRango] = useState('15m');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [puntos, setPuntos] = useState([]);
  const [resumen, setResumen] = useState(null);

  const load = useCallback(
    async (nextRango) => {
      setLoading(true);
      setError(null);
      try {
        const data = await connectionsService.getTrafficSeries(pppoe, nextRango);
        setPuntos(data?.puntos ?? []);
        setResumen(data?.resumen ?? null);
      } catch (err) {
        setError(err?.response?.data?.detail || err?.message || 'No se pudo cargar la telemetría.');
        setPuntos([]);
        setResumen(null);
      } finally {
        setLoading(false);
      }
    },
    [pppoe]
  );

  const openPanel = () => {
    setOpen(true);
    load(rango);
  };

  const changeRange = (next) => {
    setRango(next);
    load(next);
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={openPanel}
        className="w-full px-4 py-3 rounded-lg bg-gradient-to-r from-emerald-600 to-emerald-700 hover:from-emerald-700 hover:to-emerald-800 text-white shadow-md transition-all active:scale-[0.99] text-left"
      >
        <span className="flex items-center gap-2 font-semibold text-sm">
          <BarChart3 size={16} /> Ver consumos / telemetría
        </span>
        <span className="text-xs block mt-0.5 text-emerald-100/80">
          Gráfico de descarga y subida con navegación por períodos
        </span>
      </button>
    );
  }

  const { labels, descarga, subida } = buildSeries(puntos, rango);
  const hasData = descarga.some((v) => v > 0) || subida.some((v) => v > 0);

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm font-semibold text-white flex items-center gap-2">
          <Activity size={15} className="text-emerald-300" /> Consumos / telemetría
        </p>
        <div className="flex items-center gap-2">
          <div className="flex gap-1 flex-wrap">
            {RANGES.map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => changeRange(value)}
                disabled={loading}
                className={`px-2.5 py-1 rounded text-xs font-medium transition-colors ${
                  rango === value ? 'bg-emerald-600 text-white' : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'
                } disabled:opacity-50`}
              >
                {label}
              </button>
            ))}
          </div>
          <button type="button" onClick={() => setOpen(false)} className="text-zinc-500 hover:text-zinc-300">
            <X size={16} />
          </button>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center py-10 text-zinc-400 text-sm">
          <Loader size={18} className="animate-spin mr-2" /> Cargando telemetría...
        </div>
      )}

      {error && !loading && (
        <div className="p-3 rounded-lg border border-rose-800/50 bg-rose-950/30 text-rose-200 text-sm flex gap-2">
          <AlertCircle size={16} className="flex-shrink-0" /> {error}
        </div>
      )}

      {!loading && !error && resumen && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          <SummaryCard label="Total descargado" value={formatBytes(resumen.total_descarga_bytes)} tone="text-emerald-300" />
          <SummaryCard label="Total subido" value={formatBytes(resumen.total_subida_bytes)} tone="text-blue-300" />
          <SummaryCard label="Pico descarga" value={`${(resumen.pico_descarga_mbps ?? 0).toFixed(2)} Mbps`} tone="text-emerald-300" />
          <SummaryCard label="Pico subida" value={`${(resumen.pico_subida_mbps ?? 0).toFixed(2)} Mbps`} tone="text-blue-300" />
        </div>
      )}

      {!loading && !error && hasData && (
        <div className="rounded-lg border border-zinc-800 bg-zinc-950/50 p-3">
          <AreaChart
            labels={labels}
            series={[
              { name: 'Descarga', color: '#10b981', fill: 'rgba(16,185,129,0.15)', data: descarga },
              { name: 'Subida', color: '#3b82f6', fill: 'rgba(59,130,246,0.15)', data: subida },
            ]}
          />
          <div className="flex items-center gap-4 mt-1 text-xs text-zinc-400">
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-full bg-emerald-500" /> Descarga (Mbps)
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded-full bg-blue-500" /> Subida (Mbps)
            </span>
          </div>
        </div>
      )}

      {!loading && !error && !hasData && (
        <p className="text-sm text-zinc-500">Sin registros de tráfico para este período.</p>
      )}
    </div>
  );
}
