import React, { useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeft,
  User,
  MapPin,
  Network,
  Wifi,
  Tv,
  Cpu,
  ClipboardList,
  Loader,
  AlertCircle,
  Lock,
  CheckCircle2,
  Info,
  Copy,
  Activity,
  Pencil,
  ChevronDown,
  RefreshCw,
  Zap,
} from 'lucide-react';
import connectionsService from '@/services/connections.service';
import tvAccountsService from '@/services/tvAccounts.service';
import TelemetryPanel from '@/components/connections/TelemetryPanel';
import SessionsPanel from '@/components/connections/SessionsPanel';

const OMCI_META = {
  integrated: {
    label: 'TR-069 integrado',
    box: 'border-emerald-700/50 bg-emerald-950/40 text-emerald-200',
  },
  provisionable: {
    label: 'Integrable vía OMCI',
    box: 'border-sky-700/50 bg-sky-950/40 text-sky-200',
  },
  unsupported: {
    label: 'No soporta OMCI (requiere visita técnica)',
    box: 'border-rose-700/50 bg-rose-950/40 text-rose-200',
  },
  no_profile: {
    label: 'Sin perfil OMCI para esta ONT',
    box: 'border-amber-700/50 bg-amber-950/40 text-amber-200',
  },
  unknown: {
    label: 'Sin datos de integración TR-069/OMCI',
    box: 'border-zinc-700 bg-zinc-900/60 text-zinc-400',
  },
};

const STATUS_TRAD = {
  Online: 'En línea',
  'Power fail': 'Problema de energía',
  LOS: 'Sin señal/sin luz',
  Offline: 'Fuera de línea',
  true: 'Conectado',
  false: 'Desconectado',
  Critical: 'Crítico - Luz muy alta',
  Warning: 'Advertencia - Luz alta',
  'Very good': 'Muy buena - Luz óptima',
};

function Section({ icon: Icon, title, children, action }) {
  return (
    <div className="rounded-xl border border-zinc-800/80 bg-zinc-900/40 p-4">
      <div className="flex items-center justify-between mb-2">
        <p className="text-xs text-zinc-500 uppercase tracking-wide flex items-center gap-2">
          <Icon size={14} className="text-emerald-300" />
          {title}
        </p>
        {action}
      </div>
      <div className="text-sm text-zinc-200">{children}</div>
    </div>
  );
}

function Field({ label, children }) {
  return (
    <div className="p-2 rounded bg-zinc-800/50">
      <p className="text-zinc-500 mb-1">{label}</p>
      <p className="text-zinc-200">{children ?? 'N/D'}</p>
    </div>
  );
}

