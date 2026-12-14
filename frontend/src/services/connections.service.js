/**
 * Servicio de conexiones — panel por conexión (absorbe Beholder).
 */
import api from '@/api/client';

const BASE_URL = '/v2/connections';

export const getConnectionPanel = async (connectionId) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/panel`);
  return data;
};

export const getConnectionPanelByPppoe = async (pppoe, routerIp) => {
  const { data } = await api.get(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/panel`, {
    ...(routerIp ? { params: { router_ip: routerIp } } : {}),
  });
  return data;
};

export const getConnectionDiagnosis = async (connectionId) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/diagnosis`);
  return data;
};

export const getConnectionDiagnosisByPppoe = async (pppoe, routerIp) => {
  const { data } = await api.get(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/diagnosis`, {
    timeout: 0,
    ...(routerIp ? { params: { router_ip: routerIp } } : {}),
  });
  return data;
};

export const getConnectionTickets = async (connectionId, limit = 50) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/tickets`, {
    params: { limit },
  });
  return data || [];
};

export const getConnectionTr069 = async (connectionId) => {
  const { data } = await api.get(`/v2/cpe/connections/${connectionId}/tr069`);
  return data;
};

export const refreshConnectionTr069 = async (connectionId) => {
  const { data } = await api.post(`/v2/cpe/connections/${connectionId}/tr069/refresh`, {}, { timeout: 0 });
  return data;
};

export const getConnectionOntLive = async (connectionId) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/ont-live`, { timeout: 0 });
  return data;
};

export const getConnectionOntLiveByPppoe = async (pppoe) => {
  const { data } = await api.get(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/ont-live`, { timeout: 0 });
  return data;
};

// Consultas por módulo: cada una va por su endpoint para que una fuente lenta
// (ej. óptica en vivo por SNMP) no bloquee a las demás en el panel de conexión.
export const getConnectionSession = async (connectionId) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/session`, { timeout: 0 });
  return data;
};

export const getConnectionSessionByPppoe = async (pppoe, routerIp) => {
  const { data } = await api.get(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/session`, {
    timeout: 0,
    ...(routerIp ? { params: { router_ip: routerIp } } : {}),
  });
  return data;
};

export const getConnectionBase = async (connectionId) => {
  const { data } = await api.get(`${BASE_URL}/${connectionId}/base`, { timeout: 0 });
  return data;
};

export const getConnectionBaseByPppoe = async (pppoe, routerIp) => {
  const { data } = await api.get(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/base`, {
    timeout: 0,
    ...(routerIp ? { params: { router_ip: routerIp } } : {}),
  });
  return data;
};

export const provisionOmci = async (connectionId) => {
  const { data } = await api.post(`${BASE_URL}/${connectionId}/provision-omci`, {}, { timeout: 0 });
  return data;
};

export const resolvePppoe = async (pppoe, routerIp) => {
  const { data } = await api.post(
    `${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/resolve`,
    null,
    { ...(routerIp ? { params: { router_ip: routerIp } } : {}) }
  );
  return data;
};

export const provisionOmciByPppoe = async (pppoe) => {
  const { data } = await api.post(`${BASE_URL}/by-pppoe/${encodeURIComponent(pppoe)}/provision-omci`, {}, { timeout: 0 });
  return data;
};

export const runOntAction = async (connectionId, action, payload, ticketId) => {
  const { data } = await api.post(`/v2/cpe/connections/${connectionId}/actions`, {
    action,
    payload,
    ticket_id: ticketId,
  });
  return data;
};

export const runOntActionBatch = async (connectionId, actions, ticketId) => {
  const { data } = await api.post(`/v2/cpe/connections/${connectionId}/actions/batch`, {
    actions,
    ticket_id: ticketId,
  });
  return data;
};

/**
 * Oráculo — telemetría (InfluxDB) y sesiones (Graylog) por PPPoE.
 * Reemplaza el botón "Cargar Historial de Tráfico y Sesiones" del Beholder.
 */
export const getTrafficSeries = async (pppoe, rango = '15m') => {
  const { data } = await api.get(`/v1/oraculo/trafico-pppoe/${encodeURIComponent(pppoe)}`, {
    params: { rango },
    // El Oráculo consulta Graylog + InfluxDB con retries; no cortar a los 15s
    // del timeout global (el Beholder usaba fetch sin timeout).
    timeout: 0,
  });
  return data;
};

export const getSessionHistory = async (pppoe, limite = 20) => {
  const { data } = await api.get(`/v1/oraculo/sesiones/${encodeURIComponent(pppoe)}`, {
    params: { limite },
    timeout: 0,
  });
  return data || [];
};

export default {
  getConnectionPanel,
  getConnectionPanelByPppoe,
  getConnectionDiagnosis,
  getConnectionDiagnosisByPppoe,
  getConnectionTickets,
  getConnectionTr069,
  refreshConnectionTr069,
  getConnectionOntLive,
  getConnectionOntLiveByPppoe,
  getConnectionSession,
  getConnectionSessionByPppoe,
  getConnectionBase,
  getConnectionBaseByPppoe,
  provisionOmci,
  provisionOmciByPppoe,
  runOntAction,
  runOntActionBatch,
  getTrafficSeries,
  getSessionHistory,
};
