"""Router para Tickets v2.0"""
from __future__ import annotations

from typing import List, Optional
from datetime import datetime, timedelta
from pathlib import Path
import uuid
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status, UploadFile, File, Form
from sqlalchemy import select, text, func, or_, exists
from sqlalchemy.orm import Session, joinedload, selectinload

from src.database import get_db
from src.core.security import get_current_user
from src.models import (
    Ticket,
    TicketTimeline,
    TicketTimelineEventType,
    WorkOrder,
    WorkOrderStatus,
    WorkOrderType,
    TicketPriority,
    TicketStatus,
    TicketType,
    AdministrativeSubtype,
    InternalSubtype,
    TicketAttachment,
    Tag,
    TicketCategory,
    TicketReason,
    User,
    # Infraestructura / CRM (tablas 'connections' y 'clientes' de la DB principal Emerald)
    Connection,
    Cliente,
)
from src.schemas.tickets import (
    TicketCreate,
    TicketUpdate,
    TimelineEventCreate,
    TicketDetailResponse,
    TicketResponse,
    TimelineEventResponse,
    WorkOrderCreate,
    WorkOrderResponse,
    ConnectionDetailsResponse,
    TagResponse,
    TicketCategoryResponse,
    TicketReasonResponse,
    ConnectionAssetResponse,
    ConnectionNoteResponse,
    ConnectionAssetsListResponse,
    ConnectionNotesListResponse,
)
from src.models.inventory import ConnectionAsset, ConnectionNote
from src.models.installation import TvAccount
from src.services.installation_onboarding import (
    InstallationSyncError,
    InstallationValidationError,
    sync_installation_context,
)
from src.services.settings_service import get_company_name
from src.services.work_order_service import create_work_order_for_ticket
from src.utils.audit import log_create, log_update
from .work_orders_guards import validate_ticket_for_work_order

router = APIRouter()
logger = logging.getLogger("uvicorn.error")

# ============================
# Helpers: vendor de ONT (para instalaciones mesh)
# ============================

# Los primeros 4 caracteres del SN de ONT (ITU-T G.984.4) identifican al vendor.
_ONT_VENDOR_PREFIXES = {
    "HWTC": "Huawei",
    "ZTEG": "ZTE",
    "TP01": "TP-Link",
    "TPLC": "TP-Link",
    "FHTT": "FiberHome",
    "ALCL": "Nokia (Alcatel-Lucent)",
    "NOKI": "Nokia",
    "SCOM": "Sercomm",
    "VSOL": "VSOL",
}


def _vendor_from_ont_sn(sn: Optional[str]) -> Optional[str]:
    """Deriva la marca del vendor desde el prefijo del SN de ONT."""
    if not sn:
        return None
    prefix = str(sn).strip().upper()[:4]
    return _ONT_VENDOR_PREFIXES.get(prefix)


# Consigna operativa por subtipo de ticket interno (OT de infraestructura).
_INTERNAL_SUBTYPE_INSTRUCTIONS = {
    "poles": "Trabajo sobre postes: verificar estado, herrajes y tendido; reemplazar o asegurar según corresponda.",
    "fiber_street": "Trabajo de fibra en calle: tendido, empalmes o reparación de roturas.",
    "nap": "Trabajo sobre NAP / caja de distribución óptica: limpieza, reacomodamiento y verificación de puertos.",
    "node_maintenance": "Mantenimiento de nodo: energía, gabinete, ventilación y conectividad.",
    "tower": "Mantenimiento de torre: estructura, anclajes, cables y equipos.",
    "power": "Mantenimiento de grupo electrógeno: combustible, baterías, arranque y prueba de carga.",
    "office": "Tarea en oficina local: instalación o mantenimiento de equipos, cableado o instalación eléctrica.",
    "other": "Tarea interna operativa.",
}


# Subtipos internos de CAMPO que generan OT de infraestructura automáticamente.
# office/other son tareas livianas que quedan como ticket simple (sin OT), salvo
# que el operador cree la OT manualmente desde el detalle del ticket.
_INTERNAL_FIELD_SUBTYPES = {
    InternalSubtype.poles,
    InternalSubtype.fiber_street,
    InternalSubtype.nap,
    InternalSubtype.node_maintenance,
    InternalSubtype.tower,
    InternalSubtype.power,
}


def _internal_operational_instruction(
    subtype: Optional[str],
    location: Optional[str],
    node_id: Optional[int],
) -> str:
    """Arma la consigna de una OT de infraestructura según el subtipo interno."""
    parts = [_INTERNAL_SUBTYPE_INSTRUCTIONS.get(subtype, "Tarea interna.")]
    if node_id:
        parts.append(f"Nodo #{node_id}.")
    if location and location.strip():
        parts.append(f"Ubicación: {location.strip()}.")
    return " ".join(parts)


def _lookup_ont_for_connection(db: Session, connection_id: Optional[int]):
    """Devuelve (sn, vendor) de la ONT asociada a una conexión, si existe.

    Best-effort: si no hay dato sincronizado de SmartOLT, devuelve (None, None)
    y no agrega nada al texto de la OT (opcional, nunca falla).
    """
    from src.models.beholder import Subscriber

    if not connection_id:
        return None, None

    sub = (
        db.query(Subscriber)
        .filter(Subscriber.connection_id == connection_id)
        .filter(Subscriber.sn.isnot(None))
        .first()
    )
    if not sub:
        conn = db.query(Connection).filter(Connection.connection_id == connection_id).first()
        pppoe = conn.pppoe_username if conn else None
        if pppoe:
            sub = (
                db.query(Subscriber)
                .filter(Subscriber.pppoe_username == pppoe)
                .filter(Subscriber.sn.isnot(None))
                .first()
            )
    sn = sub.sn if sub else None
    return sn, _vendor_from_ont_sn(sn)


# ============================
# Categorías de Ticket
# ============================


@router.get("/categories", response_model=List[TicketCategoryResponse])
def list_ticket_categories(db: Session = Depends(get_db)):
    """Devuelve todas las categorías de tickets con prioridad por defecto."""
    stmt = select(TicketCategory).order_by(TicketCategory.name)
    result = db.execute(stmt).scalars().all()
    return result


@router.get("/reasons", response_model=List[TicketReasonResponse])
def list_ticket_reasons(
    category_id: Optional[int] = Query(None, description="Filtrar motivos por categoría"),
    db: Session = Depends(get_db)
):
    """
    Devuelve los motivos de ticket, opcionalmente filtrados por categoría.
    
    Si no se proporciona category_id, retorna todos los motivos.
    Si se proporciona, retorna solo los motivos de esa categoría específica.
    """
    stmt = select(TicketReason).order_by(TicketReason.name)
    
    if category_id is not None:
        stmt = stmt.where(TicketReason.category_id == category_id)
    
    result = db.execute(stmt).scalars().all()
    return result


# Traducciones para mensajes en español
STATUS_LABELS = {
    "open": "Abierto",
    "in_progress": "En progreso",
    "pending": "Pendiente",
    "pending_infra": "Pendiente Infra",
    "resolved": "Resuelto",
    "closed": "Cerrado",
    "cancelled": "Cancelado",
}

