import React, { useEffect, useState } from 'react';
import { useAuth } from '@/context/AuthContext';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  FileCode,
  Loader,
  Pencil,
  Plus,
  RefreshCw,
  Router,
  Send,
  Trash2,
  TowerControl,
  X,
} from 'lucide-react';
import nodesService from '@/services/nodes.service';

const INPUT_CLS =
  'w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded text-sm text-white focus:outline-none focus:border-purple-600';

const EMPTY_FORM = {
  name: '',
  ispcube_node_id: '',
  ispcube_name: '',
  management_ip: '',
  api_port: '8728',
  api_user: '',
  api_password: '',
  router_pub: '',
  enabled: true,
  notes: '',
};

function CheckBadge({ node }) {
  if (node.last_check_ok === true) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-900/50 text-emerald-300 text-xs">
        <CheckCircle2 size={12} /> OK
      </span>
    );
  }
  if (node.last_check_ok === false) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-900/50 text-rose-300 text-xs">
        <AlertCircle size={12} /> Falló
      </span>
    );
  }
  return <span className="text-xs text-zinc-500">Sin test</span>;
}

function SyncBadge({ node }) {
  if (node.last_sync_ok === true) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-sky-900/50 text-sky-300 text-xs">
        <RefreshCw size={12} /> Sincronizado
      </span>
    );
  }
  if (node.last_sync_ok === false) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-900/50 text-rose-300 text-xs">
        <AlertCircle size={12} /> Falló
      </span>
    );
  }
  return <span className="text-xs text-zinc-500">Sin sondeo</span>;
}

function Field({ label, children }) {
  return (
    <label className="block">
      <span className="block text-xs text-zinc-400 mb-1">{label}</span>
      {children}
    </label>
  );
}

const fmtDate = (v) => (v ? new Date(v).toLocaleString() : '—');

