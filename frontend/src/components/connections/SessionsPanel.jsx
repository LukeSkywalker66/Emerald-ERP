import React, { useCallback, useState } from 'react';
import { AlertCircle, History, Loader, X } from 'lucide-react';
import connectionsService from '@/services/connections.service';

/**
 * Historial de sesiones PPPoE (Graylog vía Oráculo).
 *
 * Refactor de la tabla de sesiones del Beholder: seguimiento del usuario PPPoE
 * con IPs, tiempos de inicio/fin, duración, router, MAC y motivo de desconexión.
 */

function formatDateTime(iso) {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleString('es-AR', {
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso || '—';
  }
}

export default function SessionsPanel({ pppoe }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [sesiones, setSesiones] = useState([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await connectionsService.getSessionHistory(pppoe, 20);
      setSesiones(data || []);
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'No se pudo cargar el historial de sesiones.');
      setSesiones([]);
    } finally {
      setLoading(false);
    }
  }, [pppoe]);

  const openPanel = () => {
    setOpen(true);
    load();
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={openPanel}
        className="w-full px-4 py-3 rounded-lg bg-gradient-to-r from-blue-600 to-blue-700 hover:from-blue-700 hover:to-blue-800 text-white shadow-md transition-all active:scale-[0.99] text-left"
      >
        <span className="flex items-center gap-2 font-semibold text-sm">
          <History size={16} /> Historial de sesiones
        </span>
        <span className="text-xs block mt-0.5 text-blue-100/80">
          Seguimiento del PPPoE: IPs y duración de cada sesión
        </span>
      </button>
    );
  }

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 space-y-3">
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm font-semibold text-white flex items-center gap-2">
          <History size={15} className="text-blue-300" /> Historial de sesiones ({sesiones.length})
        </p>
        <button type="button" onClick={() => setOpen(false)} className="text-zinc-500 hover:text-zinc-300">
          <X size={16} />
        </button>
      </div>

      {loading && (
        <div className="flex items-center justify-center py-10 text-zinc-400 text-sm">
          <Loader size={18} className="animate-spin mr-2" /> Cargando sesiones...
        </div>
      )}

      {error && !loading && (
        <div className="p-3 rounded-lg border border-rose-800/50 bg-rose-950/30 text-rose-200 text-sm flex gap-2">
          <AlertCircle size={16} className="flex-shrink-0" /> {error}
        </div>
      )}

      {!loading && !error && sesiones.length === 0 && (
        <p className="text-sm text-zinc-500">Sin sesiones registradas.</p>
      )}

      {!loading && !error && sesiones.length > 0 && (
        <div className="overflow-x-auto border border-zinc-800 rounded-lg">
          <table className="w-full text-xs">
            <thead>
              <tr className="bg-zinc-800/80 border-b border-zinc-700">
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">Inicio</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">Fin</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">Duración</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">Router</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">IP Cliente</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">MAC</th>
                <th className="px-3 py-2 text-left font-semibold text-emerald-300">Motivo</th>
              </tr>
            </thead>
            <tbody>
              {sesiones.map((s, idx) => (
                <tr key={idx} className="border-b border-zinc-800 hover:bg-zinc-800/40 transition-colors">
                  <td className="px-3 py-2 text-zinc-200 whitespace-nowrap">{formatDateTime(s.inicio)}</td>
                  <td className="px-3 py-2 text-zinc-200 whitespace-nowrap">
                    {s.fin ? formatDateTime(s.fin) : <span className="text-emerald-300">Activa actualmente</span>}
                  </td>
                  <td className="px-3 py-2 text-zinc-300 font-semibold whitespace-nowrap">{s.duracion || '—'}</td>
                  <td className="px-3 py-2 text-blue-300">{s.router || '—'}</td>
                  <td className="px-3 py-2 text-amber-300 font-mono">{s.ip_cliente || '—'}</td>
                  <td className="px-3 py-2 text-zinc-300 font-mono">{s.mac_address || '—'}</td>
                  <td className="px-3 py-2">
                    <span
                      className={`px-2 py-1 rounded text-xs font-semibold ${
                        s.razon_desconexion
                          ? 'bg-rose-900/50 text-rose-200'
                          : 'bg-emerald-900/50 text-emerald-200'
                      }`}
                    >
                      {s.razon_desconexion || 'Normal'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