PRIORITY_LABELS = {
    "low": "Baja",
    "medium": "Media",
    "high": "Alta",
    "critical": "Crítica",
}

# ============================================
# FILE & ATTACHMENT CONSTANTS & HELPERS
# ============================================

ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.pdf', '.txt', '.doc', '.docx', '.xlsx'}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB
MEDIA_DIR = Path(__file__).parent.parent.parent / "media"


def _get_file_extension(filename: str) -> str:
    """Extrae extensión del archivo."""
    return Path(filename).suffix.lower()


def _validate_file(file: UploadFile) -> tuple[bool, str]:
    """Valida extensión del archivo."""
    ext = _get_file_extension(file.filename)
    
    if ext not in ALLOWED_EXTENSIONS:
        return False, f"Tipo de archivo no permitido. Extensiones válidas: {', '.join(ALLOWED_EXTENSIONS)}"
    
    return True, ""


def get_user_id(request: Request) -> int:
    actual_user_id = getattr(request.state, "user_id", None)
    auth_type = getattr(request.state, "auth_type", "NONE")
    
    # Log cuando se usa el fallback
    import logging
    logger = logging.getLogger("uvicorn.error")
    
    if not actual_user_id:
        logger.info(f"🔴 [TICKET AUTH] ❌ No se encontró user_id en request.state")
        logger.info(f"🔴 [TICKET AUTH] auth_type={auth_type}")
        logger.info(f"🔴 [TICKET AUTH] Usando fallback admin (ID=2)")
    else:
        logger.info(f"✅ [TICKET AUTH] user_id encontrado: {actual_user_id} (tipo={type(actual_user_id)}, auth={auth_type})")
    
    return actual_user_id if actual_user_id else 2  # Fallback a admin@emerald.com


def _safe_name(user) -> Optional[str]:
    if user is None:
        return None
    return user.full_name or user.username


def _ticket_to_response(
    ticket: Ticket,
    client_name: Optional[str] = None,
    client_dni: Optional[str] = None,
    connection_id_override: Optional[int] = None,
) -> TicketResponse:
    """Convierte Ticket ORM a respuesta enriquecida.

    connection_id_override permite mantener visibles los paneles de conexión
    en la UI incluso si el ticket usa destination_connection_id (instalación)
    o origin_connection_id (traslado) como única referencia.
    """
    return TicketResponse(
        id=ticket.id,
        subject=ticket.subject,
        description=ticket.description,
        status=ticket.status,
        priority=ticket.priority,
        ticket_type=ticket.ticket_type,
        administrative_subtype=ticket.administrative_subtype,
        internal_subtype=ticket.internal_subtype,
        internal_node_id=ticket.internal_node_id,
        internal_location=ticket.internal_location,
        connection_id=connection_id_override if connection_id_override is not None else ticket.connection_id,
        origin_connection_id=ticket.origin_connection_id,
        destination_connection_id=ticket.destination_connection_id,
        tv_account_id=ticket.tv_account_id,
        tv_account_username=ticket.tv_account.username if ticket.tv_account else None,
        installation_tech=ticket.installation_tech,
        availability_note=ticket.availability_note,
        contact_info=ticket.connection_details,  # JSONB del modelo → schema contact_info
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        creator_name=_safe_name(ticket.creator),
        assigned_to_name=_safe_name(ticket.assigned_to),
        client_name=client_name,
        client_dni=client_dni,
        category_name=ticket.category.name if ticket.category else None,
        reason_name=ticket.reason.name if ticket.reason else None,
        tags=[TagResponse.model_validate(tag) for tag in ticket.tags] if ticket.tags else [],
    )


def _timeline_to_response(event: TicketTimeline, db: Optional[Session] = None) -> TimelineEventResponse:
    """Convierte TicketTimeline a response, enriqueciendo con datos dinámicos si es necesario.
    
    Para eventos de OT, trae el status ACTUAL de la orden, no el guardado históricamente.
    """
    meta = dict(event.meta_data) if event.meta_data else {}
    
    # Si es un evento de OT, traer el status actual de la orden
    if event.event_type == TicketTimelineEventType.ot_event and meta.get('work_order_id') and db:
        try:
            from sqlalchemy import select
            # Usar consulta FRESCA a la BD para evitar SQLAlchemy identity map
            # que retorna datos cacheados del inicio del request
            wo = db.execute(
                select(WorkOrder).where(WorkOrder.id == meta['work_order_id'])
            ).scalar_one_or_none()
            if wo:
                # Incluir status ACTUAL de la OT, no el que estaba cuando se creó
                meta['current_status'] = wo.status.value if hasattr(wo.status, 'value') else str(wo.status)
                meta['current_ot_type'] = wo.ot_type.value if hasattr(wo.ot_type, 'value') else str(wo.ot_type)
                # Incluir datos de asignación actual si está asignado a un equipo
                if wo.team_id and wo.team:
                    meta['team_name'] = wo.team.name
                    meta['team_id'] = wo.team_id
                if wo.scheduled_start:
                    meta['scheduled_start'] = wo.scheduled_start.isoformat()
        except Exception:
            pass  # Silenciar errores para no romper el flujo
    
    return TimelineEventResponse(
        id=event.id,
        event_type=event.event_type,
        content=event.content,
        created_at=event.created_at,
        author_name=_safe_name(event.author),
        meta_data=meta,
    )


def _workorder_to_response(wo: WorkOrder) -> WorkOrderResponse:
    return WorkOrderResponse(
        id=wo.id,
        status=wo.status,
        ot_type=wo.ot_type,
        technician_name=_safe_name(wo.technician),
        scheduled_at=wo.scheduled_at,
    )


# ============== ENDPOINTS PARA WIZARDS ==============