const fmtBytes = (v) => {
  if (v == null || v === '') return '—';
  const n = Number(v);
  if (Number.isNaN(n)) return '—';
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)} KB`;
  return `${n} B`;
};

const ACTIONS = [
  ['set_ssid', 'Cambiar SSID'],
  ['set_wlan_password', 'Cambiar contraseña WiFi'],
  ['set_lan_port', 'Habilitar/deshabilitar puerto LAN'],
  ['set_wifi_channel', 'Cambiar canal/ancho WiFi'],
  ['block_mac', 'Bloquear MAC DHCP'],
  ['set_lease_time', 'Modificar lease time DHCP'],
  ['set_wan_vlan', 'Modificar VLAN WAN Internet'],
  ['set_wan_user', 'Modificar usuario WAN Internet'],
  ['set_wan_password', 'Modificar contraseña WAN Internet'],
  ['enable_remote_access', 'Acceso remoto a la ONT'],
  ['reboot', 'Reiniciar dispositivo'],
];

export default function ConnectionPanelPage() {
  const { connectionId, pppoe } = useParams();
  const isPppoe = Boolean(pppoe);
  const [searchParams] = useSearchParams();
  const ticketId = searchParams.get('ticketId');
  const routerIp = searchParams.get('routerIp') || searchParams.get('router_ip');
  const navigate = useNavigate();

  const [panel, setPanel] = useState(null);
  const [sessionInfo, setSessionInfo] = useState(null);
  const [ontLive, setOntLive] = useState(null);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [ontLiveLoading, setOntLiveLoading] = useState(false);
  const [tr069, setTr069] = useState(null);
  const [tr069Loading, setTr069Loading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [releasing, setReleasing] = useState(false);
  const [showOntDetail, setShowOntDetail] = useState(false);
  const [provisioning, setProvisioning] = useState(false);
  const [resolving, setResolving] = useState(false);

  // Edición (cola de cambios)
  const [editOpen, setEditOpen] = useState(false);
  const [selectedTicketId, setSelectedTicketId] = useState(ticketId || '');
  const [queue, setQueue] = useState([{ action: 'set_ssid', payloadJson: '{}' }]);
  const [sending, setSending] = useState(false);

  const loadTr069 = () => {
    if (isPppoe) {
      // TR-069 local no está disponible sin connection_id (fuente ISPCube).
      setTr069(null);
      setTr069Loading(false);
      return;
    }
    // Consulta profunda autónoma: siempre pide al CPE vía getParameterValues
    // (no se fía del caché) y relee el modelo. Es idempotente.
    setTr069Loading(true);
    connectionsService
      .refreshConnectionTr069(connectionId)
      .then(setTr069)
      .catch(() => setTr069(null))
      .finally(() => setTr069Loading(false));
  };

  const loadSession = () => {
    setSessionLoading(true);
    const sessionReq = isPppoe
      ? connectionsService.getConnectionSessionByPppoe(pppoe, routerIp)
      : connectionsService.getConnectionSession(connectionId);
    sessionReq
      .then(setSessionInfo)
      .catch(() => setSessionInfo(null))
      .finally(() => setSessionLoading(false));
  };

  const loadOntLive = () => {
    setOntLiveLoading(true);
    const ontReq = isPppoe
      ? connectionsService.getConnectionOntLiveByPppoe(pppoe)
      : connectionsService.getConnectionOntLive(connectionId);
    ontReq
      .then(setOntLive)
      .catch(() => setOntLive(null))
      .finally(() => setOntLiveLoading(false));
  };

  const loadLive = () => {
    // Sesión Mikrotik y óptica en vivo van por endpoints separados: la óptica
    // (SNMP directo a la OLT) puede tardar mucho y no debe bloquear a la sesión.
    loadSession();
    loadOntLive();
  };

  const load = () => {
    setLoading(true);
    setError(null);
    const panelReq = isPppoe
      ? connectionsService.getConnectionPanelByPppoe(pppoe, routerIp)
      : connectionsService.getConnectionPanel(connectionId);
    panelReq
      .then(setPanel)
      .catch((err) => setError(err?.response?.data?.detail || err.message || 'Error al cargar el panel'))
      .finally(() => setLoading(false));
    loadTr069();
    loadLive();
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectionId, pppoe]);

  const handleReleaseTv = async () => {
    if (!ticketId || !panel?.tv_account) return;
    setReleasing(true);
    try {
      await tvAccountsService.releaseTvAccount(panel.tv_account.id, Number(ticketId));
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al desasignar');
    } finally {
      setReleasing(false);
    }
  };

  const handleProvisionOmci = async () => {
    setProvisioning(true);
    setError(null);
    try {
      if (isPppoe) {
        await connectionsService.provisionOmciByPppoe(pppoe);
        const res = await connectionsService.getConnectionPanelByPppoe(pppoe, routerIp);
        setPanel(res);
      } else {
        await connectionsService.provisionOmci(connectionId);
        const res = await connectionsService.getConnectionPanel(connectionId);
        setPanel(res);
      }
      loadTr069();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al integrar la ONT vía OMCI');
    } finally {
      setProvisioning(false);
    }
  };

  const handleResolve = async () => {
    setResolving(true);
    setError(null);
    try {
      await connectionsService.resolvePppoe(pppoe, routerIp);
      const res = await connectionsService.getConnectionPanelByPppoe(pppoe, routerIp);
      setPanel(res);
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al actualizar la información');
      setResolving(false);
      return;
    }
    setResolving(false);
    // Refresca sesión y óptica por separado: la resolución recién persistida cambia
    // el router que usan ambas consultas.
    loadLive();
  };

  const copyText = () => {
    const c = panel?.client;
    const s = sessionInfo?.session;
    const ol = ontLive;
    const text = [
      `Cliente: ${c?.name ?? '-'}`,
      `Domicilio: ${c?.address ?? panel?.connection?.address ?? '-'}`,
      `PPPoE: ${panel?.connection?.pppoe_username ?? '-'}`,
      `Plan: ${panel?.plan?.name ?? '-'}`,
      `Nodo: ${panel?.node?.name ?? '-'}`,
      `Estado PPPoE: ${s?.active ? 'Conectado' : 'Desconectado'}`,
      `IP actual: ${s?.local_address ?? '-'}`,
      `Uptime: ${s?.uptime ?? '-'}`,
      `ONU s/n: ${panel?.ont?.serial_number ?? '-'}`,
      `ONU Estado: ${ol?.onu_state ?? '-'}`,
      `ONU Señal: ${ol?.rx_power_dbm != null ? `${ol.rx_power_dbm} dBm` : '-'}`,
    ].join('\n');
    navigator.clipboard?.writeText(text);
  };

  const updateQueueRow = (idx, field, value) => {
    setQueue((prev) => prev.map((row, i) => (i === idx ? { ...row, [field]: value } : row)));
  };

  const addQueueRow = () => setQueue((prev) => [...prev, { action: 'set_ssid', payloadJson: '{}' }]);
  const removeQueueRow = (idx) => setQueue((prev) => prev.filter((_, i) => i !== idx));

  const submitAction = async () => {
    if (!selectedTicketId) return;
    setSending(true);
    setError(null);
    try {
      const actions = queue.map((row) => {
        let payload = {};
        try {
          payload = JSON.parse(row.payloadJson || '{}');
        } catch {
          payload = {};
        }
        return { action: row.action, payload };
      });
      await connectionsService.runOntActionBatch(connectionId, actions, Number(selectedTicketId));
      setEditOpen(false);
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al ejecutar la cola de acciones');
    } finally {
      setSending(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20 text-zinc-400">
        <Loader size={20} className="animate-spin mr-2" /> Cargando panel...
      </div>
    );
  }

  const { connection, client, node, plan, ont, omci, topology, tv_account: tvAccount, sibling_connections: siblings, open_tickets: openTickets, ticket_history: ticketHistory } = panel || {};
  const session = sessionInfo?.session;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <button type="button" onClick={() => navigate(-1)} className="inline-flex items-center gap-2 text-sm text-zinc-400 hover:text-white">
          <ArrowLeft size={16} /> Volver
        </button>
        <div className="flex items-center gap-2">
          <button type="button" onClick={copyText} className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-white">
            <Copy size={14} /> Copiar
          </button>
          <span className="text-xs text-zinc-500">
            {connection?.connection_id != null ? `Conexión #${connection.connection_id}` : `PPPoE ${connection?.pppoe_username ?? ''}`}
          </span>
        </div>
      </div>

      <div>
        <h1 className="text-2xl font-bold text-white">
          {client?.name || (panel?.source === 'pppoe' ? connection?.pppoe_username : 'Cliente sin nombre')}
        </h1>
        <p className="text-sm text-zinc-400">Panel de conexión — diagnóstico y servicios.</p>
      </div>

      {panel?.source === 'pppoe' && (
        <div className="p-3 rounded-lg border border-sky-700/50 bg-sky-950/30 flex items-center gap-2 text-sky-200 text-sm">
          <Info size={16} className="flex-shrink-0" />
          <span>PPPoE sin registro en ISPCube. La información se resuelve directo de SmartOLT, la OLT y el router.</span>
        </div>
      )}

      {ticketId ? (
        <div className="p-3 rounded-lg border border-emerald-700/50 bg-emerald-950/30 flex items-center gap-2 text-emerald-200 text-sm">
          <CheckCircle2 size={16} className="flex-shrink-0" />
          <span>Vinculado al ticket #{ticketId}</span>
          <button type="button" onClick={() => navigate(`/app/tickets/${ticketId}`)} className="ml-auto text-xs text-emerald-300 hover:text-emerald-100">
            Ver ticket →
          </button>
        </div>
      ) : (
        <div className="p-3 rounded-lg border border-amber-700/50 bg-amber-950/30 flex items-center gap-2 text-amber-200 text-sm">
          <Lock size={16} className="flex-shrink-0" />
          <span>Modo consulta. Para editar, vinculá o creá un ticket.</span>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-4">
        <div className="lg:col-span-3 space-y-4">
          <Section icon={User} title="Información administrativa">
            <div className="grid grid-cols-2 gap-2">
              <Field label="Cliente">{client?.name}</Field>
              <Field label="DNI">{client?.doc_number}</Field>
              <Field label="Domicilio">{connection?.address}</Field>
              <Field label="PPPoE"><span className="font-mono">{connection?.pppoe_username}</span></Field>
              <Field label="Teléfonos">{(client?.phones || []).join(', ') || 'N/D'}</Field>
              <Field label="Emails">{(client?.emails || []).join(', ') || 'N/D'}</Field>
              <Field label="Estado">{client?.status}</Field>
              <Field label="Tipo">{client?.type}</Field>
            </div>
          </Section>

          <Section
            icon={Activity}
            title="Sesión PPPoE (Mikrotik)"
            action={
              <button
                type="button"
                onClick={loadSession}
                className="inline-flex items-center gap-1 text-xs text-emerald-300 hover:text-emerald-100"
              >
                <RefreshCw size={12} className={sessionLoading ? 'animate-spin' : ''} />
                {sessionLoading ? 'Cargando' : 'Refrescar'}
              </button>
            }
          >
            {sessionLoading && !sessionInfo ? (
              <div className="flex items-center gap-2 text-xs text-zinc-400 py-2">
                <Loader size={14} className="animate-spin" /> Consultando sesión PPPoE (Mikrotik)...
              </div>
            ) : (
              <>
                {sessionInfo?.consistency?.inconsistency && (
                  <div className="mb-3 p-3 rounded-lg border border-amber-700/50 bg-amber-950/30 text-amber-200 text-xs">
                    <p className="flex items-center gap-1 font-medium">
                      <AlertCircle size={14} /> Posible inconsistencia de datos
                    </p>
                    {sessionInfo.consistency.reason && <p className="mt-1">{sessionInfo.consistency.reason}</p>}
                    {sessionInfo.consistency.actual_router && (
                      <p className="mt-1 text-amber-300">
                        Router real detectado: {sessionInfo.consistency.actual_router}
                        {sessionInfo.consistency.actual_identity ? ` (${sessionInfo.consistency.actual_identity})` : ''}
                      </p>
                    )}
                    {sessionInfo.consistency.declared_node && (
                      <p className="mt-1">Nodo declarado: {sessionInfo.consistency.declared_node}</p>
                    )}
                    <p className="mt-1 text-amber-300">Revisar asignación del nodo en ISPCube.</p>
                  </div>
                )}
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Nodo (ISPCube)">{node?.name ?? 'N/D'}</Field>
                  <Field label="Identity (Mikrotik)">{session?.identity ?? 'N/D'}</Field>
                  <Field label="Estado PPPoE">{session?.active ? 'Conectado' : 'Desconectado'}</Field>
                  <Field label="IP actual"><span className="font-mono">{session?.local_address}</span></Field>
                  <Field label="Uptime">{session?.uptime}</Field>
                  <Field label="Profile">{session?.profile}</Field>
                  <Field label="RX total">{session?.rx_bytes ? `${(Number(session.rx_bytes) / 1e9).toFixed(2)} GB` : 'N/D'}</Field>
                  <Field label="TX total">{session?.tx_bytes ? `${(Number(session.tx_bytes) / 1e9).toFixed(2)} GB` : 'N/D'}</Field>
                </div>
              </>
            )}
          </Section>

          <Section icon={Cpu} title="ONT / CPE">
            <div className="grid grid-cols-2 gap-2">
              <Field label="Serial"><span className="font-mono">{ont?.serial_number}</span></Field>
              <Field label="Modelo">{ont?.model}</Field>
              <Field label="OLT">{ont?.olt_name}</Field>
              <Field label="Ubicación"><span className="font-mono">{ont?.location_label ?? 'N/D'}</span></Field>
              <Field label="TR-069">{tr069?.device ? (tr069.device.online ? 'Online' : 'Offline') : 'Sin datos'}</Field>
            </div>

            {topology && (
              <div className="mt-3 p-3 rounded-lg border border-sky-800/50 bg-sky-950/30 text-xs text-sky-200">
                <div className="flex items-center justify-between mb-1">
                  <p className="font-medium">Join router → VLAN → OLT (mapa manual)</p>
                  {isPppoe && (
                    <button
                      type="button"
                      onClick={handleResolve}
                      disabled={resolving}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-sky-300 hover:bg-sky-900/40 disabled:opacity-50"
                    >
                      {resolving ? <Loader size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                      {resolving ? 'Actualizando...' : 'Actualizar info'}
                    </button>
                  )}
                </div>
                <p>
                  OLT: <span className="font-mono">{topology.olt?.name} ({topology.olt?.vendor})</span>
                  {' · '}Router: <span className="font-mono">{topology.node_name}</span>
                  {topology.vlan != null ? ` · VLAN ${topology.vlan}` : ''}
                </p>
                {topology.evidence && <p className="mt-1 opacity-70">{topology.evidence}</p>}
              </div>
            )}

            <div className={`mt-3 p-3 rounded-lg border flex items-start gap-2 ${(OMCI_META[omci?.status] || OMCI_META.unknown).box}`}>
              {omci?.status === 'integrated' ? (
                <CheckCircle2 size={16} className="flex-shrink-0 mt-0.5" />
              ) : omci?.status === 'provisionable' ? (
                <Zap size={16} className="flex-shrink-0 mt-0.5" />
              ) : (
                <Info size={16} className="flex-shrink-0 mt-0.5" />
              )}
              <div className="flex-1">
                <p className="font-medium">{(OMCI_META[omci?.status] || OMCI_META.unknown).label}</p>
                {omci?.status === 'unsupported' && (
                  <p className="text-xs opacity-80 mt-0.5">Esta combinación OLT/ONT no permite integración por OMCI.</p>
                )}
                {omci?.status === 'no_profile' && (
                  <p className="text-xs opacity-80 mt-0.5">Falta marcar un perfil OMCI como probado (tested) para esta combinación.</p>
                )}
              </div>
              {omci?.status === 'provisionable' && (
                <button
                  type="button"
                  onClick={handleProvisionOmci}
                  disabled={provisioning}
                  className="ml-auto px-3 py-1.5 rounded bg-sky-600 hover:bg-sky-500 disabled:opacity-50 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  {provisioning ? <Loader size={12} className="animate-spin" /> : <Zap size={12} />}
                  {provisioning ? 'Integrando...' : 'Integrar OMCI'}
                </button>
              )}
            </div>

            <div className="mt-3 border-t border-zinc-800 pt-2">
              <p className="text-xs text-zinc-500 uppercase tracking-wide mb-1">Óptica en vivo (OLT directo)</p>
              {ontLiveLoading && !ontLive ? (
                <div className="flex items-center gap-2 text-xs text-zinc-400 py-2">
                  <Loader size={14} className="animate-spin" /> Consultando óptica en vivo (OLT directo)...
                </div>
              ) : ontLive?.found ? (
                <>
                  <div className="grid grid-cols-2 gap-2">
                    <Field label="Rx">{ontLive.rx_power_dbm != null ? `${ontLive.rx_power_dbm} dBm` : 'N/D'}</Field>
                    <Field label="Tx">{ontLive.tx_power_dbm != null ? `${ontLive.tx_power_dbm} dBm` : 'N/D'}</Field>
                    <Field label="Estado">{ontLive.onu_state ?? 'N/D'}</Field>
                    <Field label="OLT">{ontLive.olt?.name ?? 'N/D'}</Field>
                    <Field label="MAC"><span className="font-mono">{ontLive.mac_address ?? 'N/D'}</span></Field>
                    <Field label="Serial"><span className="font-mono">{ontLive.serial ?? 'N/D'}</span></Field>
                  </div>

                  <button
                    type="button"
                    onClick={() => setShowOntDetail((v) => !v)}
                    className="mt-2 inline-flex items-center gap-1 text-xs text-emerald-300 hover:text-emerald-100"
                  >
                    {showOntDetail ? 'Ocultar detalle SNMP' : 'Expandir detalle SNMP'}
                    <ChevronDown size={12} className={`transition-transform ${showOntDetail ? 'rotate-180' : ''}`} />
                  </button>

                  {showOntDetail && (
                    <div className="mt-2 grid grid-cols-2 gap-2">
                      <Field label="Modelo ONT">{ontLive.onu_model ?? 'N/D'}</Field>
                      <Field label="Descripción">{ontLive.onu_description ?? 'N/D'}</Field>
                      <Field label="Uptime ONT">{ontLive.onu_uptime ?? 'N/D'}</Field>
                      <Field label="Temperatura módulo">{ontLive.optical_temp_c != null ? `${ontLive.optical_temp_c} °C` : 'N/D'}</Field>
                      <Field label="Último registro">{ontLive.onu_last_up_time ?? 'N/D'}</Field>
                      <Field label="Última caída">{ontLive.onu_last_down_time ?? 'N/D'}</Field>
                    </div>
                  )}
                </>
              ) : (
                <p className="text-xs text-zinc-500">{ontLive?.detail || 'Sin datos ópticos (ONT sin serial o OLT sin integrar).'}</p>
              )}
            </div>
          </Section>

          <Section
            icon={Wifi}
            title="TR-069 — red local"
            action={
              <button
                type="button"
                onClick={loadTr069}
                className="inline-flex items-center gap-1 text-xs text-emerald-300 hover:text-emerald-100"
              >
                <RefreshCw size={12} className={tr069Loading ? 'animate-spin' : ''} />
                {tr069Loading ? 'Cargando' : 'Refrescar'}
              </button>
            }
          >
            {tr069Loading && !tr069 ? (
              <div className="flex items-center gap-2 text-xs text-zinc-400 py-2">
                <Loader size={14} className="animate-spin" /> Consultando TR-069 (ACS)...
              </div>
            ) : tr069?.device ? (
              <>
                <div className="text-xs text-zinc-400 mb-3">
                  <span className="text-zinc-200">{tr069.device.vendor ?? 'CPE'}</span>
                  {tr069.device.model_name ? ` · ${tr069.device.model_name}` : ''}
                  {tr069.device.software_version ? ` · fw ${tr069.device.software_version}` : ''}
                </div>

                <p className="text-xs text-zinc-500 uppercase tracking-wide mb-1">Redes WiFi</p>
                {(tr069.ssids || []).length > 0 ? (
                  <div className="space-y-1 mb-3">
                    {tr069.ssids.map((s) => (
                      <div key={s.index} className="flex justify-between text-xs text-zinc-300">
                        <span>{s.ssid || `SSID ${s.index}`}</span>
                        <span className="text-zinc-400">
                          {s.band ? `${s.band} GHz` : ''}{s.channel != null ? ` · canal ${s.channel}` : ''}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-zinc-500 mb-3">Sin SSIDs relevados.</p>
                )}

                <p className="text-xs text-zinc-500 uppercase tracking-wide mb-1">Dispositivos conectados</p>
                {(tr069.hosts || []).length > 0 ? (
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="text-zinc-500 border-b border-zinc-800">
                          <th className="text-left py-1 pr-2 font-normal">Dispositivo</th>
                          <th className="text-left py-1 pr-2 font-normal">IP</th>
                          <th className="text-left py-1 pr-2 font-normal">Banda</th>
                          <th className="text-left py-1 pr-2 font-normal">SSID</th>
                          <th className="text-right py-1 font-normal">Señal</th>
                          <th className="text-right py-1 font-normal">Tráfico</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tr069.hosts.map((h, i) => (
                          <tr key={`${h.mac}-${i}`} className="border-b border-zinc-800/50 text-zinc-300">
                            <td className="py-1 pr-2">
                              <span className="font-mono">{h.mac}</span>
                              <span className="ml-1 text-zinc-500">{h.interface === 'ethernet' ? '🔌' : h.interface === 'wifi' ? '📶' : ''}</span>
                              {h.hostname ? <span className="block text-zinc-500">{h.hostname}</span> : null}
                            </td>
                            <td className="py-1 pr-2 font-mono">{h.ip ?? '—'}</td>
                            <td className="py-1 pr-2">{h.interface === 'ethernet' ? 'Ethernet' : h.band ? `${h.band} GHz` : '—'}</td>
                            <td className="py-1 pr-2">{h.ssid ?? '—'}</td>
                            <td className="py-1 text-right">
                              {h.rssi != null ? `${h.rssi} dBm` : '—'}
                              {h.rate != null ? <span className="block text-zinc-500">{h.rate} Mbps</span> : null}
                            </td>
                            <td className="py-1 text-right text-zinc-400">
                              <span className="block">↓ {fmtBytes(h.rx_bytes)}</span>
                              <span className="block">↑ {fmtBytes(h.tx_bytes)}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="text-xs text-zinc-500">Sin dispositivos registrados.</p>
                )}

                {!tr069.has_rssi && (tr069.hosts || []).length > 0 ? (
                  <p className="text-xs text-zinc-600 mt-2">
                    La señal por dispositivo aparecerá cuando el CPE la reporte (usá "Refrescar" para releer en vivo).
                  </p>
                ) : null}
              </>
            ) : (
              <p className="text-xs text-zinc-500">Sin datos TR-069 (ONT en modo bridge o sin dispositivo en el ACS).</p>
            )}
          </Section>

          <Section icon={ClipboardList} title="Tickets">
            <p className="text-xs text-zinc-500 uppercase tracking-wide mb-1">Abiertos</p>
            {(openTickets || []).length > 0 ? openTickets.map((t) => (
              <button key={t.id} type="button" onClick={() => navigate(`/app/tickets/${t.id}`)} className="w-full text-left p-2 rounded bg-zinc-800/50 hover:bg-zinc-800 text-xs text-zinc-200 mb-1">
                #{t.id} — {t.subject} ({t.status})
              </button>
            )) : <p className="text-xs text-zinc-500">Sin tickets abiertos.</p>}
            <p className="text-xs text-zinc-500 uppercase tracking-wide mt-3 mb-1">Historial</p>
            {(ticketHistory || []).length > 0 ? ticketHistory.slice(0, 10).map((t) => (
              <button key={t.id} type="button" onClick={() => navigate(`/app/tickets/${t.id}`)} className="w-full text-left p-2 rounded bg-zinc-800/30 hover:bg-zinc-800 text-xs text-zinc-400 mb-1">
                #{t.id} — {t.subject} ({t.status})
              </button>
            )) : <p className="text-xs text-zinc-500">Sin historial.</p>}
          </Section>

          <div className="space-y-4">
            <p className="text-xs text-zinc-500 uppercase tracking-wide">Diagnóstico avanzado</p>
            <TelemetryPanel pppoe={connection?.pppoe_username} />
            <SessionsPanel pppoe={connection?.pppoe_username} />
          </div>
        </div>

        <div className="space-y-4">
          <Section icon={Tv} title="Servicio de TV">
            {tvAccount ? (
              <div className="space-y-2">
                <p className="font-mono text-emerald-300">{tvAccount.username}</p>
                {ticketId ? (
                  <button type="button" onClick={handleReleaseTv} disabled={releasing} className="w-full text-xs px-3 py-1.5 rounded bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white">
                    {releasing ? 'Desasignando...' : 'Desasignar cuenta'}
                  </button>
                ) : (
                  <p className="text-xs text-zinc-500">Requiere ticket para desasignar.</p>
                )}
              </div>
            ) : <p className="text-zinc-500">Sin servicio de TV.</p>}
          </Section>

          <Section icon={Network} title="Conexiones del cliente">
            {(siblings || []).length > 0 ? (
              <div className="space-y-1">
                {siblings.map((s) => (
                  <button
                    key={s.connection_id}
                    type="button"
                    onClick={() => navigate(`/app/connections/${s.connection_id}/panel${ticketId ? `?ticketId=${ticketId}` : ''}`)}
                    className={`w-full text-left p-2 rounded text-xs ${Number(s.connection_id) === Number(connectionId) ? 'bg-emerald-900/40 text-emerald-200' : 'bg-zinc-800/40 text-zinc-300 hover:bg-zinc-800'}`}
                  >
                    <span className="font-mono">{s.pppoe_username || `#${s.connection_id}`}</span>
                    <span className="block text-zinc-500 truncate">{s.address}</span>
                  </button>
                ))}
              </div>
            ) : <p className="text-xs text-zinc-500">Sin otras conexiones.</p>}
          </Section>

          <button
            type="button"
            onClick={() => { setSelectedTicketId(ticketId || ''); setEditOpen(true); }}
            className="w-full inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-sm font-medium text-white"
          >
            <Pencil size={16} /> Editar ONT
          </button>
        </div>
      </div>

      {editOpen && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4" onClick={() => setEditOpen(false)}>
          <div className="bg-zinc-900 border border-zinc-700 rounded-xl p-5 w-full max-w-lg space-y-4" onClick={(e) => e.stopPropagation()}>
            <h3 className="text-lg font-semibold text-white">Editar ONT</h3>

            <div>
              <label className="block text-xs text-zinc-400 mb-1">Ticket asociado</label>
              <select value={selectedTicketId} onChange={(e) => setSelectedTicketId(e.target.value)} className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded text-sm text-white">
                <option value="">Seleccionar ticket...</option>
                {(openTickets || []).map((t) => (
                  <option key={t.id} value={t.id}>#{t.id} — {t.subject}</option>
                ))}
              </select>
              <button type="button" onClick={() => navigate('/app/tickets')} className="text-xs text-emerald-300 mt-1">Crear ticket nuevo →</button>
            </div>

            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="text-xs text-zinc-400">Cola de cambios</label>
                <button type="button" onClick={addQueueRow} className="text-xs text-emerald-300">+ Agregar cambio</button>
              </div>
              <div className="space-y-2 max-h-64 overflow-y-auto">
                {queue.map((row, idx) => (
                  <div key={idx} className="p-2 rounded bg-zinc-800/60 border border-zinc-700 space-y-2">
                    <div className="flex items-center gap-2">
                      <select value={row.action} onChange={(e) => updateQueueRow(idx, 'action', e.target.value)} className="flex-1 px-2 py-1.5 bg-zinc-800 border border-zinc-700 rounded text-sm text-white">
                        {ACTIONS.map(([value, label]) => (
                          <option key={value} value={value}>{label}</option>
                        ))}
                      </select>
                      <button type="button" onClick={() => removeQueueRow(idx)} disabled={queue.length === 1} className="text-rose-400 hover:text-rose-300 text-xs disabled:opacity-30">Quitar</button>
                    </div>
                    {row.action !== 'reboot' && (
                      <textarea value={row.payloadJson} onChange={(e) => updateQueueRow(idx, 'payloadJson', e.target.value)} rows={2} className="w-full px-2 py-1.5 bg-zinc-900 border border-zinc-700 rounded text-xs text-white font-mono" placeholder='{"band":"2g","ssid":"MiWifi"}' />
                    )}
                  </div>
                ))}
              </div>
            </div>

            {error && <div className="p-2 rounded bg-rose-950/40 text-rose-300 text-xs flex gap-2"><AlertCircle size={14} />{error}</div>}

            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setEditOpen(false)} className="px-3 py-1.5 rounded text-sm text-zinc-300 hover:bg-zinc-800">Cancelar</button>
              <button type="button" onClick={submitAction} disabled={!selectedTicketId || sending} className="px-3 py-1.5 rounded text-sm bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white">
                {sending ? 'Ejecutando...' : 'Ejecutar'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
