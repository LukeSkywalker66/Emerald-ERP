import React, { useState, useEffect } from 'react';
import { useParams, useNavigate, useLocation } from 'react-router-dom';
import {
  ChevronLeft,
  ExternalLink,
  Play,
  CheckCircle2,
  AlertCircle,
  Loader,
  User,
  MapPin,
  Phone,
  Clock,
  Wifi,
  Package,
  Plus,
  X,
  Wrench,
  Home,
  Zap,
  Activity,
  ClipboardList,
  Users,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from '@/components/ui/dialog';
import workOrdersService from '@/services/workOrders.service';
import beholderService from '@/services/beholder.service';
import workOrderTypesService from '@/services/workOrderTypes.service';
import useMaterialSelector from '@/components/work-orders/useMaterialSelector';
import MaterialSelectorForm from '@/components/work-orders/MaterialSelectorForm';
import { useAuth } from '@/context/AuthContext';
import { normalizeRole } from '@/utils/permissions';
import CloseWorkOrderDialog from '@/components/work-orders/CloseWorkOrderDialog';
import WorkOrderCompletedSummary from '@/components/work-orders/WorkOrderCompletedSummary';
import WorkOrderUpdatesPanel from '@/components/work-orders/WorkOrderUpdatesPanel';
import UpdateLocationModal from '@/components/ui/UpdateLocationModal';

// Mapeo de tipos de OT
const OT_TYPE_ICONS = {
  repair: { icon: Wrench, label: 'Soporte', color: 'text-emerald-400' },
  install: { icon: Home, label: 'Instalación', color: 'text-blue-400' },
  pickup: { icon: Package, label: 'Retiro', color: 'text-amber-400' },
  infrastructure: { icon: Zap, label: 'Infraestructura', color: 'text-purple-400' },
};

const PRIORITY_CONFIG = {
  critical: {
    label: 'Crítica',
    className: 'bg-rose-500/15 border-rose-500/50 text-rose-200',
  },
  high: {
    label: 'Alta',
    className: 'bg-amber-500/15 border-amber-500/50 text-amber-200',
  },
  medium: {
    label: 'Media',
    className: 'bg-blue-500/15 border-blue-500/50 text-blue-200',
  },
  low: {
    label: 'Baja',
    className: 'bg-zinc-700/60 border-zinc-600 text-zinc-200',
  },
};

// Subtipos de tickets internos (OT de infraestructura).
const INTERNAL_SUBTYPE_LABELS = {
  poles: 'Postes',
  fiber_street: 'Fibra en calle',
  nap: 'NAP / Caja de distribución',
  node_maintenance: 'Mantenimiento de nodo',
  tower: 'Mantenimiento de torre',
  power: 'Grupo electrógeno',
  office: 'Oficina local',
  other: 'Otra tarea interna',
};

// Timer Component
function Timer({ startedAt }) {
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (!startedAt) return;

    const interval = setInterval(() => {
      const diff = Date.now() - new Date(startedAt).getTime();
      setElapsed(Math.floor(diff / 1000));
    }, 1000);

    return () => clearInterval(interval);
  }, [startedAt]);

  const hours = Math.floor(elapsed / 3600);
  const minutes = Math.floor((elapsed % 3600) / 60);
  const seconds = elapsed % 60;

  return (
    <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-emerald-950/30 border border-emerald-500/30">
      <Clock size={14} className="text-emerald-400" />
      <span className="font-mono text-emerald-300 text-sm">
        {String(hours).padStart(2, '0')}:{String(minutes).padStart(2, '0')}:{String(seconds).padStart(2, '0')}
      </span>
    </div>
  );
}

// Material Item
function MaterialItem({ item, onRemove, disabled }) {
  return (
    <div className="flex items-center justify-between p-2 rounded bg-zinc-800/50 border border-zinc-700/50">
      <div className="flex-1 min-w-0">
        <p className="text-sm text-zinc-200 truncate">
          {item.serial_number || item.product_name || `Producto #${item.product_id}`}
        </p>
        <p className="text-xs text-zinc-500">Qty: {item.quantity}</p>
      </div>
      {!disabled && (
        <button
          type="button"
          onClick={() => onRemove(item.id)}
          aria-label="Eliminar material"
          title="Eliminar material"
          className="flex-shrink-0 p-2 rounded-lg text-rose-300 hover:bg-rose-900/40 hover:text-rose-200 active:bg-rose-900/60 transition-colors"
        >
          <X size={16} />
        </button>
      )}
    </div>
  );
}