@router.get("/search-connections", response_model=List[dict])
def search_connections(
    query: str = Query(..., description="Texto a buscar (nombre, dirección, username, DNI)"),
    limit: int = Query(20, ge=1, le=100),
    source: str = Query("mixed", pattern="^(local|mixed)$", description="local: solo DB Emerald; mixed: DB y fallback ISPCube"),
    db: Session = Depends(get_db),
):
    """
    Busca conexiones priorizando la DB local de Emerald.
    Si `source` es mixed y la DB no devuelve resultados, usa ISPCube como fallback.
    """
    from sqlalchemy import text

    try:
        # Normalizar la búsqueda: recortar espacios delante/detrás. Al copiar y
        # pegar el nombre suele quedar un espacio inicial que rompe el ILIKE y
        # hace que no encuentre nada. Un query vacío no debe pegarle a la DB ni
        # al fallback de ISPCube.
        query = (query or "").strip()
        if not query:
            return []
        search_term = f"%{query}%"
        db_results = db.execute(
            text(
                """
                SELECT 
                    c.connection_id,
                    c.pppoe_username,
                    COALESCE(c.direccion, cl.address, 'Sin dirección') as installation_address,
                    cl.name as client_name,
                    cl.id as client_id,
                    cl.doc_number as client_dni
                FROM connections c
                LEFT JOIN clientes cl ON c.customer_id = cl.id
                WHERE 
                    cl.name ILIKE :search
                    OR cl.doc_number ILIKE :search
                    OR c.pppoe_username ILIKE :search
                    OR c.direccion ILIKE :search
                LIMIT :limit
                """
            ),
            {"search": search_term, "limit": limit},
        ).fetchall()

        results = [
            {
                "connection_id": row[0],
                "pppoe_username": row[1],
                "installation_address": row[2],
                "client_name": row[3] or "Cliente sin nombre",
                "client_id": row[4],
                "client_dni": row[5],
                "plan_name": "N/A",
                "node_name": "N/A",
                "status": "active",
                "source": "ispcube",
            }
            for row in db_results
        ]

        # PPPoE sin ISPCube: prioriza `ppp_secrets` (Mikrotik), porque trae router + nodo
        # (un resultado por PPPoE+router, para que el operador elija el correcto). Luego
        # `subscribers` (SmartOLT) como fallback. Ambos marcados source="pppoe".
        pppoe_rows = db.execute(
            text(
                """
                SELECT ps.name AS pppoe, ps.router_ip AS router_ip, n.name AS node_name, ps.last_caller_id AS mac
                FROM ppp_secrets ps
                LEFT JOIN nodes n ON n.ip_address = ps.router_ip
                WHERE ps.name ILIKE :search
                  AND NOT EXISTS (SELECT 1 FROM connections c WHERE c.pppoe_username = ps.name)
                ORDER BY ps.name, ps.router_ip
                LIMIT :limit
                """
            ),
            {"search": search_term, "limit": limit},
        ).fetchall()
        for r in pppoe_rows:
            results.append(
                {
                    "connection_id": None,
                    "pppoe_username": r[0],
                    "router_ip": r[1],
                    "node_name": r[2],
                    "mac_address": r[3],
                    "installation_address": "Sin dirección",
                    "client_name": f"PPPoE {r[0]} (sin ISPCube)",
                    "client_id": None,
                    "client_dni": None,
                    "plan_name": "N/A",
                    "status": "active",
                    "source": "pppoe",
                }
            )
            if len(results) >= limit:
                break

        if len(results) < limit:
            sub_rows = db.execute(
                text(
                    """
                    SELECT s.pppoe_username AS pppoe
                    FROM subscribers s
                    WHERE s.pppoe_username ILIKE :search
                      AND NOT EXISTS (SELECT 1 FROM connections c WHERE c.pppoe_username = s.pppoe_username)
                      AND NOT EXISTS (SELECT 1 FROM ppp_secrets ps WHERE ps.name = s.pppoe_username)
                    LIMIT :limit
                    """
                ),
                {"search": search_term, "limit": limit},
            ).fetchall()
            for r in sub_rows:
                results.append(
                    {
                        "connection_id": None,
                        "pppoe_username": r[0],
                        "router_ip": None,
                        "node_name": None,
                        "mac_address": None,
                        "installation_address": "Sin dirección",
                        "client_name": f"PPPoE {r[0]} (sin ISPCube)",
                        "client_id": None,
                        "client_dni": None,
                        "plan_name": "N/A",
                        "status": "active",
                        "source": "pppoe",
                    }
                )
                if len(results) >= limit:
                    break

        if results:
            return results[:limit]

        # Si se pidió solo DB, devolver vacío
        if source == "local":
            return []

        # Fallback a ISPCube solo si se solicita mixed
        try:
            from src.clients.ispcube import buscar_conexiones

            external_results = buscar_conexiones(query, limit)
        except Exception:
            external_results = []

        if not external_results:
            return []

        enriched_results = []
        for result in external_results:
            try:
                db_result = db.execute(
                    text(
                        """
                        SELECT 
                            cl.name,
                            cl.doc_number
                        FROM connections c
                        LEFT JOIN clientes cl ON c.customer_id = cl.id
                        WHERE c.connection_id = :conn_id
                        LIMIT 1
                        """
                    ),
                    {"conn_id": result.get("connection_id")},
                ).first()

                if db_result and db_result[1]:
                    result["client_dni"] = db_result[1]
                    result["client_name"] = db_result[0] or result.get("client_name", "Cliente sin nombre")
            except Exception:
                pass

            enriched_results.append(result)

        return enriched_results
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error buscando conexiones: {str(e)}",
        )


