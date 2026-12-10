import React, { useEffect, useState } from 'react';
import { useAuth } from '@/context/AuthContext';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Loader,
  Pencil,
  Plus,
  Server,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import oltsService from '@/services/olts.service';
import nodesService from '@/services/nodes.service';

const INPUT_CLS =
  'w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded text-sm text-white focus:outline-none focus:border-emerald-600';

const EMPTY_FORM = {
  name: '',
  vendor: 'huawei',
  model: '',
  node_id: '',
  host: '',
  ssh_port: '22',
  ssh_username: '',
  ssh_password: '',
  snmp_version: '2c',
  snmp_port: '161',
  snmp_community: '',
  omci_mode: 'vendor',
  data_vlan: '',
  enabled: true,
  notes: '',
  access_method: 'auto',
  telnet_port: '23',
  telnet_username: '',
  telnet_password: '',
  smartolt_olt_id: '',
  uplinks: [],
};

function StatusBadge({ olt }) {
  if (olt.last_check_ok === true) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-900/50 text-emerald-300 text-xs">
        <CheckCircle2 size={12} /> OK
      </span>
    );
  }
  if (olt.last_check_ok === false) {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-900/50 text-rose-300 text-xs">
        <AlertCircle size={12} /> Falló
      </span>
    );
  }
  return <span className="text-xs text-zinc-500">Sin test</span>;
}

function IntegrationBadge({ olt }) {
  const s = olt.integration_status;
  if (s === 'ok') {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-900/50 text-emerald-300 text-xs">
        <CheckCircle2 size={12} /> Integrada
      </span>
    );
  }
  if (s === 'failed') {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-900/50 text-rose-300 text-xs">
        <AlertCircle size={12} /> Falló
      </span>
    );
  }
  if (s === 'running') {
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-900/50 text-amber-300 text-xs">
        <Loader size={12} className="animate-spin" /> Integrando
      </span>
    );
  }
  return <span className="text-xs text-zinc-500">Pendiente</span>;
}

function Field({ label, children }) {
  return (
    <label className="block">
      <span className="block text-xs text-zinc-400 mb-1">{label}</span>
      {children}
    </label>
  );
}