export default function NodesPage() {
  const { capabilities } = useAuth();
  const canManage =
    Array.isArray(capabilities) && (capabilities.includes('*') || capabilities.includes('nodes.manage'));

  const [nodes, setNodes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [result, setResult] = useState(null);
  const [detailOpen, setDetailOpen] = useState(null);
  const [telegrafOpen, setTelegrafOpen] = useState(false);
  const [telegrafPreview, setTelegrafPreview] = useState('');
  const [telegrafLoading, setTelegrafLoading] = useState(false);
  const [telegrafDeploying, setTelegrafDeploying] = useState(false);
  const [telegrafResult, setTelegrafResult] = useState(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setNodes(await nodesService.listNodes());
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al cargar nodos');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openCreate = () => {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setModalOpen(true);
  };

  const openEdit = (node) => {
    setEditingId(node.id);
    setForm({
      name: node.name,
      ispcube_node_id: node.ispcube_node_id != null ? String(node.ispcube_node_id) : '',
      ispcube_name: node.ispcube_name ?? '',
      management_ip: node.management_ip,
      api_port: String(node.api_port ?? 8728),
      api_user: node.api_user ?? '',
      api_password: '',
      router_pub: node.router_pub ?? '',
      enabled: !!node.enabled,
      notes: node.notes ?? '',
    });
    setModalOpen(true);
  };

  const setField = (field, value) => setForm((prev) => ({ ...prev, [field]: value }));

  const buildPayload = () => {
    const payload = {
      name: form.name,
      ispcube_node_id: form.ispcube_node_id ? Number(form.ispcube_node_id) : null,
      ispcube_name: form.ispcube_name || null,
      management_ip: form.management_ip,
      api_port: Number(form.api_port || 8728),
      api_user: form.api_user || null,
      router_pub: form.router_pub || null,
      enabled: !!form.enabled,
      notes: form.notes || null,
    };
    // Solo enviamos la contraseña si el usuario escribió algo (evita limpiarla).
    if (form.api_password) payload.api_password = form.api_password;
    return payload;
  };

  const submit = async () => {
    if (!form.name || !form.management_ip) return;
    setSaving(true);
    setError(null);
    try {
      if (editingId) {
        await nodesService.updateNode(editingId, buildPayload());
      } else {
        await nodesService.createNode(buildPayload());
      }
      setModalOpen(false);
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al guardar nodo');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (node) => {
    if (!window.confirm(`¿Eliminar el nodo "${node.name}"?`)) return;
    try {
      await nodesService.deleteNode(node.id);
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al eliminar nodo');
    }
  };

  const handleTest = async (node) => {
    setBusyId(node.id);
    setResult(null);
    try {
      const res = await nodesService.testNode(node.id);
      setResult({ id: node.id, ...res });
      load();
    } catch (err) {
      setResult({ id: node.id, ok: false, detail: err?.response?.data?.detail || err.message || 'Error al probar' });
    } finally {
      setBusyId(null);
    }
  };

  const handleSync = async (node) => {
    setBusyId(node.id);
    setResult(null);
    try {
      const res = await nodesService.syncNode(node.id);
      setResult({ id: node.id, sync: true, ...res });
      load();
    } catch (err) {
      setResult({ id: node.id, sync: true, ok: false, detail: err?.response?.data?.detail || err.message || 'Error al sondear' });
    } finally {
      setBusyId(null);
    }
  };

  const openTelegraf = async () => {
    setTelegrafOpen(true);
    setTelegrafResult(null);
    setTelegrafLoading(true);
    try {
      const res = await nodesService.previewTelegraf();
      setTelegrafPreview(res?.content || '');
    } catch (err) {
      setTelegrafResult({ ok: false, detail: err?.response?.data?.detail || err.message || 'Error al previsualizar' });
    } finally {
      setTelegrafLoading(false);
    }
  };

  const handleDeployTelegraf = async () => {
    setTelegrafDeploying(true);
    setTelegrafResult(null);
    try {
      const res = await nodesService.deployTelegraf();
      setTelegrafResult(res);
    } catch (err) {
      setTelegrafResult({ ok: false, detail: err?.response?.data?.detail || err.message || 'Error al publicar' });
    } finally {
      setTelegrafDeploying(false);
    }
  };

  const resultNode = result ? nodes.find((n) => n.id === result.id) : null;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-purple-500/30 bg-purple-500/10">
            <TowerControl className="text-purple-400" size={20} />
          </div>
          <div>
            <h1 className="text-2xl font-bold text-white">Nodos</h1>
            <p className="text-sm text-zinc-400">
              Routers de red: registro, conectividad y sondeo de pools.
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={openTelegraf}
            className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 px-3 py-2 text-sm font-medium text-zinc-300 hover:bg-zinc-800"
          >
            <FileCode size={16} /> Telegraf
          </button>
          {canManage && (
            <button
              onClick={openCreate}
              className="inline-flex items-center gap-2 rounded-lg bg-purple-600 px-3 py-2 text-sm font-medium text-white hover:bg-purple-500"
            >
              <Plus size={16} /> Nuevo nodo
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-800 bg-rose-950/50 px-3 py-2 text-sm text-rose-300">
          {error}
        </div>
      )}

      {result && (
        <div
          className={`rounded-lg border px-4 py-3 text-sm ${
            result.ok
              ? 'border-emerald-800 bg-emerald-950/50 text-emerald-200'
              : 'border-rose-800 bg-rose-950/50 text-rose-200'
          }`}
        >
          <div className="flex items-center justify-between gap-3">
            <span className="font-medium">
              {result.sync ? 'Sondeo' : 'Test'} {resultNode ? `— ${resultNode.name}` : ''}
              {result.ok ? ' OK' : ' falló'}
            </span>
            <button onClick={() => setResult(null)} className="text-current opacity-70 hover:opacity-100">
              <X size={16} />
            </button>
          </div>
          <div className="mt-1 text-xs opacity-90">{result.detail}</div>
          {result.ok && (result.version || result.board || result.identity) && (
            <div className="mt-1 text-xs opacity-80">
              {result.identity && <>Identity: {result.identity} · </>}
              {result.board && <>Board: {result.board} · </>}
              {result.version && <>RouterOS {result.version}</>}
            </div>
          )}
          {result.sync && result.ok && (
            <div className="mt-1 text-xs opacity-80">
              {Array.isArray(result.pools) && <>{result.pools.length} pools · </>}
              {Array.isArray(result.interfaces) && <>{result.interfaces.length} interfaces · </>}
              {Array.isArray(result.identities) && <>{result.identities.length} IPs</>}
            </div>
          )}
        </div>
      )}

      {loading ? (
        <div className="flex items-center gap-2 text-sm text-zinc-400">
          <Loader size={16} className="animate-spin" /> Cargando nodos…
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-zinc-800/80 bg-zinc-950/60 shadow-2xl shadow-black/30">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-zinc-900 border-b border-zinc-800 text-left text-xs uppercase text-zinc-400">
                <th className="px-3 py-2">Nombre</th>
                <th className="px-3 py-2">Gestión</th>
                <th className="px-3 py-2">IP pública</th>
                <th className="px-3 py-2">RouterOS</th>
                <th className="px-3 py-2">Pools</th>
                <th className="px-3 py-2">Test</th>
                <th className="px-3 py-2">Sondeo</th>
                <th className="px-3 py-2 text-right">Acciones</th>
              </tr>
            </thead>
            <tbody>
              {nodes.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-3 py-8 text-center text-zinc-500">
                    No hay nodos registrados. {canManage && 'Usá "Nuevo nodo" para cargar el primero.'}
                  </td>
                </tr>
              ) : (
                nodes.map((node) => (
                  <React.Fragment key={node.id}>
                    <tr
                      className="border-b border-zinc-800/60 hover:bg-zinc-900/40 cursor-pointer"
                      onClick={() => setDetailOpen(detailOpen === node.id ? null : node.id)}
                    >
                      <td className="px-3 py-2 text-white font-medium">
                        <span className="inline-flex items-center gap-2">
                          <Router size={14} className="text-purple-400" /> {node.name}
                        </span>
                      </td>
                      <td className="px-3 py-2 text-zinc-300">
                        {node.management_ip}
                        <span className="text-zinc-500">:{node.api_port ?? 8728}</span>
                      </td>
                      <td className="px-3 py-2 text-zinc-300">{node.router_pub || '—'}</td>
                      <td className="px-3 py-2 text-zinc-400">{node.routeros_version || '—'}</td>
                      <td className="px-3 py-2 text-zinc-300">{Array.isArray(node.pools) ? node.pools.length : '—'}</td>
                      <td className="px-3 py-2"><CheckBadge node={node} /></td>
                      <td className="px-3 py-2"><SyncBadge node={node} /></td>
                      <td className="px-3 py-2">
                        <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
                          <button
                            title="Test de conectividad"
                            disabled={busyId === node.id}
                            onClick={() => handleTest(node)}
                            className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-emerald-300 disabled:opacity-50"
                          >
                            {busyId === node.id ? <Loader size={15} className="animate-spin" /> : <Activity size={15} />}
                          </button>
                          <button
                            title="Sondear pools/IPs/interfaces"
                            disabled={busyId === node.id}
                            onClick={() => handleSync(node)}
                            className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-sky-300 disabled:opacity-50"
                          >
                            <RefreshCw size={15} />
                          </button>
                          {canManage && (
                            <>
                              <button
                                title="Editar"
                                onClick={() => openEdit(node)}
                                className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-white"
                              >
                                <Pencil size={15} />
                              </button>
                              <button
                                title="Eliminar"
                                onClick={() => handleDelete(node)}
                                className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-rose-300"
                              >
                                <Trash2 size={15} />
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                    {detailOpen === node.id && (
                      <tr className="border-b border-zinc-800/60 bg-zinc-900/30">
                        <td colSpan={8} className="px-4 py-3 text-xs text-zinc-400">
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <div>
                              <p className="text-zinc-500 uppercase mb-1">Identidades (IPs)</p>
                              {Array.isArray(node.identities) && node.identities.length > 0 ? (
                                <ul className="list-disc list-inside space-y-0.5 text-zinc-300">
                                  {node.identities.map((ip) => <li key={ip}>{ip}</li>)}
                                </ul>
                              ) : (
                                <span className="text-zinc-500">Sin IPs descubiertas</span>
                              )}
                            </div>
                            <div>
                              <p className="text-zinc-500 uppercase mb-1">Pools</p>
                              {Array.isArray(node.pools) && node.pools.length > 0 ? (
                                <ul className="space-y-1 text-zinc-300">
                                  {node.pools.map((p) => (
                                    <li key={p.name}>
                                      <span className="font-medium">{p.name}</span>{' '}
                                      <span className="text-zinc-500">({(p.ranges || []).join(', ')})</span>
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <span className="text-zinc-500">Sin pools descubiertos</span>
                              )}
                            </div>
                            <div>
                              <p className="text-zinc-500 uppercase mb-1">Interfaces</p>
                              {Array.isArray(node.interfaces) && node.interfaces.length > 0 ? (
                                <ul className="space-y-0.5 text-zinc-300">
                                  {node.interfaces.map((i) => (
                                    <li key={i.name}>
                                      {i.name} <span className="text-zinc-500">({i.type})</span>
                                      {i.running ? ' · running' : ''}
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <span className="text-zinc-500">Sin interfaces descubiertas</span>
                              )}
                            </div>
                            <div>
                              <p className="text-zinc-500 uppercase mb-1">Estado</p>
                              <p className="text-zinc-300">Último test: {fmtDate(node.last_check_at)}</p>
                              <p className="text-zinc-300">Último sondeo: {fmtDate(node.last_sync_at)}</p>
                              {node.last_error && <p className="text-rose-300 mt-1">{node.last_error}</p>}
                              {node.last_sync_error && <p className="text-rose-300 mt-1">{node.last_sync_error}</p>}
                              {node.notes && <p className="text-zinc-300 mt-1">Notas: {node.notes}</p>}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-xl border border-zinc-800 bg-zinc-950 p-5 shadow-2xl">
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-lg font-semibold text-white">
                {editingId ? 'Editar nodo' : 'Nuevo nodo'}
              </h2>
              <button onClick={() => setModalOpen(false)} className="text-zinc-400 hover:text-white">
                <X size={18} />
              </button>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <Field label="Nombre *">
                <input className={INPUT_CLS} value={form.name} onChange={(e) => setField('name', e.target.value)} />
              </Field>
              <Field label="IP de gestión *">
                <input className={INPUT_CLS} value={form.management_ip} onChange={(e) => setField('management_ip', e.target.value)} placeholder="10.255.255.1" />
              </Field>
              <Field label="Puerto API">
                <input className={INPUT_CLS} type="number" value={form.api_port} onChange={(e) => setField('api_port', e.target.value)} />
              </Field>
              <Field label="Usuario API">
                <input className={INPUT_CLS} value={form.api_user} onChange={(e) => setField('api_user', e.target.value)} />
              </Field>
              <Field label={editingId ? 'Contraseña API (dejar vacío para conservar)' : 'Contraseña API'}>
                <input className={INPUT_CLS} type="password" value={form.api_password} onChange={(e) => setField('api_password', e.target.value)} />
              </Field>
              <Field label="IP pública (router_pub)">
                <input className={INPUT_CLS} value={form.router_pub} onChange={(e) => setField('router_pub', e.target.value)} placeholder="138.59.175.5" />
              </Field>
              <Field label="ISPCube node_id">
                <input className={INPUT_CLS} type="number" value={form.ispcube_node_id} onChange={(e) => setField('ispcube_node_id', e.target.value)} />
              </Field>
              <Field label="Nombre en ISPCube">
                <input className={INPUT_CLS} value={form.ispcube_name} onChange={(e) => setField('ispcube_name', e.target.value)} />
              </Field>
              <Field label="Notas">
                <input className={INPUT_CLS} value={form.notes} onChange={(e) => setField('notes', e.target.value)} />
              </Field>
              <label className="flex items-center gap-2 pt-6">
                <input type="checkbox" checked={form.enabled} onChange={(e) => setField('enabled', e.target.checked)} className="h-4 w-4" />
                <span className="text-sm text-zinc-300">Habilitado</span>
              </label>
            </div>

            <div className="mt-6 flex justify-end gap-2">
              <button
                onClick={() => setModalOpen(false)}
                className="rounded-lg border border-zinc-700 px-3 py-2 text-sm text-zinc-300 hover:bg-zinc-800"
              >
                Cancelar
              </button>
              <button
                onClick={submit}
                disabled={saving || !form.name || !form.management_ip}
                className="inline-flex items-center gap-2 rounded-lg bg-purple-600 px-3 py-2 text-sm font-medium text-white hover:bg-purple-500 disabled:opacity-50"
              >
                {saving && <Loader size={14} className="animate-spin" />} Guardar
              </button>
            </div>
          </div>
        </div>
      )}

      {telegrafOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-3xl max-h-[90vh] flex flex-col rounded-xl border border-zinc-800 bg-zinc-950 p-5 shadow-2xl">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-lg font-semibold text-white">Middleware Telegraf (por pools)</h2>
              <button onClick={() => setTelegrafOpen(false)} className="text-zinc-400 hover:text-white">
                <X size={18} />
              </button>
            </div>

            {telegrafResult && (
              <div className={`mb-3 rounded-lg border px-3 py-2 text-xs ${telegrafResult.ok ? 'border-emerald-800 bg-emerald-950/50 text-emerald-200' : 'border-rose-800 bg-rose-950/50 text-rose-200'}`}>
                <p className="font-medium mb-1">{telegrafResult.ok ? 'Publicado y recargado' : 'Falló'}</p>
                <p className="whitespace-pre-wrap opacity-90">{telegrafResult.detail}</p>
                {telegrafResult.test_output && (
                  <pre className="mt-2 whitespace-pre-wrap opacity-80">{telegrafResult.test_output}</pre>
                )}
              </div>
            )}

            {telegrafLoading ? (
              <div className="flex items-center gap-2 text-sm text-zinc-400 py-8 justify-center">
                <Loader size={16} className="animate-spin" /> Generando preview…
              </div>
            ) : (
              <pre className="flex-1 overflow-auto rounded-lg border border-zinc-800 bg-zinc-900 p-3 text-xs text-zinc-300 whitespace-pre-wrap">
                {telegrafPreview}
              </pre>
            )}

            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setTelegrafOpen(false)}
                className="rounded-lg border border-zinc-700 px-3 py-2 text-sm text-zinc-300 hover:bg-zinc-800"
              >
                Cerrar
              </button>
              {canManage && (
                <button
                  onClick={handleDeployTelegraf}
                  disabled={telegrafDeploying || telegrafLoading}
                  className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                >
                  {telegrafDeploying ? <Loader size={14} className="animate-spin" /> : <Send size={14} />} Publicar (deploy)
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
