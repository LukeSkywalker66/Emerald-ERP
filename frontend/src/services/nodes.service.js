/**
 * Servicio de Nodos — registro manual + test de conectividad + sondeo.
 */
import api from '@/api/client';

const BASE_URL = '/v2/nodes';

export const listNodes = async () => {
  const { data } = await api.get(BASE_URL);
  return data || [];
};

export const createNode = async (payload) => {
  const { data } = await api.post(BASE_URL, payload);
  return data;
};

export const updateNode = async (id, payload) => {
  const { data } = await api.patch(`${BASE_URL}/${id}`, payload);
  return data;
};

export const deleteNode = async (id) => {
  await api.delete(`${BASE_URL}/${id}`);
};

export const testNode = async (id) => {
  const { data } = await api.post(`${BASE_URL}/${id}/test`, null, { timeout: 0 });
  return data;
};

export const syncNode = async (id) => {
  const { data } = await api.post(`${BASE_URL}/${id}/sync`, null, { timeout: 0 });
  return data;
};

export const previewTelegraf = async () => {
  const { data } = await api.get(`${BASE_URL}/telegraf/preview`);
  return data;
};

export const deployTelegraf = async () => {
  const { data } = await api.post(`${BASE_URL}/telegraf/deploy`, null, { timeout: 0 });
  return data;
};

export default {
  listNodes,
  createNode,
  updateNode,
  deleteNode,
  testNode,
  syncNode,
  previewTelegraf,
  deployTelegraf,
};