export default function OltPage() {
  const { capabilities } = useAuth();
  const canManage =
    Array.isArray(capabilities) && (capabilities.includes('*') || capabilities.includes('olts.manage'));

  const [olts, setOlts] = useState([]);
  const [nodes, setNodes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState(null);
  const [testResult, setTestResult] = useState(null);
  const [integrateOpen, setIntegrateOpen] = useState(false);
  const [integrateOlt, setIntegrateOlt] = useState(null);
  const [integrateRunId, setIntegrateRunId] = useState(null);
  const [integrateRun, setIntegrateRun] = useState(null);
  const [provisionSnmp, setProvisionSnmp] = useState(false);
  const [community, setCommunity] = useState('emerald_ro');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setOlts(await oltsService.listOlts());
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al cargar OLTs');
    } finally {
      setLoading(false);
    }
  };

  const loadNodes = async () => {
    try {
      setNodes(await nodesService.listNodes());
    } catch {
      /* noop */
    }
  };

  useEffect(() => {
    load();
    loadNodes();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openCreate = () => {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setModalOpen(true);
  };

  const openEdit = (olt) => {
    setEditingId(olt.id);
    setForm({
      name: olt.name,
      vendor: olt.vendor,
      model: olt.model ?? '',
      node_id: olt.node_id != null ? String(olt.node_id) : '',
      host: olt.host,
      ssh_port: String(olt.ssh_port ?? 22),
      ssh_username: olt.ssh_username ?? '',
      ssh_password: '',
      snmp_version: olt.snmp_version ?? '2c',
      snmp_port: String(olt.snmp_port ?? 161),
      snmp_community: '',
      omci_mode: olt.omci_mode ?? 'vendor',
      data_vlan: olt.data_vlan != null ? String(olt.data_vlan) : '',
      enabled: !!olt.enabled,
      notes: olt.notes ?? '',
      access_method: olt.access_method ?? 'auto',
      telnet_port: String(olt.telnet_port ?? 23),
      telnet_username: olt.telnet_username ?? '',
      telnet_password: '',
      smartolt_olt_id: olt.smartolt_olt_id != null ? String(olt.smartolt_olt_id) : '',
      uplinks: (olt.uplinks || []).map((u) => ({
        node_id: u.node_id != null ? String(u.node_id) : '',
        vlan: u.vlan != null ? String(u.vlan) : '',
      })),
    });
    setModalOpen(true);
  };

  const setField = (field, value) => setForm((prev) => ({ ...prev, [field]: value }));

  const addUplink = () =>
    setForm((prev) => ({ ...prev, uplinks: [...(prev.uplinks || []), { node_id: '', vlan: '' }] }));

  const removeUplink = (idx) =>
    setForm((prev) => ({ ...prev, uplinks: (prev.uplinks || []).filter((_, i) => i !== idx) }));

  const updateUplink = (idx, field, value) =>
    setForm((prev) => ({
      ...prev,
      uplinks: (prev.uplinks || []).map((u, i) => (i === idx ? { ...u, [field]: value } : u)),
    }));

  const buildPayload = () => {
    const payload = {
      name: form.name,
      vendor: form.vendor,
      model: form.model || null,
      node_id: form.node_id ? Number(form.node_id) : null,
      host: form.host,
      ssh_port: Number(form.ssh_port || 22),
      ssh_username: form.ssh_username || null,
      snmp_version: form.snmp_version || '2c',
      snmp_port: Number(form.snmp_port || 161),
      omci_mode: form.omci_mode || 'vendor',
      data_vlan: form.data_vlan ? Number(form.data_vlan) : null,
      enabled: !!form.enabled,
      notes: form.notes || null,
      access_method: form.access_method || 'auto',
      telnet_port: Number(form.telnet_port || 23),
      telnet_username: form.telnet_username || null,
      smartolt_olt_id: form.smartolt_olt_id ? Number(form.smartolt_olt_id) : null,
      uplinks: (form.uplinks || [])
        .filter((u) => u.node_id)
        .map((u) => ({
          node_id: Number(u.node_id),
          vlan: u.vlan ? Number(u.vlan) : null,
        })),
    };
    // Solo enviamos credenciales si el usuario escribió algo (evita limpiarlas).
    if (form.ssh_password) payload.ssh_password = form.ssh_password;
    if (form.snmp_community) payload.snmp_community = form.snmp_community;
    if (form.telnet_password) payload.telnet_password = form.telnet_password;
    return payload;
  };

  const submit = async () => {
    if (!form.name || !form.host) return;
    setSaving(true);
    setError(null);
    try {
      if (editingId) {
        await oltsService.updateOlt(editingId, buildPayload());
      } else {
        await oltsService.createOlt(buildPayload());
      }
      setModalOpen(false);
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al guardar OLT');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (olt) => {
    if (!window.confirm(`¿Eliminar la OLT "${olt.name}"?`)) return;
    try {
      await oltsService.deleteOlt(olt.id);
      load();
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al eliminar OLT');
    }
  };

  const handleTest = async (olt) => {
    setTestingId(olt.id);
    setTestResult(null);
    try {
      const res = await oltsService.testOlt(olt.id);
      setTestResult({ id: olt.id, ...res });
      load();
    } catch (err) {
      setTestResult({ id: olt.id, ok: false, detail: err?.response?.data?.detail || err.message || 'Error al probar' });
    } finally {
      setTestingId(null);
    }
  };

  const openIntegrate = (olt) => {
    setIntegrateOlt(olt);
    setIntegrateRunId(null);
    setIntegrateRun(null);
    setProvisionSnmp(false);
    setCommunity('emerald_ro');
    setIntegrateOpen(true);
  };

  const startIntegration = async () => {
    if (!integrateOlt) return;
    try {
      const res = await oltsService.integrateOlt(integrateOlt.id, {
        provision_snmp: provisionSnmp,
        community,
      });
      setIntegrateRunId(res.run_id);
    } catch (err) {
      setError(err?.response?.data?.detail || err.message || 'Error al iniciar integración');
    }
  };

  const closeIntegrate = () => {
    setIntegrateOpen(false);
    setIntegrateRunId(null);
    setIntegrateRun(null);
    setIntegrateOlt(null);
  };

  useEffect(() => {
    if (!integrateRunId) return;
    let cancelled = false;
    let timer;
    const tick = async () => {
      if (cancelled) return;
      try {
        const r = await oltsService.getIntegrationRun(integrateRunId);
        if (cancelled) return;
        setIntegrateRun(r);
        if (r.status !== 'running') {
          load();
          return;
        }
      } catch {
        /* noop */
      }
      timer = setTimeout(tick, 2000);
    };
    timer = setTimeout(tick, 500);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [integrateRunId]);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">OLTs</h1>
          <p className="text-sm text-zinc-400">Registro dinámico de OLTs y estado de conectividad (SNMP/SSH).</p>
        </div>
        {canManage && (
          <button
            type="button"
            onClick={openCreate}
            className="inline-flex items-center gap-2 px-3 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-sm font-medium text-white"
          >
            <Plus size={16} /> Nueva OLT
          </button>
        )}
      </div>

      {error && (
        <div className="p-3 rounded-lg border border-rose-800/50 bg-rose-950/30 text-rose-200 text-sm flex gap-2">
          <AlertCircle size={16} className="flex-shrink-0" /> {error}
        </div>
      )}

      {loading ? (
        <div className="flex items-center justify-center py-16 text-zinc-400">
          <Loader size={20} className="animate-spin mr-2" /> Cargando OLTs...
        </div>
      ) : olts.length === 0 ? (
        <div className="p-8 rounded-xl border border-dashed border-zinc-800 text-center text-zinc-500">
          Sin OLTs registradas. {canManage && 'Creá la primera con "Nueva OLT".'}
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-zinc-800">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-zinc-900 text-left text-xs text-zinc-500 uppercase">
                <th className="px-3 py-2 font-semibold">Nombre</th>
                <th className="px-3 py-2 font-semibold">Vendor</th>
                <th className="px-3 py-2 font-semibold">Host</th>
                <th className="px-3 py-2 font-semibold">Nodo</th>
                <th className="px-3 py-2 font-semibold">OMCI</th>
                <th className="px-3 py-2 font-semibold">Estado</th>
                <th className="px-3 py-2 font-semibold">Integración</th>
                <th className="px-3 py-2 font-semibold text-right">Acciones</th>
              </tr>
            </thead>
            <tbody>
              {olts.map((olt) => (
                <React.Fragment key={olt.id}>
                  <tr className="border-t border-zinc-800 hover:bg-zinc-900/50">
                    <td className="px-3 py-2 text-white font-medium">
                      <span className="inline-flex items-center gap-2">
                        <Server size={14} className="text-emerald-300" /> {olt.name}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-zinc-300">{olt.vendor}</td>
                    <td className="px-3 py-2 text-zinc-300 font-mono">{olt.host}</td>
                    <td className="px-3 py-2 text-zinc-300">{olt.node_name || (olt.node_id ? `#${olt.node_id}` : '—')}</td>
                    <td className="px-3 py-2 text-zinc-300">{olt.omci_mode}</td>
                    <td className="px-3 py-2"><StatusBadge olt={olt} /></td>
                    <td className="px-3 py-2"><IntegrationBadge olt={olt} /></td>
                    <td className="px-3 py-2">
                      <div className="flex items-center justify-end gap-1">
                        <button
                          type="button"
                          onClick={() => handleTest(olt)}
                          disabled={testingId === olt.id}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-zinc-300 hover:bg-zinc-800 disabled:opacity-50"
                        >
                          {testingId === olt.id ? <Loader size={13} className="animate-spin" /> : <Activity size={13} />} Probar
                        </button>
                        {canManage && (
                          <>
                            <button type="button" onClick={() => openIntegrate(olt)} className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-emerald-300 hover:bg-zinc-800">
                              <Zap size={13} /> Integrar
                            </button>
                            <button type="button" onClick={() => openEdit(olt)} className="p-1.5 rounded text-zinc-400 hover:bg-zinc-800 hover:text-white">
                              <Pencil size={14} />
                            </button>
                            <button type="button" onClick={() => handleDelete(olt)} className="p-1.5 rounded text-zinc-400 hover:bg-rose-900/40 hover:text-rose-300">
                              <Trash2 size={14} />
                            </button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                  {testResult && testResult.id === olt.id && (
                    <tr className="border-t border-zinc-800 bg-zinc-900/40">
                      <td colSpan={8} className="px-3 py-2 text-xs text-zinc-300">
                        <span className={testResult.ok ? 'text-emerald-300' : 'text-rose-300'}>
                          {testResult.ok ? '✓' : '✗'} {testResult.detail}
                        </span>
                        {testResult.snmp && <span className="block text-zinc-500">SNMP: {testResult.snmp.detail}</span>}
                        {testResult.ssh && <span className="block text-zinc-500">SSH: {testResult.ssh.detail}</span>}
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {modalOpen && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4">
          <div className="bg-zinc-900 border border-zinc-700 rounded-xl p-5 w-full max-w-2xl space-y-4 max-h-[90vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-semibold text-white">{editingId ? 'Editar OLT' : 'Nueva OLT'}</h3>
              <button type="button" onClick={() => setModalOpen(false)} className="text-zinc-500 hover:text-zinc-300"><X size={18} /></button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <Field label="Nombre *">
                <input value={form.name} onChange={(e) => setField('name', e.target.value)} className={INPUT_CLS} />
              </Field>
              <Field label="Vendor">
                <select value={form.vendor} onChange={(e) => setField('vendor', e.target.value)} className={INPUT_CLS}>
                  <option value="huawei">Huawei</option>
                  <option value="zte">ZTE</option>
                  <option value="tplink">TP-Link</option>
                  <option value="generic">Genérico</option>
                </select>
              </Field>
              <Field label="Modelo">
                <input value={form.model} onChange={(e) => setField('model', e.target.value)} className={INPUT_CLS} placeholder="MA5800-X2, C600..." />
              </Field>
              <Field label="Nodo ID">
                <input value={form.node_id} onChange={(e) => setField('node_id', e.target.value)} className={INPUT_CLS} placeholder="Opcional" />
              </Field>
              <Field label="SmartOLT OLT ID">
                <input value={form.smartolt_olt_id} onChange={(e) => setField('smartolt_olt_id', e.target.value)} className={INPUT_CLS} placeholder="ID en SmartOLT" />
              </Field>
              <Field label="Host / IP *">
                <input value={form.host} onChange={(e) => setField('host', e.target.value)} className={INPUT_CLS} placeholder="10.0.0.1" />
              </Field>
              <Field label="Data VLAN">
                <input value={form.data_vlan} onChange={(e) => setField('data_vlan', e.target.value)} className={INPUT_CLS} placeholder="Opcional" />
              </Field>
            </div>

            <div className="border-t border-zinc-800 pt-3">
              <p className="text-xs text-zinc-500 uppercase tracking-wide mb-2">SSH / OMCI</p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Field label="Puerto SSH">
                  <input value={form.ssh_port} onChange={(e) => setField('ssh_port', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Usuario SSH">
                  <input value={form.ssh_username} onChange={(e) => setField('ssh_username', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Password SSH">
                  <input type="password" value={form.ssh_password} onChange={(e) => setField('ssh_password', e.target.value)} className={INPUT_CLS} placeholder={editingId ? 'Dejar vacío para conservar' : ''} />
                </Field>
              </div>
            </div>

            <div className="border-t border-zinc-800 pt-3">
              <p className="text-xs text-zinc-500 uppercase tracking-wide mb-2">Acceso / Telnet (fallback)</p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Field label="Método de acceso">
                  <select value={form.access_method} onChange={(e) => setField('access_method', e.target.value)} className={INPUT_CLS}>
                    <option value="auto">Auto (SSH → Telnet)</option>
                    <option value="ssh">Solo SSH</option>
                    <option value="telnet">Solo Telnet</option>
                  </select>
                </Field>
                <Field label="Puerto Telnet">
                  <input value={form.telnet_port} onChange={(e) => setField('telnet_port', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Usuario Telnet">
                  <input value={form.telnet_username} onChange={(e) => setField('telnet_username', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Password Telnet">
                  <input type="password" value={form.telnet_password} onChange={(e) => setField('telnet_password', e.target.value)} className={INPUT_CLS} placeholder={editingId ? 'Dejar vacío para conservar' : ''} />
                </Field>
              </div>
            </div>

            <div className="border-t border-zinc-800 pt-3">
              <p className="text-xs text-zinc-500 uppercase tracking-wide mb-2">SNMP</p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <Field label="Versión">
                  <input value={form.snmp_version} onChange={(e) => setField('snmp_version', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Puerto SNMP">
                  <input value={form.snmp_port} onChange={(e) => setField('snmp_port', e.target.value)} className={INPUT_CLS} />
                </Field>
                <Field label="Community">
                  <input type="password" value={form.snmp_community} onChange={(e) => setField('snmp_community', e.target.value)} className={INPUT_CLS} placeholder={editingId ? 'Dejar vacío para conservar' : ''} />
                </Field>
              </div>
            </div>

            <div className="border-t border-zinc-800 pt-3">
              <div className="flex items-center justify-between mb-2">
                <p className="text-xs text-zinc-500 uppercase tracking-wide">Routers de uplink</p>
                <button type="button" onClick={addUplink} className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-emerald-300 hover:bg-zinc-800">
                  <Plus size={13} /> Agregar uplink
                </button>
              </div>
              {form.vendor === 'huawei' && (form.uplinks || []).some((u) => u.node_id && !u.vlan) && (
                <p className="text-xs text-amber-400 mb-2">
                  Huawei requiere VLAN para desambiguar por FDB en routers multi-OLT. Completá la VLAN en los uplinks sin ella.
                </p>
              )}
              {(form.uplinks || []).length === 0 ? (
                <p className="text-xs text-zinc-600">Sin uplinks manuales. Agregá el router y la VLAN que conecta esta OLT.</p>
              ) : (
                <div className="space-y-2">
                  {(form.uplinks || []).map((u, idx) => (
                    <div key={idx} className="flex items-end gap-2">
                      <div className="flex-1">
                        <span className="block text-xs text-zinc-400 mb-1">Router</span>
                        <select value={u.node_id} onChange={(e) => updateUplink(idx, 'node_id', e.target.value)} className={INPUT_CLS}>
                          <option value="">Seleccionar router...</option>
                          {nodes.map((n) => (
                            <option key={n.id} value={n.id}>
                              {n.name} ({n.router_pub || n.management_ip})
                            </option>
                          ))}
                        </select>
                      </div>
                      <div className="w-28">
                        <span className="block text-xs text-zinc-400 mb-1">VLAN</span>
                        <input value={u.vlan} onChange={(e) => updateUplink(idx, 'vlan', e.target.value)} className={INPUT_CLS} placeholder="ej. 700" />
                      </div>
                      <button type="button" onClick={() => removeUplink(idx)} className="p-2 rounded text-zinc-500 hover:bg-rose-900/40 hover:text-rose-300">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <Field label="Modo OMCI">
                <select value={form.omci_mode} onChange={(e) => setField('omci_mode', e.target.value)} className={INPUT_CLS}>
                  <option value="vendor">vendor</option>
                  <option value="multivendor">multivendor</option>
                </select>
              </Field>
              <label className="flex items-center gap-2 text-sm text-zinc-300 pt-5">
                <input type="checkbox" checked={form.enabled} onChange={(e) => setField('enabled', e.target.checked)} />
                Habilitada
              </label>
            </div>

            <Field label="Notas">
              <textarea value={form.notes} onChange={(e) => setField('notes', e.target.value)} rows={2} className={INPUT_CLS} />
            </Field>

            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setModalOpen(false)} className="px-3 py-1.5 rounded text-sm text-zinc-300 hover:bg-zinc-800">Cancelar</button>
              <button type="button" onClick={submit} disabled={saving || !form.name || !form.host} className="px-3 py-1.5 rounded text-sm bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white">
                {saving ? 'Guardando...' : 'Guardar'}
              </button>
            </div>
          </div>
        </div>
      )}

      {integrateOpen && integrateOlt && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4">
          <div className="bg-zinc-900 border border-zinc-700 rounded-xl p-5 w-full max-w-2xl space-y-4 max-h-[90vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-semibold text-white">Integrar OLT — {integrateOlt.name}</h3>
              <button type="button" onClick={closeIntegrate} className="text-zinc-500 hover:text-zinc-300"><X size={18} /></button>
            </div>

            {!integrateRunId && (
              <div className="space-y-3">
                <Field label="Community SNMP">
                  <input value={community} onChange={(e) => setCommunity(e.target.value)} className={INPUT_CLS} />
                </Field>
                <label className="flex items-center gap-2 text-sm text-zinc-300">
                  <input type="checkbox" checked={provisionSnmp} onChange={(e) => setProvisionSnmp(e.target.checked)} />
                  Provisionar community automáticamente (read-only, no toca las existentes)
                </label>
                <div className="flex justify-end gap-2">
                  <button type="button" onClick={closeIntegrate} className="px-3 py-1.5 rounded text-sm text-zinc-300 hover:bg-zinc-800">Cancelar</button>
                  <button type="button" onClick={startIntegration} className="px-3 py-1.5 rounded text-sm bg-emerald-600 hover:bg-emerald-700 text-white">Comenzar integración</button>
                </div>
              </div>
            )}

            {integrateRun && (
              <div className="space-y-2">
                <p className="text-sm text-zinc-300">
                  Estado:{' '}
                  <span className={integrateRun.status === 'ok' ? 'text-emerald-300' : integrateRun.status === 'failed' ? 'text-rose-300' : 'text-amber-300'}>
                    {integrateRun.status}
                  </span>
                </p>
                {(integrateRun.steps || []).map((s) => (
                  <div key={s.id} className="p-2 rounded bg-zinc-800/50 border border-zinc-700/50">
                    <div className="flex items-center gap-2 text-xs">
                      <span className={s.status === 'ok' ? 'text-emerald-300' : s.status === 'failed' ? 'text-rose-300' : s.status === 'skipped' ? 'text-zinc-500' : 'text-amber-300'}>
                        {s.status === 'ok' ? '✓' : s.status === 'failed' ? '✗' : s.status === 'skipped' ? '−' : '…'}
                      </span>
                      <span className="font-medium text-zinc-200">{s.sequence}. {s.name}</span>
                    </div>
                    {s.output && <pre className="mt-1 text-[11px] text-zinc-400 whitespace-pre-wrap max-h-40 overflow-y-auto">{s.output}</pre>}
                  </div>
                ))}
                {integrateRun.status !== 'running' && (
                  <div className="flex justify-end">
                    <button type="button" onClick={closeIntegrate} className="px-3 py-1.5 rounded text-sm bg-zinc-700 hover:bg-zinc-600 text-zinc-200">Cerrar</button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