@router.get("/", response_model=dict)
@router.get("", response_model=dict)
def list_tickets(
    status: Optional[TicketStatus] = Query(None),
    priority: Optional[TicketPriority] = Query(None),
    search: Optional[str] = Query(None, description="Buscar por nombre de cliente, DNI o asunto"),
    order_by: str = Query("created_at", description="Campo para ordenar: id, status, priority, created_at, updated_at, subject, ticket_type, assigned_to_name, client_name"),
    order_dir: str = Query("desc", description="Dirección de ordenamiento: asc o desc"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    tags: Optional[List[int]] = Query(None, description="IDs de etiquetas (OR)"),
    db: Session = Depends(get_db),
):
    """Lista tickets con filtros optimizados."""
    
    # Construir query principal con ORM
    query = db.query(Ticket).options(
        selectinload(Ticket.tags),
        selectinload(Ticket.creator),
        selectinload(Ticket.assigned_to),
    )
    
    # Aplicar filtros
    if status:
        query = query.filter(Ticket.status == status)
    
    if priority:
        query = query.filter(Ticket.priority == priority)
    
    if search:
        search_pattern = f"%{search.lower()}%"

        # La búsqueda cubre asunto, descripción y los datos del cliente/conexión
        # referenciados por cualquiera de los tres campos de conexión del ticket
        # (principal, origen o destino).
        def _conn_client_exists(fk_column):
            return exists().where(
                Connection.connection_id == fk_column,
                Connection.customer_id == Cliente.id,
                or_(
                    Cliente.name.ilike(search_pattern),
                    Cliente.doc_number.ilike(search_pattern),
                    Connection.pppoe_username.ilike(search_pattern),
                    Connection.direccion.ilike(search_pattern),
                ),
            )

        client_match = or_(
            _conn_client_exists(Ticket.connection_id),
            _conn_client_exists(Ticket.origin_connection_id),
            _conn_client_exists(Ticket.destination_connection_id),
        )

        search_conditions = [
            Ticket.subject.ilike(search_pattern),
            Ticket.description.ilike(search_pattern),
            client_match,
        ]

        # Si el término es numérico, también permite buscar por ID de ticket
        if search.strip().isdigit():
            search_conditions.append(Ticket.id == int(search.strip()))

        query = query.filter(or_(*search_conditions))
    
    # Filtro de tags (OR logic)
    if tags:
        query = query.filter(Ticket.tags.any(Tag.id.in_(tags)))
    
    # Ordenamiento seguro
    allowed_order_fields = {
        "id": Ticket.id,
        "status": Ticket.status,
        "priority": Ticket.priority,
        "created_at": Ticket.created_at,
        "updated_at": Ticket.updated_at,
        "subject": Ticket.subject,
        "ticket_type": Ticket.ticket_type,
    }
    
    # Ordenamiento especial para campos con joins o nulls
    if order_by == "assigned_to_name":
        # Join con User para ordenar por nombre completo del asignado
        query = query.outerjoin(User, Ticket.assigned_to_id == User.id)
        if order_dir.lower() == "asc":
            query = query.order_by(User.full_name.asc().nulls_last())
        else:
            query = query.order_by(User.full_name.desc().nulls_last())
    elif order_by == "client_name":
        # Ordenar por nombre de cliente: join a connections/clientes vía
        # connection_id (misma fuente que la respuesta). `Ticket.client_name`
        # NO es una columna real del modelo → antes rompía con AttributeError/500.
        query = (
            query.outerjoin(Connection, Ticket.connection_id == Connection.connection_id)
            .outerjoin(Cliente, Connection.customer_id == Cliente.id)
        )
        if order_dir.lower() == "asc":
            query = query.order_by(Cliente.name.asc().nulls_last())
        else:
            query = query.order_by(Cliente.name.desc().nulls_last())
    elif order_by in allowed_order_fields:
        # Ordenamiento estándar para campos simples
        order_column = allowed_order_fields[order_by]
        if order_dir.lower() == "asc":
            query = query.order_by(order_column.asc())
        else:
            query = query.order_by(order_column.desc())
    else:
        # Default: ordenar por created_at
        if order_dir.lower() == "asc":
            query = query.order_by(Ticket.created_at.asc())
        else:
            query = query.order_by(Ticket.created_at.desc())
    
    # Obtener total REAL antes de paginar (sin los selectinload que afectan count)
    total_count = query.with_entities(Ticket.id).count()
    
    # Paginar - obtener limit+1 para saber si hay más
    tickets = query.offset(offset).limit(limit + 1).all()
    
    # Determinar si hay más resultados
    has_more = len(tickets) > limit
    if has_more:
        tickets = tickets[:limit]
    
    # Convertir a response, enriqueciendo con datos de conexión
    response_list = []
    for t in tickets:
        client_name = None
        client_dni = None
        
        # Enriquecer con datos de conexión si existe
        if t.connection_id:
            try:
                conn_row = db.execute(
                    text(
                        """
                        SELECT 
                            cl.name as client_name,
                            cl.doc_number as client_dni
                        FROM connections c
                        LEFT JOIN clientes cl ON c.customer_id = cl.id
                        WHERE c.connection_id = :conn_id
                        LIMIT 1
                        """
                    ),
                    {"conn_id": t.connection_id},
                ).first()
                
                if conn_row:
                    client_name = conn_row[0]
                    client_dni = conn_row[1]
            except Exception:
                # Si falla la consulta, usar None
                pass

        # Ticket interno: el "cliente" es la propia empresa.
        if t.ticket_type.value == "internal":
            client_name = get_company_name(db)
        
        response_list.append(
            TicketResponse(
                id=t.id,
                subject=t.subject,
                status=t.status,
                priority=t.priority,
                ticket_type=t.ticket_type,
                administrative_subtype=t.administrative_subtype,
                internal_subtype=t.internal_subtype,
                internal_node_id=t.internal_node_id,
                internal_location=t.internal_location,
                connection_id=t.connection_id,
                origin_connection_id=t.origin_connection_id,
                destination_connection_id=t.destination_connection_id,
                tv_account_id=t.tv_account_id,
                installation_tech=t.installation_tech,
                availability_note=t.availability_note,
                created_at=t.created_at,
                updated_at=t.updated_at,
                creator_name=_safe_name(t.creator),
                assigned_to_name=_safe_name(t.assigned_to),
                client_name=client_name,
                client_dni=client_dni,
                tags=[TagResponse.model_validate(tag) for tag in t.tags] if t.tags else [],
            )
        )
    
    return {
        "items": response_list,
        "total": total_count,
        "limit": limit,
        "offset": offset,
    }


@router.post("/", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
@router.post("", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
def create_ticket(
    payload: TicketCreate,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_user_id),
):
    """
    Crear nuevo ticket con soporte para 5 flujos de negocio.
    
    Validaciones según tipo:
    - TECHNICAL: requiere connection_id
    - INSTALLATION: requiere destination_connection_id e installation_tech
    - WITHDRAWAL: requiere connection_id
    - RELOCATION: requiere origin_connection_id y destination_connection_id
    - ADMINISTRATIVE: requiere administrative_subtype
    """
    
    # Validaciones por tipo
    if payload.ticket_type == TicketType.technical:
        if not payload.connection_id:
            raise HTTPException(
                status_code=400,
                detail="Tickets técnicos requieren connection_id"
            )
    
    elif payload.ticket_type == TicketType.installation:
        if not payload.destination_connection_id:
            raise HTTPException(
                status_code=400,
                detail="Instalaciones requieren destination_connection_id"
            )
        if not payload.installation_tech:
            raise HTTPException(
                status_code=400,
                detail="Instalaciones requieren especificar tecnología (fiber/wireless/hybrid)"
            )
        if not payload.customer_dni and not payload.ispcube_customer:
            raise HTTPException(
                status_code=400,
                detail="Instalaciones requieren customer_dni o payload ISPCube confirmado"
            )
    
    elif payload.ticket_type == TicketType.withdrawal:
        if not payload.connection_id:
            raise HTTPException(
                status_code=400,
                detail="Retiros requieren connection_id de la conexión a dar de baja"
            )
    
    elif payload.ticket_type == TicketType.relocation:
        if not payload.origin_connection_id:
            raise HTTPException(
                status_code=400,
                detail="Traslados requieren origin_connection_id"
            )
        if not payload.destination_connection_id and not payload.availability_note:
            raise HTTPException(
                status_code=400,
                detail="Traslados requieren destination_connection_id o dirección de destino en availability_note"
            )
    
    elif payload.ticket_type == TicketType.fiber_migration:
        if not payload.connection_id:
            raise HTTPException(
                status_code=400,
                detail="Pase a fibra requiere connection_id de la conexión existente a migrar"
            )
    
    elif payload.ticket_type == TicketType.mesh:
        if not payload.connection_id:
            raise HTTPException(
                status_code=400,
                detail="Instalación Mesh requiere connection_id de la conexión existente"
            )
    
    elif payload.ticket_type == TicketType.tv:
        if not payload.connection_id:
            raise HTTPException(
                status_code=400,
                detail="Instalación TV requiere connection_id de la conexión existente"
            )
    
    elif payload.ticket_type == TicketType.administrative:
        # Para tickets administrativos, aceptar tanto administrative_subtype (legacy) como ticket_reason_id (nuevo sistema)
        if not payload.administrative_subtype and not payload.ticket_reason_id:
            raise HTTPException(
                status_code=400,
                detail="Tickets administrativos requieren administrative_subtype o ticket_reason_id"
            )

    elif payload.ticket_type == TicketType.internal:
        if not payload.internal_subtype:
            raise HTTPException(
                status_code=400,
                detail="Tickets internos requieren internal_subtype"
            )
        # Integridad con conexiones: un ticket interno NO referencia cliente ni conexión.
        if (
            payload.connection_id
            or payload.origin_connection_id
            or payload.destination_connection_id
            or payload.customer_dni
        ):
            raise HTTPException(
                status_code=400,
                detail="Tickets internos no pueden referenciar conexiones ni DNI de cliente"
            )
    
    category = None
    if payload.category_id:
        category = db.get(TicketCategory, payload.category_id)
        if not category:
            raise HTTPException(status_code=404, detail="Categoría de ticket no encontrada")
    
    # Validar motivo si se proporciona
    if payload.ticket_reason_id:
        reason = db.get(TicketReason, payload.ticket_reason_id)
        if not reason:
            raise HTTPException(status_code=404, detail="Motivo de ticket no encontrado")
        # Validar que el motivo pertenezca a la categoría seleccionada
        if payload.category_id and reason.category_id != payload.category_id:
            raise HTTPException(
                status_code=400, 
                detail="El motivo seleccionado no pertenece a la categoría del ticket"
            )

    ticket_priority = payload.priority or (category.priority_default if category else TicketPriority.medium)

    # Para instalaciones, sincronizar primero cliente/conexión confirmados desde ISPCube.
    # Si falla, NO crear ticket para evitar inconsistencias con datos inexistentes en Emerald.
    installation_sync_result = None
    if payload.ticket_type == TicketType.installation:
        try:
            installation_sync_result = sync_installation_context(
                db=db,
                destination_connection_id=payload.destination_connection_id,
                customer_dni=payload.customer_dni,
                ispcube_customer=payload.ispcube_customer,
                ispcube_connections=payload.ispcube_connections,
            )
        except InstallationValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except InstallationSyncError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Traslado: el cliente MANTIENE su connection_id (se edita la dirección en
    # ISPCube, NO se crea una conexión nueva). El ticket queda ligado a la
    # conexión de origen como connection_id principal; origin/destination
    # documentan el recorrido. Antes quedaba en NULL y el cierre/trazabilidad
    # dependían del fallback destination→origin.
    effective_connection_id = payload.connection_id
    if payload.ticket_type == TicketType.relocation:
        effective_connection_id = payload.connection_id or payload.origin_connection_id

    # Crear ticket
    ticket = Ticket(
        subject=payload.subject,
        description=payload.description,
        priority=ticket_priority,
        status=TicketStatus.open,
        ticket_type=payload.ticket_type,
        administrative_subtype=payload.administrative_subtype,
        internal_subtype=payload.internal_subtype,
        internal_node_id=payload.internal_node_id,
        internal_location=payload.internal_location,
        connection_id=effective_connection_id,
        origin_connection_id=payload.origin_connection_id,
        destination_connection_id=payload.destination_connection_id,
        tv_account_id=payload.tv_account_id,
        installation_tech=payload.installation_tech,
        availability_note=payload.availability_note,
        category_id=payload.category_id,
        ticket_reason_id=payload.ticket_reason_id,
        creator_id=user_id,
    )
    
    db.add(ticket)
    db.flush()

    # === Cuenta de TV: validación y asignación atómica (misma transacción) ===
    if payload.ticket_type == TicketType.tv and payload.tv_account_id:
        tv_account = db.get(TvAccount, payload.tv_account_id)
        if not tv_account:
            raise HTTPException(status_code=404, detail="Cuenta de TV no encontrada")
        if tv_account.status == "assigned" or tv_account.connection_id is not None:
            raise HTTPException(
                status_code=409,
                detail=f"La cuenta {tv_account.username} ya está asignada",
            )
        if payload.connection_id:
            connection_exists = (
                db.query(Connection)
                .filter(Connection.connection_id == payload.connection_id)
                .first()
            )
            if not connection_exists:
                raise HTTPException(status_code=404, detail="Conexión no encontrada")

        tv_account.connection_id = payload.connection_id
        tv_account.status = "assigned"
        tv_account.assigned_at = datetime.utcnow()
        tv_account.released_at = None
        ticket.tv_account_id = tv_account.id

        tv_timeline = TicketTimeline(
            ticket_id=ticket.id,
            author_id=user_id,
            event_type=TicketTimelineEventType.note,
            content=(
                f"Cuenta de TV {tv_account.username} asignada a la conexión "
                f"#{payload.connection_id}"
            ),
            meta_data={
                "tv_account_id": tv_account.id,
                "tv_account_username": tv_account.username,
                "connection_id": payload.connection_id,
            },
        )
        db.add(tv_timeline)

    # Para instalaciones, propagar datos sincronizados de ISPCube al ticket.
    # Esto asegura que connection_id y connection_details estén disponibles
    # para la resolución del nombre del cliente en _wo_to_list_response()
    # y para el eventual rollback en caso de cancelación.
    if installation_sync_result:
        ticket.connection_id = installation_sync_result.get("connection_id")
        meta = installation_sync_result.get("timeline_event", {}).get("meta_data", {})
        ticket.connection_details = {
            "client_name": meta.get("customer_name"),
            "address": meta.get("connection_direction"),
            "pppoe_username": meta.get("pppoe_username"),
            "customer_dni": meta.get("customer_dni"),
            # Metadata para rollback: IDs de los registros creados en sync
            "_sync_customer_id": installation_sync_result.get("customer_id"),
            "_sync_connection_id": str(installation_sync_result.get("connection_id")),
            "_synced_at": datetime.utcnow().isoformat(),
        }
    
    # Crear evento de timeline para creación del ticket
    ticket_created_event = TicketTimeline(
        ticket_id=ticket.id,
        author_id=user_id,
        event_type=TicketTimelineEventType.status_change,
        content="Ticket creado",
        meta_data={
            "ticket_type": payload.ticket_type.value,
            "administrative_subtype": payload.administrative_subtype.value if payload.administrative_subtype else None,
            "internal_subtype": payload.internal_subtype.value if payload.internal_subtype else None,
        },
    )
    db.add(ticket_created_event)
    
    # Si hay descripción, crear un segundo evento con el motivo como encabezado
    if payload.description and payload.description.strip():
        # Obtener el nombre del motivo si existe
        reason_header = "Descripción"
        if payload.ticket_reason_id:
            reason = db.get(TicketReason, payload.ticket_reason_id)
            if reason:
                reason_header = reason.name
        
        description_event = TicketTimeline(
            ticket_id=ticket.id,
            author_id=user_id,
            event_type=TicketTimelineEventType.note,
            content=f"{reason_header}\n{payload.description}",
            meta_data={
                "reason_id": payload.ticket_reason_id,
                "is_initial_description": True,
            },
        )
        db.add(description_event)
    
    # Si es instalación confirmada desde ISPCube, agregar evento de auditoría (humanizado para UI, técnico en meta_data)
    if payload.ticket_type == TicketType.installation and installation_sync_result:
        timeline_spec = installation_sync_result.get("timeline_event", {})
        audit_event = TicketTimeline(
            ticket_id=ticket.id,
            author_id=user_id,
            event_type=TicketTimelineEventType.note,
            content=timeline_spec.get("content", "Instalación confirmada desde ISPCube"),
            meta_data=timeline_spec.get("meta_data", {}),
        )
        db.add(audit_event)
    
    # Auto-crear OT según tipo
    if payload.ticket_type == TicketType.internal and payload.internal_subtype in _INTERNAL_FIELD_SUBTYPES:
        # Ticket interno de CAMPO → OT de infraestructura con consigna específica del subtipo.
        wo_instruction = _internal_operational_instruction(
            payload.internal_subtype.value if payload.internal_subtype else None,
            payload.internal_location,
            payload.internal_node_id,
        )
        if payload.description and payload.description.strip():
            wo_instruction = f"{wo_instruction} | Detalle: {payload.description.strip()}"

        create_work_order_for_ticket(
            db,
            ticket=ticket,
            author_id=user_id,
            ot_type=WorkOrderType.infrastructure,
            priority=ticket_priority,
            operational_instruction=wo_instruction,
            extra_custom_data={
                "ticket_type": payload.ticket_type.value,
                "internal_subtype": payload.internal_subtype.value if payload.internal_subtype else None,
                "internal_node_id": payload.internal_node_id,
                "internal_location": payload.internal_location,
            },
            timeline_content=wo_instruction,
            timeline_meta_extra={
                "source": "ticket_auto_create",
                "ticket_type": payload.ticket_type.value,
                "internal_subtype": payload.internal_subtype.value if payload.internal_subtype else None,
            },
        )
    elif payload.ticket_type in [TicketType.installation, TicketType.withdrawal, TicketType.relocation, TicketType.fiber_migration, TicketType.mesh, TicketType.tv]:
        # WorkOrderType ya no tiene el valor genérico 'install': la migración
        # 2026_06_07_002 lo dividió en 'install_ftth' e 'install_aire'. Resolver
        # el tipo de OT según la tecnología declarada; por defecto FTTH.
        if payload.ticket_type == TicketType.installation and payload.installation_tech == "wireless":
            resolved_ot_type = WorkOrderType.install_aire
        else:
            ot_type_map = {
                TicketType.installation: WorkOrderType.install_ftth,
                TicketType.withdrawal: WorkOrderType.pickup,
                TicketType.relocation: WorkOrderType.install_ftth,
                TicketType.fiber_migration: WorkOrderType.install_ftth,
                TicketType.mesh: WorkOrderType.install_aire,
                TicketType.tv: WorkOrderType.install,
            }
            resolved_ot_type = ot_type_map[payload.ticket_type]
        
        # Nota más descriptiva para la OT (reutiliza la descripción del ticket)
        if payload.ticket_type == TicketType.fiber_migration:
            wo_note = payload.description or (
                f"Pase a fibra de la conexión {payload.connection_id}. "
                f"Retirar antena/equipo de aire instalado."
            )
        elif payload.ticket_type == TicketType.mesh:
            wo_note = payload.description or (
                f"Instalación de sistema mesh en la conexión {payload.connection_id}."
            )
            # Opcional: enriquecer la OT con la marca de la ONT de origen para
            # que el técnico lleve equipos compatibles (Huawei/ZTE/TP-Link...).
            ont_sn, ont_vendor = _lookup_ont_for_connection(db, payload.connection_id)
            if ont_sn:
                vendor_label = f"{ont_vendor} " if ont_vendor else ""
                wo_note += f" | ONT origen: {vendor_label}(SN {ont_sn})"
        elif payload.ticket_type == TicketType.tv:
            wo_note = payload.description or (
                f"Instalación del servicio de TV en la conexión {payload.connection_id}. "
                f"Instalar la app y configurar el usuario de TV."
            )
        else:
            wo_note = payload.description or (
                f"Traslado desde conexión {payload.origin_connection_id} hacia "
                f"{payload.destination_connection_id or 'destino manual'}"
            )
        if payload.availability_note:
            wo_note = f"{wo_note} | Disponibilidad: {payload.availability_note}"

        create_work_order_for_ticket(
            db,
            ticket=ticket,
            author_id=user_id,
            ot_type=resolved_ot_type,
            priority=ticket_priority,
            operational_instruction=wo_note,
            extra_custom_data={
                "ticket_type": payload.ticket_type.value,
                "installation_tech": payload.installation_tech,
                "origin_connection_id": payload.origin_connection_id,
                "destination_connection_id": payload.destination_connection_id,
            },
            timeline_content=wo_note,
            timeline_meta_extra={
                "source": "ticket_auto_create",
                "ticket_type": payload.ticket_type.value,
            },
        )
    
    db.commit()
    db.refresh(ticket)
    db.refresh(ticket, attribute_names=["creator", "assigned_to"])
    
    # 🔒 AUDIT LOG: Registrar creación de ticket
    try:
        log_create(
            db=db,
            user_id=user_id,
            entity_name="tickets",
            entity_id=ticket.id,
            new_values={
                "subject": ticket.subject,
                "priority": ticket.priority.value,
                "status": ticket.status.value,
                "ticket_type": ticket.ticket_type.value,
                "connection_id": ticket.connection_id,
                "assigned_to_id": ticket.assigned_to_id
            }
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar creación de ticket {ticket.id}: {audit_error}")
    
    return _ticket_to_response(ticket)



@router.get("/by-connection/{connection_id}", response_model=List[TicketResponse])
def get_tickets_by_connection(
    connection_id: int,
    limit: int = Query(5, ge=1, le=20),
    exclude_ticket_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Obtener historial de tickets de una conexión específica.
    
    Args:
        connection_id: ID de la conexión
        limit: Cantidad máxima de tickets a retornar (default 5)
        exclude_ticket_id: ID de ticket a excluir (generalmente el ticket actual)
    
    Returns:
        Lista de tickets ordenados por fecha descendente (más recientes primero)
    """
    stmt = (
        select(Ticket)
        .where(Ticket.connection_id == connection_id)
        .options(joinedload(Ticket.creator), joinedload(Ticket.assigned_to))
        .order_by(Ticket.created_at.desc())
    )
    
    if exclude_ticket_id:
        stmt = stmt.where(Ticket.id != exclude_ticket_id)
    
    tickets = db.execute(stmt.limit(limit)).scalars().all()
    return [_ticket_to_response(t) for t in tickets]


@router.get("/{ticket_id}/", response_model=TicketDetailResponse)
@router.get("/{ticket_id}", response_model=TicketDetailResponse)
def get_ticket_detail(ticket_id: int, db: Session = Depends(get_db)):
    stmt = (
        select(Ticket)
        .where(Ticket.id == ticket_id)
        .options(
            joinedload(Ticket.creator),
            joinedload(Ticket.assigned_to),
            selectinload(Ticket.timeline),
            selectinload(Ticket.work_orders).joinedload(WorkOrder.technician),
        )
    )
    ticket = db.execute(stmt).scalars().first()
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    timeline_events = sorted(ticket.timeline, key=lambda ev: ev.created_at)
    # Pasar db a _timeline_to_response para que pueda traer estados dinámicos de OTs
    timeline = [_timeline_to_response(ev, db) for ev in timeline_events]
    work_orders = [_workorder_to_response(wo) for wo in ticket.work_orders]

    # Enriquecer con datos de la conexión (si existe)
    effective_connection_id = (
        ticket.connection_id
        or ticket.destination_connection_id
        or ticket.origin_connection_id
    )

    connection_details = None
    if effective_connection_id:
        conn_data = db.execute(
            text("""
                SELECT 
                    c.connection_id,
                    c.pppoe_username,
                    COALESCE(c.direccion, cl.address) as address,
                    cl.name as client_name,
                    cl.doc_number as client_dni,
                    n.name as node_name,
                    n.ip_address as node_ip,
                    n.vlans as vlans,
                    p.name as plan_name,
                    p.speed as plan_speed,
                    c.latitude,
                    c.longitude,
                    c.address_parts,
                    COALESCE(
                        ct.number,
                        cl.raw_data->>'phone',
                        cl.raw_data->>'mobile',
                        cl.raw_data->>'telefono'
                    ) as phone
                FROM connections c
                LEFT JOIN clientes cl ON c.customer_id = cl.id
                LEFT JOIN LATERAL (
                    SELECT ct_inner.number
                    FROM clientes_telefonos ct_inner
                    WHERE ct_inner.customer_id = cl.id
                      AND ct_inner.number IS NOT NULL
                      AND btrim(ct_inner.number) <> ''
                    ORDER BY ct_inner.id ASC
                    LIMIT 1
                ) ct ON true
                LEFT JOIN nodes n ON c.node_id = n.node_id
                LEFT JOIN plans p ON c.plan_id = p.plan_id
                WHERE c.connection_id = :conn_id
                LIMIT 1
            """),
            {"conn_id": effective_connection_id}
        ).first()
        
        if conn_data:
            connection_details = ConnectionDetailsResponse(
                connection_id=conn_data[0],
                pppoe_username=conn_data[1],
                address=conn_data[2],
                client_name=conn_data[3],
                client_dni=conn_data[4],
                node_name=conn_data[5],
                node_ip=conn_data[6],
                vlans=conn_data[7],
                plan_name=conn_data[8],
                plan_speed=conn_data[9],
                phone=conn_data[13],
                latitude=float(conn_data[10]) if conn_data[10] is not None else None,
                longitude=float(conn_data[11]) if conn_data[11] is not None else None,
                address_parts=conn_data[12],
            )

    internal_company = get_company_name(db) if ticket.ticket_type.value == "internal" else None

    return TicketDetailResponse(
        **_ticket_to_response(
            ticket,
            client_name=internal_company or (connection_details.client_name if connection_details else None),
            client_dni=connection_details.client_dni if connection_details else None,
            connection_id_override=effective_connection_id,
        ).model_dump(),
        connection_details=connection_details,
        timeline=timeline,
        work_orders=work_orders,
    )


@router.post("/{ticket_id}/work-orders/", response_model=WorkOrderResponse, status_code=status.HTTP_201_CREATED)
@router.post("/{ticket_id}/work-orders", response_model=WorkOrderResponse, status_code=status.HTTP_201_CREATED)
def create_work_order(
    ticket_id: int,
    payload: WorkOrderCreate,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_user_id),
):
    ticket = validate_ticket_for_work_order(ticket_id, db)

    try:
        work_order = create_work_order_for_ticket(
            db,
            ticket=ticket,
            author_id=user_id,
            ot_type=payload.ot_type,
            priority=payload.priority,
            operational_instruction=payload.operational_instruction,
            description=payload.description,
            notes=payload.notes,
            latitude=payload.latitude,
            longitude=payload.longitude,
            timeline_meta_extra={"source": "tickets_router"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    db.commit()
    db.refresh(work_order)
    db.refresh(work_order, attribute_names=["technician"])
    return _workorder_to_response(work_order)


@router.get("/{ticket_id}/close-validations")
def get_close_validations(
    ticket_id: int,
    db: Session = Depends(get_db),
):
    """
    Retorna validaciones a mostrar antes de cerrar/cancelar un ticket.
    Útil para que el frontend muestre confirmación si hay OTs sin finalizar
    o si se va a ejecutar rollback de datos sincronizados.
    """
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    from src.services.installation_rollback import (
        has_executed_work_orders,
        has_visited_failed_work_order,
    )

    unfinished_wo = any(
        wo.status.value not in {"completed", "failed"}
        for wo in ticket.work_orders
    )

    return {
        "has_unfinished_work_orders": unfinished_wo,
        "is_installation": ticket.ticket_type == TicketType.installation,
        "will_cleanup": (
            ticket.ticket_type == TicketType.installation
            and ticket.connection_details is not None
            and "_sync_connection_id" in (ticket.connection_details or {})
            and not has_executed_work_orders(ticket)
            and not has_visited_failed_work_order(ticket)
        ),
    }


@router.patch("/{ticket_id}/", response_model=TicketResponse)
@router.patch("/{ticket_id}", response_model=TicketResponse)
def update_ticket(
    ticket_id: int,
    payload: TicketUpdate,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_user_id),
):
    """Actualización parcial de un ticket."""
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    # 🔒 AUDIT LOG: Capturar valores antiguos ANTES del update
    old_values = {
        "priority": ticket.priority.value,
        "status": ticket.status.value,
        "assigned_to_id": ticket.assigned_to_id,
        "availability_note": ticket.availability_note
    }

    # Actualizar solo los campos que vienen en el payload
    changes = []
    if payload.priority is not None and payload.priority != ticket.priority:
        old_label = PRIORITY_LABELS.get(ticket.priority.value, ticket.priority.value)
        new_label = PRIORITY_LABELS.get(payload.priority.value, payload.priority.value)
        ticket.priority = payload.priority
        changes.append(f"Prioridad cambiada de {old_label} a {new_label}")
    
    if payload.status is not None and payload.status != ticket.status:
        old_label = STATUS_LABELS.get(ticket.status.value, ticket.status.value)
        new_label = STATUS_LABELS.get(payload.status.value, payload.status.value)
        ticket.status = payload.status
        changes.append(f"Estado cambiado de {old_label} a {new_label}")

        # === ROLLBACK: Si se cierra/cancela un ticket de instalación sin OTs ejecutadas ===
        if payload.status in (TicketStatus.closed, TicketStatus.cancelled):
            if ticket.ticket_type == TicketType.installation:
                from src.services.installation_rollback import (
                    has_executed_work_orders,
                    has_visited_failed_work_order,
                    rollback_installation_sync,
                )

                if not has_executed_work_orders(ticket) and not has_visited_failed_work_order(ticket):
                    # Ejecutar rollback (elimina connection, cliente huérfano, cancela OTs)
                    rollback_result = rollback_installation_sync(db, ticket)

                    if (
                        rollback_result.get("connection_deleted")
                        or rollback_result.get("cliente_deleted")
                        or rollback_result.get("work_orders_cancelled", 0) > 0
                    ):
                        parts = []
                        if rollback_result["connection_deleted"]:
                            parts.append("conexión eliminada")
                        if rollback_result["cliente_deleted"]:
                            parts.append("cliente eliminado")
                        if rollback_result["work_orders_cancelled"]:
                            parts.append(
                                f"{rollback_result['work_orders_cancelled']} OT(s) cancelada(s)"
                            )
                        changes.append(
                            f"🧹 Rollback instalación: {', '.join(parts)}"
                        )
    
    if payload.assigned_to_id is not None:
        old_user = ticket.assigned_to
        ticket.assigned_to_id = payload.assigned_to_id
        db.flush()
        db.refresh(ticket, attribute_names=["assigned_to"])
        new_name = _safe_name(ticket.assigned_to) if ticket.assigned_to else "Sin asignar"
        old_name = _safe_name(old_user) if old_user else "Sin asignar"
        changes.append(f"Asignado cambiado de {old_name} a {new_name}")

    if payload.availability_note is not None and payload.availability_note != ticket.availability_note:
        old_value = ticket.availability_note or "Sin nota"
        new_value = payload.availability_note or "Sin nota"
        ticket.availability_note = payload.availability_note
        changes.append(f"Disponibilidad actualizada: {old_value} -> {new_value}")

    # Crear evento en el timeline si hubo cambios
    if changes:
        timeline_event = TicketTimeline(
            ticket_id=ticket.id,
            author_id=user_id,
            event_type=TicketTimelineEventType.status_change,
            content=". ".join(changes),
            meta_data=None,
        )
        db.add(timeline_event)

    db.commit()
    db.refresh(ticket, attribute_names=["creator", "assigned_to"])
    
    # 🔒 AUDIT LOG: Registrar actualización de ticket (solo si hubo cambios)
    if changes:
        try:
            new_values = {
                "priority": ticket.priority.value,
                "status": ticket.status.value,
                "assigned_to_id": ticket.assigned_to_id,
                "availability_note": ticket.availability_note
            }
            log_update(
                db=db,
                user_id=user_id,
                entity_name="tickets",
                entity_id=ticket.id,
                old_values=old_values,
                new_values=new_values
            )
        except Exception as audit_error:
            logger.error(f"❌ [AUDIT] Error al registrar actualización de ticket {ticket.id}: {audit_error}")
    
    return _ticket_to_response(ticket)


@router.post("/{ticket_id}/timeline/", response_model=TimelineEventResponse, status_code=status.HTTP_201_CREATED)
@router.post("/{ticket_id}/timeline", response_model=TimelineEventResponse, status_code=status.HTTP_201_CREATED)
async def create_timeline_event_with_attachments(
    ticket_id: int,
    content: str = Form(..., min_length=1, description="Contenido de la nota"),
    files: Optional[List[UploadFile]] = File(None, description="Archivos adjuntos opcionales"),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_user_id),
):
    """
    Crear un evento NOTE en la cronología con opción de archivos adjuntos.
    
    Multipart Form Data:
    - content: str - Texto de la nota (requerido)
    - files: List[UploadFile] - Archivos adjuntos (opcional)
    
    Lógica Atómica:
    1. Valida ticket existe
    2. Valida y guarda archivos en disco
    3. Crea registros en TicketAttachment
    4. Crea UN SOLO evento NOTE con meta_data.attachments
    5. Retorna evento con lista de adjuntos
    """
    # Validar ticket existe
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket no encontrado"
        )
    
    # Procesar archivos
    attachments_list = []
    
    if files and len(files) > 0:
        # Crear directorio para este ticket
        ticket_media_dir = MEDIA_DIR / "tickets" / str(ticket_id)
        ticket_media_dir.mkdir(parents=True, exist_ok=True)
        
        for file in files:
            if not file.filename:
                continue
            
            # Validar extensión
            is_valid, error_msg = _validate_file(file)
            if not is_valid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=error_msg
                )
            
            # Leer contenido
            try:
                file_content = await file.read()
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Error al leer archivo: {str(e)}"
                )
            
            # Validar tamaño
            if len(file_content) > MAX_FILE_SIZE:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"Archivo {file.filename} muy grande (máx 10MB)"
                )
            
            # Generar nombre único
            unique_id = str(uuid.uuid4())[:8]
            safe_filename = Path(file.filename).stem.replace(" ", "_")
            ext = _get_file_extension(file.filename)
            unique_filename = f"{unique_id}_{safe_filename}{ext}"
            
            # Rutas
            relative_path = f"tickets/{ticket_id}/{unique_filename}"
            full_path = ticket_media_dir / unique_filename
            
            # Guardar en disco
            try:
                with open(full_path, "wb") as f:
                    f.write(file_content)
            except Exception as e:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Error al guardar archivo: {str(e)}"
                )
            
            # Crear registro en TicketAttachment
            attachment = TicketAttachment(
                ticket_id=ticket_id,
                uploader_id=user_id,
                filename=file.filename,
                filepath=relative_path,
                content_type=file.content_type or "application/octet-stream",
                size=len(file_content),
            )
            db.add(attachment)
            db.flush()  # Para obtener el ID
            
            # Agregar a lista para meta_data
            attachments_list.append({
                "id": attachment.id,
                "name": file.filename,
                "url": f"/media/{relative_path}",
                "type": file.content_type or "application/octet-stream",
                "size": len(file_content),
            })
    
    # Crear evento TIMELINE
    timeline_event = TicketTimeline(
        ticket_id=ticket_id,
        author_id=user_id,
        event_type=TicketTimelineEventType.note,
        content=content.strip(),
        meta_data={
            "attachments": attachments_list
        } if attachments_list else None,
    )
    db.add(timeline_event)
    db.commit()
    db.refresh(timeline_event, attribute_names=["author"])
    return _timeline_to_response(timeline_event)


# ============================================
# ATTACHMENT ENDPOINTS — DEPRECATED (MinIO)
# ============================================
# El upload de archivos ahora usa tickets_v2_attachment.py con MinIO.
# Este endpoint se reemplazó por la versión en tickets_v2_attachment.py.
# Mantenemos esto solo como referencia; FastAPI usará el de tickets_v2_attachment.py.


# ============================================
# Connection Assets & Notes (por ticket)
# ============================================


@router.get(
    "/{ticket_id}/connection-assets",
    response_model=ConnectionAssetsListResponse,
)
def get_ticket_connection_assets(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Obtener activos instalados en la conexión asociada al ticket."""
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket no encontrado")
    if not ticket.connection_id:
        return ConnectionAssetsListResponse(connection_id=0, assets=[])

    assets = (
        db.query(ConnectionAsset)
        .filter(ConnectionAsset.connection_id == ticket.connection_id)
        .order_by(ConnectionAsset.installed_at.desc())
        .all()
    )
    return ConnectionAssetsListResponse(
        connection_id=ticket.connection_id,
        assets=[ConnectionAssetResponse.model_validate(a) for a in assets],
    )


@router.get(
    "/{ticket_id}/connection-notes",
    response_model=ConnectionNotesListResponse,
)
def get_ticket_connection_notes(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Obtener notas de la conexión asociada al ticket."""
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket no encontrado")
    if not ticket.connection_id:
        return ConnectionNotesListResponse(connection_id=0, notes=[])

    notes = (
        db.query(ConnectionNote)
        .filter(ConnectionNote.connection_id == ticket.connection_id)
        .order_by(ConnectionNote.is_pinned.desc(), ConnectionNote.created_at.desc())
        .all()
    )
    return ConnectionNotesListResponse(
        connection_id=ticket.connection_id,
        notes=[ConnectionNoteResponse.model_validate(n) for n in notes],
    )

