/**
 * Servicio de OLTs — registro dinámico + test de conectividad.
 */
import api from '@/api/client';

const BASE_URL = '/v2/olts';

export const listOlts = async () => {
  const { data } = await api.get(BASE_URL);
  return data || [];
};

export const createOlt = async (payload) => {
  const { data } = await api.post(BASE_URL, payload);
  return data;
};

export const updateOlt = async (id, payload) => {
  const { data } = await api.patch(`${BASE_URL}/${id}`, payload);
  return data;
};

export const deleteOlt = async (id) => {
  await api.delete(`${BASE_URL}/${id}`);
};

export const testOlt = async (id) => {
  const { data } = await api.post(`${BASE_URL}/${id}/test`, null, { timeout: 0 });
  return data;
};

export const integrateOlt = async (id, { provision_snmp = false, community = 'emerald_ro' } = {}) => {
  const { data } = await api.post(
    `${BASE_URL}/${id}/integrate`,
    { provision_snmp, community },
    { timeout: 0 }
  );
  return data;
};

export const getIntegrationRuns = async (id) => {
  const { data } = await api.get(`${BASE_URL}/${id}/integration-runs`);
  return data || [];
};

export const getIntegrationRun = async (runId) => {
  const { data } = await api.get(`${BASE_URL}/integration-runs/${runId}`);
  return data;
};

export default {
  listOlts,
  createOlt,
  updateOlt,
  deleteOlt,
  testOlt,
  integrateOlt,
  getIntegrationRuns,
  getIntegrationRun,
};