export default function WorkOrderExecutionPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  const role = normalizeRole(user?.role);

  const needsInspection = Boolean(location.state?.needsInspection);
  const inspectionBlockMessage =
    location.state?.inspectionMessage || 'Complete la inspección del vehículo primero';
  // Equipos Bloqueados: si el técnico tiene una OT vencida sin cerrar,
  // puede VER cualquier OT y cerrar la vencida, pero no INICIAR tareas nuevas.
  const blockNewTasks = Boolean(location.state?.blockNewTasks);

  // State
  const [workOrder, setWorkOrder] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState(null);
  const [otTypeMap, setOtTypeMap] = useState({});

  // Dialogs
  const [showMaterialDialog, setShowMaterialDialog] = useState(false);
  const [showCloseDialog, setShowCloseDialog] = useState(false);
  const [showLocationModal, setShowLocationModal] = useState(false);
  const [showCancelDialog, setShowCancelDialog] = useState(false);

  // Material selector compartido (hook unificado)
  const materialState = useMaterialSelector(id, {
    teamId: workOrder?.team_id ?? null,
    technicianId: workOrder?.technician_id ?? null,
  });

  const [isSubmitting, setIsSubmitting] = useState(false);
  
  // Beholder diagnosis state
  const [beholderData, setBeholderData] = useState(null);
  const [beholderLoading, setBeholderLoading] = useState(false);
  const [beholderError, setBeholderError] = useState(null);

  // Load WO
  useEffect(() => {
    loadWorkOrder();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const loadWorkOrder = async () => {
    try {
      setIsLoading(true);
      setError(null);
      const data = await workOrdersService.getWorkOrderDetail(id);
      setWorkOrder(data);
    } catch (err) {
      setError(err.message || 'Error al cargar OT');
      console.error('Error loading work order:', err);
    } finally {
      setIsLoading(false);
    }
  };

  // Cargar tipos de OT desde DB
  useEffect(() => {
    workOrderTypesService.getWorkOrderTypes(false)
      .then((types) => setOtTypeMap(workOrderTypesService.buildTypeMap(types)))
      .catch(() => {});
  }, []);

  // Cargar inventario cuando se abre el modal de materiales (usando hook compartido)
  useEffect(() => {
    if (showMaterialDialog) {
      materialState.loadInventory();
    }
  }, [showMaterialDialog]);

  const handleStartWork = async () => {
    try {
      setIsSubmitting(true);
      const updated = await workOrdersService.updateWorkOrder(id, {
        status: 'in_progress',
        started_at: new Date().toISOString(),
      });
      setWorkOrder(updated);
    } catch (err) {
      if (err.response?.status === 423) {
        const reason = err.response?.headers?.['x-locked-reason'];
        if (reason === 'LOCKED_PAST_DATE') {
          alert('⛔ OT vencida. No se puede iniciar.\n\nUse el botón "Cerrar OT" para completarla o marcarla como no realizada.');
        } else if (reason === 'LOCKED_COMPLETED') {
          alert('🔒 OT ya completada. No se puede modificar.');
        } else if (reason === 'LOCKED_CANCELLED') {
          alert('🚫 OT cancelada. No se puede iniciar.');
        } else {
          alert('🔒 OT bloqueada: ' + (err.response?.data?.detail || err.message));
        }
      } else if (err.response?.status === 409) {
        const detail = err.response?.data?.detail;
        alert(
          typeof detail === 'string'
            ? detail
            : 'No podés iniciar esta tarea: la cuadrilla ya tiene otra tarea en curso.'
        );
      } else {
        alert('Error al iniciar trabajo: ' + (err.response?.data?.detail || err.message));
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleAddMaterialFromDialog = async () => {
    const result = await materialState.addMaterial();
    if (result.success) {
      await loadWorkOrder();
      setShowMaterialDialog(false);
      materialState.resetForm();
    }
  };

  const handleRemoveMaterial = async (itemId) => {
    if (!confirm('¿Eliminar este material?')) return;

    const result = await materialState.removeMaterial(itemId);
    if (result.success) {
      setWorkOrder((prev) => ({
        ...prev,
        items: prev.items.filter((i) => i.id !== itemId),
      }));
    }
  };

  const handleLocationSaved = async () => {
    await loadWorkOrder();
    setShowLocationModal(false);
  };

  const handleCloseWorkOrder = async () => {
    try {
      setIsSubmitting(true);
      const updated = await workOrdersService.getWorkOrderDetail(id);
      setWorkOrder(updated);
      setShowCloseDialog(false);

      setTimeout(() => navigate('/app/work-orders'), 1500);
    } catch (err) {
      console.error('[ERROR] Failed to reload WO after completion:', err);
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCancelStart = async () => {
    try {
      setIsSubmitting(true);
      const updated = await workOrdersService.cancelWorkOrderStart(id);
      setWorkOrder(updated);
      setShowCancelDialog(false);
      navigate('/app/work-orders');
    } catch (err) {
      alert(
        'Error al cancelar el inicio: ' +
          (err.response?.data?.detail || err.message)
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCheckBeholder = async () => {
    const pppoeUser = workOrder?.ticket_info?.pppoe_username;

    if (!pppoeUser) {
      alert('No se encontró usuario PPPoE para este cliente');
      return;
    }

    try {
      setBeholderLoading(true);
      setBeholderError(null);

      console.log('Consultando Beholder para:', pppoeUser);
      const data = await beholderService.getDiagnosis(pppoeUser);

      setBeholderData(data);
      console.log('Diagnóstico recibido:', data);
    } catch (err) {
      let errorMsg = 'Error al consultar diagnóstico';
      
      // Manejar error 404 (usuario no encontrado)
      if (err?.response?.status === 404) {
        errorMsg = `Usuario PPPoE "${pppoeUser}" no encontrado en la red. Verifica que el cliente esté activo.`;
      } else if (err?.response?.data?.detail) {
        errorMsg = err.response.data.detail;
      } else if (err.message) {
        errorMsg = err.message;
      }
      
      setBeholderError(errorMsg);
      console.error('Error Beholder:', err);
    } finally {
      setBeholderLoading(false);
    }
  };

  // Loading state
  if (isLoading && !workOrder) {
    return (
      <div className="min-h-screen bg-zinc-950 flex items-center justify-center">
        <Loader className="text-emerald-400 animate-spin" size={40} />
      </div>
    );
  }

  // Error state
  if (error && !workOrder) {
    return (
      <div className="min-h-screen bg-zinc-950 flex items-center justify-center p-6">
        <div className="text-center">
          <AlertCircle className="mx-auto mb-4 text-rose-400" size={40} />
          <p className="text-rose-300 mb-4">{error}</p>
          <Button onClick={() => navigate(-1)} variant="outline">
            Volver
          </Button>
        </div>
      </div>
    );
  }

  const isActive = workOrder?.started_at && !workOrder?.completed_at;
  const isCompleted = !!workOrder?.completed_at;
  const isCancelled = workOrder?.status === 'cancelled';

  // OT vencida: scheduled_start superó el grace period de 5 minutos
  const isExpired = (() => {
    if (!workOrder?.scheduled_start) return false;
    if (isActive || isCompleted || isCancelled) return false;
    const scheduledDate = new Date(workOrder.scheduled_start);
    const fiveMinAgo = new Date(Date.now() - 5 * 60 * 1000);
    return scheduledDate < fiveMinAgo;
  })();
  // Type info desde DB (fallback a hardcoded)
  const otTypeInfo = otTypeMap[workOrder?.ot_type];
  const typeConfig = otTypeInfo
    ? { icon: Wrench, label: otTypeInfo.name, color: otTypeInfo.color?.replace('bg-', 'text-') || 'text-emerald-400' }
    : (OT_TYPE_ICONS[workOrder?.ot_type] || OT_TYPE_ICONS.repair);
  const TypeIcon = typeConfig.icon;
  const rawPriority =
    typeof workOrder?.ticket_info?.priority === 'string'
      ? workOrder.ticket_info.priority
      : typeof workOrder?.priority === 'string'
        ? workOrder.priority
        : 'medium';
  const normalizedPriority = rawPriority.toLowerCase();
  const priority = PRIORITY_CONFIG[normalizedPriority] || PRIORITY_CONFIG.medium;
  const assignmentLabel = workOrder?.team_name || workOrder?.technician_name || 'sin asignar';
  const isTeamAssignment = Boolean(workOrder?.team_name);
  const ticketId = workOrder?.ticket_info?.id || workOrder?.ticket_id;

  return (
    <div className="min-h-screen bg-zinc-950">
      {needsInspection && role === 'tecnico' && (
        <div className="sticky top-0 z-[60] border-b border-amber-700/60 bg-amber-950/80 px-4 md:px-6 py-2">
          <p className="text-xs md:text-sm text-amber-200">
            🚐 Control de vehículo pendiente: podés revisar la OT y preparar materiales, pero no podés iniciar/completar hasta cargar la inspección.
          </p>
        </div>
      )}

      {/* Header */}
      <div className="sticky top-0 z-50 bg-zinc-950/95 backdrop-blur border-b border-zinc-800 px-4 md:px-6 py-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <button
              onClick={() => navigate(-1)}
              className="p-2 hover:bg-zinc-900 rounded-lg transition"
            >
              <ChevronLeft className="text-emerald-400" size={20} />
            </button>

            <div className="flex items-center gap-2">
              <TypeIcon size={20} className={typeConfig.color} />
              <div>
                <h1 className="text-base md:text-lg font-bold text-white">
                  {typeConfig.label} #{workOrder?.id}
                </h1>
                <div className="flex items-center gap-2 flex-wrap">
                  <p className="text-xs text-zinc-500">
                    Ticket #{workOrder?.ticket_id}
                  </p>
                  <Badge variant="outline" className={`h-5 px-2 text-[10px] ${priority.className}`}>
                    Criticidad: {priority.label}
                  </Badge>
                </div>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {isActive && <Timer startedAt={workOrder.started_at} />}

            {/* Badge: OT Vencida */}
            {isExpired && (
              <Badge variant="outline" className="bg-rose-500/15 border-rose-500/40 text-rose-300 h-9 px-3 gap-1.5">
                <AlertCircle size={14} />
                Vencida
              </Badge>
            )}

            {isCancelled && (
              <Badge variant="outline" className="bg-zinc-700/40 border-zinc-600 text-zinc-400 h-9 px-3 gap-1.5">
                <AlertCircle size={14} />
                Cancelada
              </Badge>
            )}

            {/* OT no iniciada ni completada: botón Iniciar + Cerrar OT si vencida */}
            {!isCancelled && !isActive && !isCompleted && (
              <>
                <Button
                  size="sm"
                  onClick={handleStartWork}
                  disabled={isSubmitting || needsInspection || (blockNewTasks && !isExpired)}
                  title={
                    needsInspection
                      ? inspectionBlockMessage
                      : blockNewTasks && !isExpired
                        ? 'Tenés una OT vencida sin cerrar. Cerrala antes de iniciar una tarea nueva.'
                        : 'Iniciar trabajo'
                  }
                  className={`h-9 ${(blockNewTasks && !isExpired) ? 'bg-zinc-700 opacity-50 cursor-not-allowed' : 'bg-emerald-600 hover:bg-emerald-700'}`}
                >
                  <Play size={14} className="mr-1" />
                  Iniciar
                </Button>

                {isExpired && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setShowCloseDialog(true)}
                    className="h-9 border-emerald-700/50 text-emerald-300 hover:bg-emerald-950/30"
                    title="Abre el wizard de cierre (permite completar o marcar como no realizada)"
                  >
                    <CheckCircle2 size={14} className="mr-1" />
                    Cerrar OT
                  </Button>
                )}
              </>
            )}

            {isActive && (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setShowCancelDialog(true)}
                  disabled={isSubmitting}
                  title="Cancelar el inicio de la OT (se perderá el tiempo registrado)"
                  className="h-9 border-rose-700/50 text-rose-300 hover:bg-rose-950/30"
                >
                  <X size={14} className="mr-1" />
                  Cancelar
                </Button>

                <Button
                  size="sm"
                  onClick={() => setShowCloseDialog(true)}
                  disabled={needsInspection || isSubmitting}
                  title={needsInspection ? inspectionBlockMessage : 'Completar orden'}
                  className="bg-emerald-600 hover:bg-emerald-700 h-9"
                >
                  <CheckCircle2 size={14} className="mr-1" />
                  Completar
                </Button>
              </>
            )}

            {isCompleted && (
              <Badge variant="outline" className="bg-emerald-500/10 border-emerald-500/30 text-emerald-300 h-9 px-3">
                ✓ Completada
              </Badge>
            )}
          </div>
        </div>
      </div>

      {/* Main Content - Grid Layout */}
      <div className="px-4 md:px-6 py-4 md:py-6 grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* Columna Izquierda: Información */}
        <div className="space-y-4">
          {/* Ticket de Origen — siempre disponible */}
          {ticketId && (
            <Button
              variant="outline"
              onClick={() => navigate(`/app/tickets/${ticketId}`)}
              className="w-full h-11 justify-between border-emerald-600/50 text-emerald-300 hover:bg-emerald-900/30"
            >
              <span className="flex items-center gap-2">
                <ClipboardList size={16} />
                Ver Ticket de Origen #{ticketId}
              </span>
              <ExternalLink size={16} />
            </Button>
          )}

          {/* Cliente */}
          <div className="p-4 rounded-lg border border-zinc-800 bg-zinc-900/50">
            <h2 className="text-sm font-semibold text-white mb-3 flex items-center gap-2">
              <User size={16} className="text-emerald-400" />
              Datos del Cliente
            </h2>

            <div className="space-y-2 text-sm">
              <div>
                <p className="text-zinc-500 text-xs mb-1">Nombre</p>
                <p className="text-zinc-200 font-medium">
                  {workOrder?.ticket_info?.client_name || 'Sin cliente'}
                </p>
              </div>

              {workOrder?.ticket_info?.client_dni && (
                <div>
                  <p className="text-zinc-500 text-xs mb-1">DNI</p>
                  <p className="text-zinc-300 font-mono text-sm">
                    {workOrder.ticket_info.client_dni}
                  </p>
                </div>
              )}

              {/* Teléfono — siempre visible, con fallback si no hay dato */}
              <div>
                <p className="text-zinc-500 text-xs mb-1">Teléfono</p>
                {workOrder?.ticket_info?.contact_phone ? (
                  <a
                    href={`tel:${workOrder.ticket_info.contact_phone}`}
                    className="flex items-center gap-2 text-emerald-400 hover:text-emerald-300 text-sm"
                  >
                    <Phone size={14} className="flex-shrink-0" />
                    {workOrder.ticket_info.contact_phone}
                  </a>
                ) : (
                  <p className="text-zinc-500 text-sm italic">Sin teléfono registrado</p>
                )}
              </div>

              {workOrder?.ticket_info?.address && (
                <div>
                  <p className="text-zinc-500 text-xs mb-1">Dirección</p>
                  <div className="flex items-start gap-2">
                    <MapPin size={14} className="text-zinc-400 mt-0.5 flex-shrink-0" />
                    <p className="text-zinc-300 text-sm">
                      {workOrder.ticket_info.address}
                    </p>
                  </div>

                  {workOrder.ticket_info.address_parts && (
                    <div className="space-y-1 pl-6 text-xs text-zinc-400">
                      {Array.isArray(workOrder.ticket_info.address_parts.cross_streets) &&
                        workOrder.ticket_info.address_parts.cross_streets.length > 0 && (
                          <p>Entre calles: {workOrder.ticket_info.address_parts.cross_streets.join(' y ')}</p>
                        )}
                      {workOrder.ticket_info.address_parts.neighborhood && (
                        <p>Barrio/Localidad: {workOrder.ticket_info.address_parts.neighborhood}</p>
                      )}
                      {workOrder.ticket_info.address_parts.city && (
                        <p>
                          Ciudad: {[workOrder.ticket_info.address_parts.city.name, workOrder.ticket_info.address_parts.city.province].filter(Boolean).join(', ')}
                          {workOrder.ticket_info.address_parts.city.postal_code
                            ? ` (CP ${workOrder.ticket_info.address_parts.city.postal_code})`
                            : ''}
                        </p>
                      )}
                      {workOrder.ticket_info.address_parts.tax_residence && (
                        <p>Domicilio fiscal: {workOrder.ticket_info.address_parts.tax_residence}</p>
                      )}
                      {Array.isArray(workOrder.ticket_info.address_parts.extra) &&
                        workOrder.ticket_info.address_parts.extra.length > 0 && (
                          <p>Referencias: {workOrder.ticket_info.address_parts.extra.join(' | ')}</p>
                        )}
                    </div>
                  )}
                </div>
              )}

              {/* Google Maps Button — always visible, grayed if no coordinates */}
              <div className="mt-3">
                {workOrder?.latitude && workOrder?.longitude ? (
                  <a
                    href={`https://www.google.com/maps/search/?api=1&query=${workOrder.latitude},${workOrder.longitude}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg
                               bg-zinc-900 text-emerald-400 border border-emerald-500/50
                               hover:shadow-[0_0_10px_rgba(52,211,153,0.5)]
                               transition-all duration-200 text-xs"
                  >
                    <MapPin size={14} />
                    Abrir en Google Maps
                  </a>
                ) : (
                  <span
                    className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg
                               bg-zinc-900/50 text-zinc-600 border border-zinc-700/50
                               cursor-not-allowed text-xs opacity-50"
                  >
                    <MapPin size={14} />
                    Abrir en Google Maps
                  </span>
                )}

                {/* Actualizar Ubicación — always visible */}
                <button
                  onClick={() => setShowLocationModal(true)}
                  className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg
                             bg-zinc-900 text-amber-400 border border-amber-500/50
                             hover:shadow-[0_0_10px_rgba(251,191,36,0.3)]
                             transition-all duration-200 text-xs ml-2"
                >
                  <MapPin size={14} />
                  Actualizar Ubicación
                </button>
              </div>

              {workOrder?.ticket_info?.pppoe_username && (
                <div>
                  <p className="text-zinc-500 text-xs mb-1">Usuario PPPoE</p>
                  <p className="text-zinc-300 font-mono text-sm flex items-center gap-2">
                    <Wifi size={14} className="text-zinc-400 flex-shrink-0" />
                    {workOrder.ticket_info.pppoe_username}
                  </p>
                </div>
              )}

              {workOrder?.ticket_info?.plan_name && (
                <div>
                  <p className="text-zinc-500 text-xs mb-1">Plan</p>
                  <p className="text-zinc-300 text-sm">
                    {workOrder.ticket_info.plan_name}
                    {workOrder?.ticket_info?.plan_speed ? ` · ${workOrder.ticket_info.plan_speed}` : ''}
                  </p>
                </div>
              )}

              {workOrder?.ticket_info?.node_name && (
                <div>
                  <p className="text-zinc-500 text-xs mb-1">Nodo</p>
                  <p className="text-zinc-300 text-sm">
                    {workOrder.ticket_info.node_name}
                    {workOrder?.ticket_info?.node_ip ? ` (${workOrder.ticket_info.node_ip})` : ''}
                  </p>
                  {workOrder?.ticket_info?.vlans && (
                    <p className="text-zinc-400 text-xs mt-1">VLAN: {workOrder.ticket_info.vlans}</p>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Asignada a: (solo para admin/operator) */}
          {(role === 'admin' || role === 'operator') && (
            <div className="p-4 rounded-lg border border-emerald-800/50 bg-emerald-950/20">
              <p className="text-sm text-zinc-400 flex items-center gap-2">
                {isTeamAssignment ? (
                  <Users size={14} className="text-emerald-400" />
                ) : (
                  <User size={14} className="text-emerald-400" />
                )}
                <span className="text-zinc-500">Asignada a:</span>
                <span className="text-emerald-300 font-medium">
                  {assignmentLabel}
                </span>
              </p>
            </div>
          )}

          {/* Descripción / Notas de la OT */}
          {workOrder.notes && (
            <div className="p-4 rounded-lg border border-amber-800/50 bg-amber-950/20">
              <h2 className="text-sm font-semibold text-white mb-2 flex items-center gap-2">
                <ClipboardList size={16} className="text-amber-400" />
                Descripción del Trabajo
              </h2>
              {workOrder.custom_data?.internal_subtype && (
                <span className="inline-block px-2 py-1 mb-2 rounded-full text-xs font-medium border border-purple-500/40 bg-purple-500/10 text-purple-200">
                  {INTERNAL_SUBTYPE_LABELS[workOrder.custom_data.internal_subtype] || 'Interno'}
                </span>
              )}
              <p className="text-sm text-zinc-300 whitespace-pre-wrap">
                {workOrder.notes}
              </p>
            </div>
          )}

          {/* Detalles Técnicos */}
          {(workOrder?.ticket_info?.pppoe_username ||
            workOrder?.ticket_info?.plan_name ||
            workOrder?.ticket_info?.node_name ||
            workOrder?.ticket_info?.tv_account_username) && (
            <div className="p-4 rounded-lg border border-zinc-800 bg-zinc-900/50">
              <h2 className="text-sm font-semibold text-white mb-3 flex items-center gap-2">
                <Wifi size={16} className="text-cyan-400" />
                Detalles Técnicos
              </h2>

              <div className="grid grid-cols-2 gap-3 text-xs">
                {workOrder.ticket_info.pppoe_username && (
                  <div className="p-2 rounded bg-zinc-800/50">
                    <p className="text-zinc-500 mb-1">PPPoE</p>
                    <p className="font-mono text-zinc-200">
                      {workOrder.ticket_info.pppoe_username}
                    </p>
                  </div>
                )}

                {workOrder.ticket_info.plan_name && (
                  <div className="p-2 rounded bg-zinc-800/50">
                    <p className="text-zinc-500 mb-1">Plan</p>
                    <p className="text-zinc-200">
                      {workOrder.ticket_info.plan_name}
                      {workOrder.ticket_info.plan_speed && 
                        ` • ${workOrder.ticket_info.plan_speed}M`
                      }
                    </p>
                  </div>
                )}

                {workOrder.ticket_info.node_name && (
                  <div className="p-2 rounded bg-zinc-800/50 col-span-2">
                    <p className="text-zinc-500 mb-1">Nodo</p>
                    <p className="text-zinc-200">
                      {workOrder.ticket_info.node_name}
                      {workOrder.ticket_info.node_ip &&
                        ` • ${workOrder.ticket_info.node_ip}`
                      }
                    </p>
                    {workOrder.ticket_info.vlans && (
                      <p className="text-zinc-400 mt-1">VLAN: {workOrder.ticket_info.vlans}</p>
                    )}
                  </div>
                )}

                {workOrder.ticket_info.tv_account_username && (
                  <div className="p-2 rounded bg-zinc-800/50 col-span-2">
                    <p className="text-zinc-500 mb-1">Cuenta de TV</p>
                    <p className="font-mono text-zinc-200">
                      {workOrder.ticket_info.tv_account_username}
                    </p>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Columna Derecha: Operatividad */}
        <div className="space-y-4">
          {/* Beholder Widget (solo si NO es instalación) */}
          {workOrder?.ot_type !== 'install' && workOrder?.ticket_info?.pppoe_username && (
            <div className="p-4 rounded-lg border border-zinc-800 bg-zinc-900/50">
              <h2 className="text-sm font-semibold text-white mb-3 flex items-center gap-2">
                <Activity size={16} className="text-amber-400" />
                Diagnóstico Remoto (Beholder)
              </h2>

              <p className="text-xs text-zinc-500 mb-3">
                PPPoE: <span className="text-zinc-300 font-mono">{workOrder.ticket_info.pppoe_username}</span>
              </p>

              {/* Resultados del diagnóstico */}
              {beholderData && (
                <div className="mb-3 p-3 rounded-lg bg-zinc-800/50 border border-zinc-700 space-y-2">
                  {/* Estado PPPoE */}
                  <div className="flex items-center justify-between">
                    <span className="text-xs text-zinc-400">Estado PPPoE</span>
                    <Badge 
                      variant="outline" 
                      className={
                        beholderData.mikrotik?.active 
                          ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300 text-xs'
                          : 'bg-rose-500/10 border-rose-500/30 text-rose-300 text-xs'
                      }
                    >
                      {beholderData.mikrotik?.active ? '🟢 Activo' : '🔴 Inactivo'}
                    </Badge>
                  </div>

                  {/* Cliente */}
                  {beholderData.cliente_nombre && beholderData.cliente_nombre !== 'No Vinculado' && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Cliente</span>
                      <span className="text-xs text-zinc-200">{beholderData.cliente_nombre}</span>
                    </div>
                  )}

                  {/* Plan */}
                  {beholderData.plan && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Plan</span>
                      <span className="text-xs text-zinc-200">{beholderData.plan}</span>
                    </div>
                  )}

                  {/* Nodo */}
                  {beholderData.nodo_nombre && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Nodo</span>
                      <span className="text-xs text-zinc-200">{beholderData.nodo_nombre}</span>
                    </div>
                  )}

                  {/* ONU Status */}
                  {beholderData.onu_status_smrt && !beholderData.onu_status_smrt.error && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">ONU</span>
                      <span className="text-xs text-zinc-200">{beholderData.onu_status_smrt.onu_status || 'N/A'}</span>
                    </div>
                  )}

                  {/* Señal óptica */}
                  {beholderData.onu_signal_smrt && !beholderData.onu_signal_smrt.error && beholderData.onu_signal_smrt.onu_signal_value && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Señal RX</span>
                      <span className="text-xs text-zinc-200">{beholderData.onu_signal_smrt.onu_signal_value} dBm</span>
                    </div>
                  )}

                  {/* ONU SN — identifica marca/modelo de la ONT */}
                  {beholderData.onu_sn && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">ONU SN</span>
                      <span className="text-xs text-zinc-200 font-mono">{beholderData.onu_sn}</span>
                    </div>
                  )}

                  {beholderData.OLT && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">OLT</span>
                      <span className="text-xs text-zinc-200">{beholderData.OLT}</span>
                    </div>
                  )}

                  {beholderData.Modo && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Modo</span>
                      <span className="text-xs text-zinc-200">{beholderData.Modo}</span>
                    </div>
                  )}

                  {beholderData.puerto && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Puerto</span>
                      <span className="text-xs text-zinc-200">{beholderData.puerto}</span>
                    </div>
                  )}

                  {beholderData.mac && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">MAC</span>
                      <span className="text-xs text-zinc-200 font-mono">{beholderData.mac}</span>
                    </div>
                  )}

                  {Array.isArray(beholderData.onu_vlan) && beholderData.onu_vlan.length > 0 && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">VLAN</span>
                      <span className="text-xs text-zinc-200">{beholderData.onu_vlan.join(', ')}</span>
                    </div>
                  )}

                  {(beholderData.mikrotik?.secret?.['last-logged-out'] || beholderData.last_logged_out) && (
                    <div className="flex items-center justify-between">
                      <span className="text-xs text-zinc-400">Último logout</span>
                      <span className="text-xs text-zinc-200">
                        {beholderData.mikrotik?.secret?.['last-logged-out'] || beholderData.last_logged_out}
                      </span>
                    </div>
                  )}
                </div>
              )}

              {/* Error */}
              {beholderError && (
                <div className="mb-3 p-2 rounded bg-rose-950/30 border border-rose-800/50">
                  <p className="text-xs text-rose-300">{beholderError}</p>
                </div>
              )}

              <Button
                size="sm"
                variant="outline"
                onClick={handleCheckBeholder}
                disabled={isCompleted || isCancelled || beholderLoading}
                className="w-full border-zinc-700 text-zinc-300 hover:bg-zinc-800 h-9"
              >
                {beholderLoading ? (
                  <>
                    <Loader size={14} className="mr-2 animate-spin" />
                    Consultando...
                  </>
                ) : (
                  <>
                    <Activity size={14} className="mr-2" />
                    {beholderData ? 'Actualizar Estado' : 'Verificar Estado'}
                  </>
                )}
              </Button>
            </div>
          )}

          {/* Materiales */}
          <div className="p-4 rounded-lg border border-zinc-800 bg-zinc-900/50">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                <Package size={16} className="text-purple-400" />
                Materiales
              </h2>
              <span className="text-xs text-zinc-500">
                {workOrder?.items?.length || 0} items
              </span>
            </div>

            {workOrder?.items && workOrder.items.length > 0 ? (
              <div className="space-y-2 mb-3 max-h-[200px] overflow-y-auto">
                {workOrder.items.map((item) => (
                  <MaterialItem
                    key={item.id}
                    item={item}
                    onRemove={handleRemoveMaterial}
                    disabled={workOrder?.status === 'completed' || workOrder?.status === 'failed' || workOrder?.status === 'cancelled'}
                  />
                ))}
              </div>
            ) : (
              <p className="text-xs text-zinc-500 text-center py-3 mb-3">
                Sin materiales agregados
              </p>
            )}

            <Button
              size="sm"
              variant="outline"
              onClick={() => setShowMaterialDialog(true)}
              disabled={isCompleted || isCancelled}
              className="w-full border-zinc-700 text-zinc-300 hover:bg-zinc-800 h-9"
            >
              <Plus size={14} className="mr-1" />
              Agregar Material
            </Button>
          </div>

          {/* Bitácora post-cierre (P2) */}
          <WorkOrderUpdatesPanel workOrderId={workOrder?.id} workOrderStatus={workOrder?.status} />

          {/* Resumen de OT Completada */}
          {isCompleted && workOrder && (
            <div className="p-4 rounded-lg border border-emerald-700/30 bg-emerald-900/20">
              <h3 className="text-sm font-semibold text-white mb-4">Trabajo Completado</h3>
              <WorkOrderCompletedSummary workOrder={workOrder} />
            </div>
          )}
        </div>
      </div>

      {/* Material Dialog (compartido) */}
      <Dialog open={showMaterialDialog} onOpenChange={setShowMaterialDialog}>
        <DialogContent
          className="bg-zinc-900 border-zinc-800 max-w-md"
          onInteractOutside={(e) => e.preventDefault()}
          onEscapeKeyDown={(e) => e.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle className="text-white">Agregar Material</DialogTitle>
          </DialogHeader>

          <div className="space-y-3 py-4">
            <MaterialSelectorForm
              materialState={materialState}
              onAdd={handleAddMaterialFromDialog}
            />
          </div>

          <DialogFooter className="flex-col-reverse sm:flex-row gap-2">
            <Button
              variant="outline"
              onClick={() => {
                setShowMaterialDialog(false);
                materialState.resetForm();
              }}
              disabled={materialState.isSubmitting || materialState.isLoading}
              className="w-full sm:w-auto"
            >
              Cancelar
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Location Update Modal */}
      <UpdateLocationModal
        workOrderId={workOrder?.id}
        isOpen={showLocationModal}
        onClose={() => setShowLocationModal(false)}
        onSaved={handleLocationSaved}
      />

      {/* Cancel Start Dialog */}
      <Dialog open={showCancelDialog} onOpenChange={setShowCancelDialog}>
        <DialogContent
          className="bg-zinc-900 border-zinc-800 max-w-md"
          onInteractOutside={(e) => e.preventDefault()}
          onEscapeKeyDown={(e) => e.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle className="text-white flex items-center gap-2">
              <AlertCircle size={18} className="text-rose-400" />
              Cancelar inicio de OT
            </DialogTitle>
          </DialogHeader>

          <div className="py-4 text-sm text-zinc-300 space-y-3">
            <p>
              ¿Seguro que querés cancelar el inicio de la OT{' '}
              <span className="font-semibold text-white">#{workOrder?.id}</span>?
            </p>
            <div className="p-3 rounded-lg border border-rose-700/40 bg-rose-950/30 text-rose-200 text-xs">
              ⚠️ Se perderá el tiempo registrado en esta OT. Volverá a su estado
              anterior y podrás iniciarla de nuevo más tarde.
            </div>
          </div>

          <DialogFooter className="flex-col-reverse sm:flex-row gap-2">
            <Button
              variant="outline"
              onClick={() => setShowCancelDialog(false)}
              disabled={isSubmitting}
              className="w-full sm:w-auto"
            >
              Volver
            </Button>
            <Button
              onClick={handleCancelStart}
              disabled={isSubmitting}
              className="bg-rose-600 hover:bg-rose-700 w-full sm:w-auto"
            >
              {isSubmitting ? 'Cancelando...' : 'Sí, cancelar inicio'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Completion Dialog */}
      {/* Close Work Order Dialog (Wizard de 3 pasos) */}
      <CloseWorkOrderDialog
        workOrder={workOrder}
        isOpen={showCloseDialog}
        onClose={() => setShowCloseDialog(false)}
        onComplete={handleCloseWorkOrder}
        onMaterialsUpdated={loadWorkOrder}
      />
    </div>
  );
}
