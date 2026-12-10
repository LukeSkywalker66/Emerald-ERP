import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Network,
  Search,
  Loader,
  MapPin,
  Wifi,
  AlertCircle,
  ChevronRight,
  Stethoscope,
} from 'lucide-react';
import ticketsService from '@/services/tickets.service';

export default function ConnectionsPage() {
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [searched, setSearched] = useState(false);

  const handleSearch = async () => {
    const term = query.trim();
    if (!term) return;
    setLoading(true);
    setError(null);
    setSearched(true);
    try {
      const data = await ticketsService.searchConnections(term, { source: 'local' });
      setResults(data || []);
      if (!data || data.length === 0) {
        setError('No se encontraron conexiones para esa búsqueda.');
      }
    } catch (err) {
      setError(err?.message || 'Error al buscar conexiones');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-emerald-500/30 bg-emerald-500/10">
          <Stethoscope className="text-emerald-400" size={20} />
        </div>
        <div>
          <h1 className="text-2xl font-bold text-white">Diagnóstico de conexiones</h1>
          <p className="text-sm text-zinc-400">
            Consulta rápida de clientes y conexiones. Reemplaza a Beholder para diagnóstico diario.
          </p>
        </div>
      </div>

      <div className="flex gap-2">
        <div className="relative flex-1">
          <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleSearch()}
            placeholder="Nombre, DNI, usuario PPPoE o dirección..."
            className="w-full pl-9 pr-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder-zinc-500 focus:outline-none focus:border-emerald-500"
          />
        </div>
        <button
          type="button"
          onClick={handleSearch}
          disabled={loading || !query.trim()}
          className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-sm font-medium text-white"
        >
          {loading ? <Loader size={16} className="animate-spin" /> : <Search size={16} />}
          Buscar
        </button>
      </div>

      {error && (
        <div className="p-3 rounded-lg border border-rose-700/50 bg-rose-950/30 flex gap-2 text-rose-300 text-sm">
          <AlertCircle size={16} className="flex-shrink-0 mt-0.5" />
          <span>{error}</span>
        </div>
      )}

      {!searched && (
        <div className="rounded-xl border border-zinc-800/80 bg-zinc-950/60 p-6">
          <p className="text-zinc-300 text-sm">
            Buscá un cliente o conexión por nombre, DNI, PPPoE o dirección para ver su
            diagnóstico (ONT, servicio de TV, tickets abiertos).
          </p>
          <p className="text-xs text-zinc-500 mt-2">
            El modo consulta es de solo lectura. Para editar parámetros (TR-069 / TV) se
            debe vincular un ticket.
          </p>
        </div>
      )}

      {results.length > 0 && (
        <div className="space-y-2">
          {results.map((conn) => (
            <button
              key={conn.connection_id ?? `pppoe-${conn.pppoe_username}-${conn.router_ip ?? ''}`}
              type="button"
              onClick={() =>
                conn.source === 'pppoe' || conn.connection_id == null
                  ? navigate(
                      `/app/connections/pppoe/${encodeURIComponent(conn.pppoe_username)}/panel${
                        conn.router_ip ? `?routerIp=${encodeURIComponent(conn.router_ip)}` : ''
                      }`,
                    )
                  : navigate(`/app/connections/${conn.connection_id}/panel`)
              }
              className="w-full text-left p-3 rounded-lg border border-zinc-800 bg-zinc-900/40 hover:border-emerald-500/60 hover:bg-zinc-800 transition-colors flex items-center justify-between gap-3"
            >
              <div className="min-w-0">
                <p className="text-sm font-medium text-white truncate">
                  {conn.client_name || 'Cliente sin nombre'}
                  {conn.source === 'pppoe' && (
                    <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded bg-sky-950 text-sky-300 border border-sky-800">sin ISPCube</span>
                  )}
                </p>
                <p className="text-xs text-zinc-400 flex items-center gap-1 truncate">
                  <MapPin size={12} className="text-emerald-400 flex-shrink-0" />
                  {conn.installation_address || conn.address || 'Sin dirección'}
                </p>
                {conn.pppoe_username && (
                  <p className="text-xs text-zinc-500 font-mono flex items-center gap-1 truncate">
                    <Wifi size={12} className="text-zinc-500 flex-shrink-0" />
                    {conn.pppoe_username}
                  </p>
                )}
                {conn.node_name && (
                  <p className="text-xs text-zinc-500 flex items-center gap-1 truncate">
                    <Network size={12} className="text-zinc-500 flex-shrink-0" />
                    {conn.node_name}
                    {conn.router_ip ? ` · ${conn.router_ip}` : ''}
                    {conn.mac_address ? ` · ${conn.mac_address}` : ''}
                  </p>
                )}
              </div>
              <ChevronRight size={16} className="text-zinc-600 flex-shrink-0" />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
