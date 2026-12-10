"""
wo_completion_service - Lógica de negocio para completar una OT.

Orquesta en una sola transacción:
  1. Validación de stock suficiente
  2. Descarga de stock BULK del warehouse del técnico
  3. Actualización de SerialItem (status, connection_id)
  4. Creación de ConnectionAsset (trazabilidad)
  5. Registro de StockMovement (auditoría)
  6. Actualización de la OT (status, completed_at, resolución)
  7. Evento de timeline
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from src.models.tickets import (
    WorkOrder,
    WorkOrderItem,
    WorkOrderStatus,
    Ticket,
    TicketTimeline,
    TicketTimelineEventType,
    TicketType,
)
from src.models.inventory import (
    StockBulk,
    SerialItem,
    SerialItemStatus,
    StockMovement,
    MovementType,
    ConnectionAsset,
    ConnectionAssetStatus,
    ConnectionNote,
    ConsumptionLog,
)
from src.models.user import User
from src.models.beholder import Connection

logger = logging.getLogger(__name__)


class CompletionError(Exception):
    """Error controlado durante el proceso de cierre de OT."""
    pass


# Tolerancia para comparaciones de stock con floats. Evita falsos "stock
# insuficiente" al consumir la última unidad de un producto compuesto
# (blister/bobina) por deriva de precisión en float (ej. 0.9999999999 vs 1.0).
_FLOAT_EPSILON = 1e-9


def is_internal_ticket(ticket) -> bool:
    """True si el ticket es de trabajo interno (infraestructura/oficina), sin conexión.

    Regla estructural: los ítems SERIALIZED de una OT interna se consumen como
    material de infraestructura (sin `connection_id` ni `ConnectionAsset`), no se
    instalan en un cliente.
    """
    if ticket is None:
        return False
    tt = getattr(ticket, "ticket_type", None)
    return tt is not None and getattr(tt, "value", tt) == TicketType.internal.value


def complete_work_order_with_inventory(
    db: Session,
    work_order: WorkOrder,
    current_user: User,
    *,
    resolution_category: Optional[str] = None,
    resolution_notes: Optional[str] = None,
    photo_urls: Optional[list[str]] = None,
    connection_note: Optional[str] = None,
    installation_signal_dbm: Optional[float] = None,
    installation_connection_id: Optional[int] = None,
) -> WorkOrder:
    """
    Completar una OT procesando todo el inventario asociado.

    Args:
        db: Sesión de base de datos
        work_order: OT a completar (debe venir con work_order_items cargados)
        current_user: Usuario que ejecuta el cierre
        resolution_category: Categoría de resolución
        resolution_notes: Notas de resolución
        photo_urls: URLs de fotos de evidencia
        connection_note: Nota opcional para la conexión

    Returns:
        WorkOrder actualizada

    Raises:
        CompletionError: Si hay errores de validación (stock, permisos, etc.)
    """
    # ============================================================
    # 1. Validaciones previas
    # ============================================================
    if work_order.status == WorkOrderStatus.completed:
        raise CompletionError("La OT ya está completada")

    if work_order.status == WorkOrderStatus.failed:
        raise CompletionError("La OT está marcada como fallida")

    if work_order.status == WorkOrderStatus.cancelled:
        raise CompletionError("La OT está cancelada y no se puede completar")

    # Obtener connection_id desde el ticket asociado
    ticket = db.query(Ticket).filter(Ticket.id == work_order.ticket_id).first()
    if not ticket:
        raise CompletionError("Ticket asociado no encontrado")

    # Resolver la conexión efectiva: los tickets de instalación usan
    # destination_connection_id y los de traslado origin_connection_id,
    # pudiendo quedar connection_id en NULL.
    connection_id = (
        installation_connection_id
        or ticket.connection_id
        or ticket.destination_connection_id
        or ticket.origin_connection_id
    )
    # Regla estructural: los tickets internos (postes, fibra, nodo, torre, oficina)
    # no están ligados a una conexión de cliente. Su inventario se consume como
    # material de infraestructura: los SERIALIZED quedan en estado CONSUMED sin
    # ConnectionAsset ni FK a `connections`. El resto de flujos sí exige conexión.
    if connection_id is None and not is_internal_ticket(ticket):
        raise CompletionError(
            "El ticket no tiene una conexión asociada. "
            "No se puede trazar el inventario sin conexión."
        )

    # La conexión debe existir realmente en la tabla connections: un ticket
    # antiguo puede apuntar a una conexión que ya no está (volcado/sincronización
    # posterior). Sin este chequeo, el INSERT/UPDATE de serial_items o
    # work_order_items rompe la FK y termina en un 500 incontrolado.
    if connection_id is not None:
        _ensure_connection_exists(db, connection_id)

    # Obtener items de la OT (debe estar cargada con joinedload)
    items = work_order.work_order_items
    if not items:
        logger.warning(f"OT #{work_order.id} completada sin items de inventario")

    # Resolver el warehouse MOBILE desde el equipo asignado a la OT (consistente
    # con el frontend), no desde el usuario que ejecuta el cierre. Así un
    # coordinador/admin puede cerrar la OT y descontar del depósito correcto.
    warehouse_id = _get_work_order_warehouse_id(db, work_order, current_user.id)

    # ============================================================
    # 2. Procesar cada item
    # ============================================================
    errors: list[str] = []

    for item in items:
        try:
            _process_item(db, item, connection_id, current_user.id, work_order.id, warehouse_id)
        except CompletionError as e:
            errors.append(str(e))

    if errors:
        raise CompletionError(
            "Errores al procesar inventario: " + "; ".join(errors)
        )

    # ============================================================
    # 3. Actualizar WorkOrder
    # ============================================================
    now = datetime.now(timezone.utc)
    # Detectar si es "No Realizada" (el endpoint mapea "no_realizada" → "incomplete")
    is_no_realizada = resolution_category in ('no_realizada', 'incomplete')
    work_order.status = WorkOrderStatus.failed if is_no_realizada else WorkOrderStatus.completed
    work_order.completed_at = now
    # Registrar quién completó la OT cuando no hay técnico asignado: habilita que la
    # bitácora de gracia ("mismo día, propia OT") auto-aplique para quien la cerró.
    if work_order.technician_id is None:
        work_order.technician_id = current_user.id
    work_order.resolution_category = resolution_category
    work_order.resolution_notes = resolution_notes
    if photo_urls:
        work_order.photo_urls = photo_urls

    # ============================================================
    # 4. Timeline event - card clickeable con status visible
    # ============================================================
    final_status = WorkOrderStatus.failed if is_no_realizada else WorkOrderStatus.completed
    action_label = "No Realizada" if is_no_realizada else "Completada"
    item_count = len(items)
    
    timeline_meta = {
        "work_order_id": work_order.id,
        "status": final_status.value,            # ← frontend TicketDetailPage.jsx:265 usa .status
        "current_status": final_status.value,    # ← frontend TicketTimeline.jsx:116 usa .current_status
        "work_order_status": final_status.value, # ← legado
        "resolution_category": resolution_category,
        "item_count": item_count,
        "closed_without_materials": item_count == 0,
        "action_code": "no_realizada" if is_no_realizada else "realizada",
    }
    
    # Contenido descriptivo para que el operador entienda sin abrir la OT
    content_parts = [
        f"🛠️ OT #{work_order.id} — {action_label}",
    ]
    if item_count > 0:
        content_parts.append(f"📦 {item_count} material(es) procesado(s)")
    if resolution_notes:
        content_parts.append(f"📝 {resolution_notes[:200]}{'...' if len(resolution_notes) > 200 else ''}")
    
    timeline_event = TicketTimeline(
        ticket_id=work_order.ticket_id,
        author_id=current_user.id,
        event_type=TicketTimelineEventType.ot_event,
        content="\n".join(content_parts),
        meta_data=timeline_meta,
    )
    db.add(timeline_event)

    # ============================================================
    # 5. Connection Note (opcional)
    # ============================================================
    # Solo si hay conexión: en trabajo interno (connection_id=None) una nota de
    # conexión violaría el NOT NULL de `connection_notes.connection_id` (→ 500).
    if connection_id is not None and connection_note and connection_note.strip():
        note = ConnectionNote(
            connection_id=connection_id,
            work_order_id=work_order.id,
            author_id=current_user.id,
            note=connection_note.strip(),
            is_pinned=False,
        )
        db.add(note)

    # ============================================================
    # 6. Guardar nivel de señal de instalación (si se proporcionó)
    # ============================================================
    if installation_signal_dbm is not None and ticket.connection:
        ticket.connection.installation_signal_dbm = installation_signal_dbm
        logger.info(
            f"Conexión #{connection_id}: signal_dbm={installation_signal_dbm} "
            f"registrado desde OT #{work_order.id}"
        )

    # ============================================================
    # 7. Actualizar connection_id en WorkOrderItems (histórico BULK)
    # ============================================================
    for item in items:
        item.connection_id = connection_id

    db.flush()
    return work_order


def _process_item(
    db: Session,
    item: WorkOrderItem,
    connection_id: int,
    user_id: int,
    work_order_id: int,
    warehouse_id: Optional[int] = None,
) -> None:
    """
    Procesa un item individual:
      - BULK: descuenta de StockBulk
      - SERIALIZED: actualiza SerialItem + crea ConnectionAsset
    """
    # Determinar tipo de producto
    from src.models.inventory import Product
    product = db.query(Product).filter(Product.id == item.product_id).first()
    if not product:
        raise CompletionError(f"Producto ID {item.product_id} no encontrado en catálogo")

    # BULK compuesto con serial reportado: consumir saldo de unidad trazable
    # (ej: bobina de drop por metros), evitando flujo bulk agregado.
    if product.type == "BULK" and product.is_composite and item.serial_number:
        serial_item = (
            db.query(SerialItem)
            .filter(SerialItem.serial_number == item.serial_number)
            .first()
        )
        if not serial_item:
            raise CompletionError(
                f"Serial {item.serial_number} no encontrado en inventario"
            )
        if not serial_item.is_generated_barcode:
            raise CompletionError(
                f"Serial {item.serial_number} no corresponde a unidad trazable compuesta"
            )
        _process_composite_tracked_serial_item(
            db=db,
            item=item,
            product=product,
            serial_item=serial_item,
            connection_id=connection_id,
            user_id=user_id,
            work_order_id=work_order_id,
        )
        return

    if product.type == "BULK":
        _process_bulk_item(db, item, product, connection_id, user_id, work_order_id, warehouse_id)
    elif product.type == "SERIALIZED":
        _process_serialized_item(db, item, product, connection_id, user_id, work_order_id)
    else:
        logger.warning(f"Tipo de producto desconocido: {product.type} para item {item.id}")


def _process_bulk_item(
    db: Session,
    item: WorkOrderItem,
    product,
    connection_id: int,
    user_id: int,
    work_order_id: int,
    warehouse_id: Optional[int] = None,
) -> None:
    """Descarga stock BULK del warehouse del técnico."""
    # Warehouse a descontar: el persistido en el item (fuente autoritativa resuelta
    # en el alta); si es legacy (NULL), se re-resuelve desde el equipo de la OT y,
    # como último recurso, el MOBILE del usuario que ejecuta el cierre.
    resolved_warehouse_id = (
        item.warehouse_id
        or warehouse_id
        or _get_technician_warehouse_id(db, user_id)
    )
    if not resolved_warehouse_id:
        raise CompletionError(
            f"No se pudo determinar el depósito móvil del técnico para descontar {product.name}"
        )

    # Snapshot del depósito efectivo para reversa exacta desde la bitácora (P2).
    item.previous_warehouse_id = resolved_warehouse_id

    stock_entry = (
        db.query(StockBulk)
        .filter(
            StockBulk.product_id == item.product_id,
            StockBulk.warehouse_id == resolved_warehouse_id,
        )
        .first()
    )

    quantity_to_deduct = item.quantity
    quantity_in_base = item.quantity

    if product.is_composite:
        if not product.unit_size or product.unit_size <= 0:
            raise CompletionError(
                f"El producto compuesto {product.name} no tiene unit_size válido"
            )
        # La OT reporta unidades base (conectores/metros); el stock físico está
        # normalizado en unidades compuestas (blisters/bobinas). Se convierte
        # base → compuesta y se redondea para evitar deriva de float.
        quantity_to_deduct = round(item.quantity / product.unit_size, 6)

    if not stock_entry or (stock_entry.quantity + _FLOAT_EPSILON) < quantity_to_deduct:
        raise CompletionError(
            f"Stock insuficiente de {product.name}: "
            f"disponible {stock_entry.quantity if stock_entry else 0}, "
            f"requerido {quantity_to_deduct}"
        )

    # Descontar stock: redondear y clampear a 0 exacto (nunca negativo ni 1e-9 residual).
    stock_entry.quantity = round(max(0.0, stock_entry.quantity - quantity_to_deduct), 6)

    if product.is_composite:
        notes_suffix = (
            f" | consumo reportado: {quantity_in_base} {product.unit_measure or 'base'}"
            f" => descuento: {quantity_to_deduct} {product.composite_unit_label or 'unidad compuesta'}"
        )
    else:
        notes_suffix = f" | consumo: {item.quantity}"

    # Registrar movimiento
    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=stock_entry.warehouse_id,
        to_warehouse_id=None,
        quantity=quantity_to_deduct,
        movement_type=MovementType.CONSUMPTION,
        reference=f"OT #{work_order_id}",
        user_id=user_id,
        notes=f"Consumo: {product.name} x{quantity_to_deduct}{notes_suffix}",
    )
    db.add(movement)


def _ensure_connection_exists(db: Session, connection_id: int) -> None:
    """
    Verifica que la conexión exista antes de asignarla a un SerialItem.

    Evita un IntegrityError (fk_serial_items_connection_id) cuando un ticket
    antiguo referencia una conexión que ya no está en la base (por ejemplo, un
    volcado de datos más reciente que no incluye esa conexión).
    """
    if not db.get(Connection, connection_id):
        raise CompletionError(
            f"La conexión #{connection_id} asociada al ticket no existe en la "
            "base de datos. No se puede trazar el inventario sin una conexión válida."
        )


def _process_serialized_item(
    db: Session,
    item: WorkOrderItem,
    product,
    connection_id: int,
    user_id: int,
    work_order_id: int,
) -> None:
    """Actualiza SerialItem y crea ConnectionAsset."""
    if not item.serial_number:
        raise CompletionError(
            f"Item serializado #{item.id} ({product.name}) no tiene número de serie"
        )

    # Buscar el serial item
    serial_item = (
        db.query(SerialItem)
        .filter(SerialItem.serial_number == item.serial_number)
        .first()
    )

    if not serial_item:
        raise CompletionError(
            f"Serial {item.serial_number} no encontrado en inventario"
        )

    if serial_item.status == SerialItemStatus.INSTALLED:
        raise CompletionError(
            f"Serial {item.serial_number} ya está instalado en otra conexión"
        )

    # Trabajo interno (sin conexión de cliente): el serial se consume como material
    # de infraestructura, sin validar conexión ni crear ConnectionAsset.
    if connection_id is None:
        item.previous_serial_status = (
            serial_item.status.value if serial_item.status else None
        )
        item.previous_warehouse_id = serial_item.warehouse_id
        warehouse_id = serial_item.warehouse_id
        virtual_wh_id = _get_virtual_warehouse_id(db)
        serial_item.status = SerialItemStatus.CONSUMED
        serial_item.warehouse_id = virtual_wh_id
        serial_item.connection_id = None
        serial_item.ticket_related_id = item.work_order_id
        movement = StockMovement(
            product_id=item.product_id,
            from_warehouse_id=warehouse_id,
            to_warehouse_id=None,
            serial_item_id=serial_item.id,
            movement_type=MovementType.CONSUMPTION,
            reference=f"OT #{work_order_id}",
            user_id=user_id,
            notes=f"Consumido en trabajo interno: {product.name} SN:{item.serial_number}",
        )
        db.add(movement)
        return

    # La conexión debe existir para poder instalar el serial (FK serial_items.connection_id).
    _ensure_connection_exists(db, connection_id)

    # Swap blando (§10.9): si la conexión ya tiene un activo INSTALLED del mismo
    # producto, se retira el anterior (REMOVED + devuelto al móvil) antes de
    # instalar el nuevo. Reemplazo atómico dentro del mismo cierre.
    existing_asset = (
        db.query(ConnectionAsset)
        .filter(
            ConnectionAsset.connection_id == connection_id,
            ConnectionAsset.product_id == item.product_id,
            ConnectionAsset.status == ConnectionAssetStatus.INSTALLED.value,
            ConnectionAsset.serial_item_id != serial_item.id,
        )
        .first()
    )
    if existing_asset:
        old_serial = db.get(SerialItem, existing_asset.serial_item_id)
        existing_asset.status = ConnectionAssetStatus.REMOVED.value
        existing_asset.removed_at = datetime.now(timezone.utc)
        existing_asset.removed_by_wo_id = work_order_id
        existing_asset.notes = (
            (existing_asset.notes + " | " if existing_asset.notes else "")
            + f"Reemplazado por {item.serial_number}"
        )
        if old_serial:
            old_serial.status = SerialItemStatus.IN_VEHICLE
            old_serial.warehouse_id = serial_item.warehouse_id  # vuelve al móvil
            old_serial.connection_id = None

    if product.is_composite and serial_item.is_generated_barcode:
        _process_composite_tracked_serial_item(
            db=db,
            item=item,
            product=product,
            serial_item=serial_item,
            connection_id=connection_id,
            user_id=user_id,
            work_order_id=work_order_id,
        )
        return

    # Snapshot para reversa exacta desde la bitácora (P2).
    item.previous_serial_status = (
        serial_item.status.value if serial_item.status else None
    )
    item.previous_warehouse_id = serial_item.warehouse_id

    warehouse_id = serial_item.warehouse_id
    virtual_wh_id = _get_virtual_warehouse_id(db)

    # Actualizar SerialItem: se mueve al warehouse VIRTUAL (instalado en cliente)
    serial_item.status = SerialItemStatus.INSTALLED
    serial_item.warehouse_id = virtual_wh_id
    serial_item.connection_id = connection_id
    serial_item.ticket_related_id = item.work_order_id

    # Crear ConnectionAsset
    asset = ConnectionAsset(
        connection_id=connection_id,
        serial_item_id=serial_item.id,
        product_id=item.product_id,
        serial_number=item.serial_number,
        status=ConnectionAssetStatus.INSTALLED,
        installed_at=datetime.now(timezone.utc),
        installed_by_wo_id=work_order_id,
        notes=item.notes,
    )
    db.add(asset)

    # Registrar movimiento
    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=warehouse_id,
        to_warehouse_id=None,
        serial_item_id=serial_item.id,
        movement_type=MovementType.CONSUMPTION,
        reference=f"OT #{work_order_id}",
        user_id=user_id,
        notes=f"Instalado: {product.name} SN:{item.serial_number} en conexión #{connection_id}",
    )
    db.add(movement)


def _process_composite_tracked_serial_item(
    db: Session,
    item: WorkOrderItem,
    product,
    serial_item: SerialItem,
    connection_id: int,
    user_id: int,
    work_order_id: int,
) -> None:
    """Consume fracción de una unidad trazable compuesta (ej: bobina)."""
    origin_warehouse_id = serial_item.warehouse_id
    if not origin_warehouse_id:
        raise CompletionError(
            f"Serial {item.serial_number} no tiene warehouse origen para registrar consumo"
        )

    current_remaining = serial_item.remaining_quantity
    if current_remaining is None:
        current_remaining = product.unit_size

    if current_remaining is None or current_remaining <= 0:
        raise CompletionError(
            f"Serial {item.serial_number} no tiene saldo disponible para consumo"
        )

    # Snapshot para reversa exacta desde la bitácora (P2).
    item.previous_serial_status = (
        serial_item.status.value if serial_item.status else None
    )
    item.previous_warehouse_id = origin_warehouse_id
    item.previous_remaining_quantity = current_remaining

    consume_qty = float(item.quantity)
    if consume_qty <= 0:
        raise CompletionError("La cantidad consumida debe ser mayor a 0")
    if consume_qty > current_remaining + _FLOAT_EPSILON:
        raise CompletionError(
            f"Consumo inválido para {item.serial_number}: disponible {current_remaining}, requerido {consume_qty}"
        )

    # Redondear a 6 decimales para no dejar residuales de float (ej. 1e-16) que
    # harían que una unidad agotada siga apareciendo como "0 disponibles" en stock.
    quantity_after = round(current_remaining - consume_qty, 6)
    serial_item.remaining_quantity = quantity_after

    # Si se agota la unidad trazable, se marca como instalada/consumida y se mueve a virtual.
    if quantity_after <= _FLOAT_EPSILON:
        serial_item.remaining_quantity = 0.0
        virtual_wh_id = _get_virtual_warehouse_id(db)
        if connection_id is not None:
            # La conexión debe existir para poder instalar el serial agotado
            # (FK serial_items.connection_id).
            _ensure_connection_exists(db, connection_id)
            serial_item.status = SerialItemStatus.INSTALLED
            serial_item.connection_id = connection_id
        else:
            # Trabajo interno: la unidad trazable agotada se consume sin conexión.
            serial_item.status = SerialItemStatus.CONSUMED
            serial_item.connection_id = None
        serial_item.warehouse_id = virtual_wh_id
        serial_item.ticket_related_id = item.work_order_id

    consumption_log = ConsumptionLog(
        tracked_unit_id=serial_item.id,
        work_order_id=work_order_id,
        quantity_consumed=consume_qty,
        quantity_before=current_remaining,
        quantity_after=quantity_after,
        user_id=user_id,
        warehouse_id=origin_warehouse_id,
        notes=item.notes,
    )
    db.add(consumption_log)

    movement_notes = (
        f"Consumo fraccionado: {product.name} SN:{item.serial_number} "
        f"consumido {consume_qty} {product.unit_measure or 'base'} "
        f"(saldo {quantity_after})"
    )
    if connection_id is not None:
        movement_notes += f" en conexión #{connection_id}"

    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=origin_warehouse_id,
        to_warehouse_id=None,
        quantity=consume_qty,
        serial_item_id=serial_item.id,
        movement_type=MovementType.CONSUMPTION,
        reference=f"OT #{work_order_id}",
        user_id=user_id,
        notes=movement_notes,
    )
    db.add(movement)


def _get_technician_warehouse_id(db: Session, user_id: int) -> Optional[int]:
    """
    Obtiene el warehouse MOBILE del técnico.
    Busca primero por team → vehicle → warehouse, luego por user_id directo.
    """
    from src.models.coordination import Team, TeamMember
    from src.models.fleet import Vehicle

    # Buscar por team
    team_member = (
        db.query(TeamMember)
        .filter(TeamMember.user_id == user_id)
        .first()
    )
    if team_member:
        team = db.query(Team).filter(Team.id == team_member.team_id).first()
        if team and team.vehicle_id:
            vehicle = db.query(Vehicle).filter(Vehicle.id == team.vehicle_id).first()
            if vehicle and vehicle.warehouse_id:
                return vehicle.warehouse_id

    # Fallback: warehouse con type=MOBILE asociado al user
    from src.models.inventory import Warehouse, WarehouseType
    warehouse = (
        db.query(Warehouse)
        .filter(
            Warehouse.user_id == user_id,
            Warehouse.type == WarehouseType.MOBILE,
        )
        .first()
    )
    if warehouse:
        return warehouse.id

    return None


def _get_work_order_warehouse_id(
    db: Session, work_order: WorkOrder, user_id: int
) -> Optional[int]:
    """
    Resuelve el warehouse MOBILE de la cuadrilla asignada a la OT.

    Prioriza el team_id de la OT (consistente con el frontend, que carga el
    stock desde el vehículo de la cuadrilla), luego el técnico asignado y por
    último el usuario que ejecuta el cierre. Evita descontar del depósito
    equivocado cuando un coordinador/admin cierra la OT en nombre del técnico.
    """
    from src.models.coordination import Team, TeamMember
    from src.models.fleet import Vehicle

    team_id = work_order.team_id
    if not team_id and work_order.technician_id:
        member = (
            db.query(TeamMember)
            .filter(TeamMember.user_id == work_order.technician_id)
            .first()
        )
        if member:
            team_id = member.team_id

    if team_id:
        team = db.query(Team).filter(Team.id == team_id).first()
        if team and team.vehicle_id:
            vehicle = db.query(Vehicle).filter(Vehicle.id == team.vehicle_id).first()
            if vehicle and vehicle.warehouse_id:
                return vehicle.warehouse_id

    # Fallback: warehouse MOBILE del usuario que ejecuta el cierre (comportamiento previo)
    return _get_technician_warehouse_id(db, user_id)


def _get_virtual_warehouse_id(db: Session) -> int:
    """
    Obtiene el ID del warehouse VIRTUAL para equipos instalados en cliente.

    Este warehouse es un depósito virtual que representa equipos instalados
    en conexiones de clientes (no están físicamente en ningún depósito real).
    Se usa como warehouse_id en SerialItem cuando status=INSTALLED.
    """
    from src.models.inventory import Warehouse, WarehouseType
    warehouse = (
        db.query(Warehouse)
        .filter(Warehouse.type == WarehouseType.VIRTUAL)
        .first()
    )
    if not warehouse:
        raise CompletionError(
            "No se encontró un warehouse VIRTUAL. "
            "Debe existir un depósito de tipo VIRTUAL para registrar equipos instalados en cliente."
        )
    return warehouse.id


# ============================================================
# Reversa de materiales post-cierre (P2 — corrección real)
# ============================================================

def reverse_material_item(
    db: Session,
    item: WorkOrderItem,
    user_id: int,
    reference_suffix: str = "",
) -> None:
    """
    Revierte el efecto de inventario de un WorkOrderItem ya procesado en el
    cierre, devolviendo el estado pre-cierre usando el snapshot guardado.

    Es el "camino de vuelta exacto": el serial vuelve al móvil (o a su estado
    previo), el stock BULK se reacredita y la unidad trazable recupera su saldo.
    No elimina la fila WorkOrderItem; esa decisión queda en el llamador.
    """
    from src.models.inventory import Product

    product = db.get(Product, item.product_id)
    if not product:
        raise CompletionError(f"Producto ID {item.product_id} no encontrado en catálogo")

    if product.type == "SERIALIZED":
        _reverse_serialized_item(db, item, product, user_id, reference_suffix)
    elif product.type == "BULK" and product.is_composite and item.serial_number:
        _reverse_composite_tracked_item(db, item, product, user_id, reference_suffix)
    elif product.type == "BULK":
        _reverse_bulk_item(db, item, product, user_id, reference_suffix)
    else:
        raise CompletionError(
            f"No se puede revertir el producto {product.name} (tipo {product.type})"
        )


def _resolve_reversal_warehouse(db: Session, item: WorkOrderItem, user_id: int) -> int:
    """Depósito al que debe devolverse el material revertido."""
    warehouse_id = item.previous_warehouse_id or item.warehouse_id
    if not warehouse_id:
        warehouse_id = _get_technician_warehouse_id(db, user_id)
    if not warehouse_id:
        raise CompletionError(
            f"No se pudo determinar el depósito de origen para revertir el item #{item.id}"
        )
    return warehouse_id


def _coerce_serial_status(value: Optional[str]) -> SerialItemStatus:
    """Convierte el snapshot de estado a SerialItemStatus (fallback IN_VEHICLE)."""
    if value:
        try:
            return SerialItemStatus(value)
        except ValueError:
            pass
    return SerialItemStatus.IN_VEHICLE


def _reverse_bulk_item(
    db: Session,
    item: WorkOrderItem,
    product,
    user_id: int,
    reference_suffix: str = "",
) -> None:
    """Reacredita el stock BULK descontado en el cierre."""
    warehouse_id = _resolve_reversal_warehouse(db, item, user_id)

    quantity_to_restore = item.quantity
    if product.is_composite:
        if not product.unit_size or product.unit_size <= 0:
            raise CompletionError(
                f"El producto compuesto {product.name} no tiene unit_size válido"
            )
        quantity_to_restore = round(item.quantity / product.unit_size, 6)

    stock_entry = (
        db.query(StockBulk)
        .filter(
            StockBulk.product_id == item.product_id,
            StockBulk.warehouse_id == warehouse_id,
        )
        .first()
    )
    if not stock_entry:
        stock_entry = StockBulk(
            product_id=item.product_id,
            warehouse_id=warehouse_id,
            quantity=0.0,
        )
        db.add(stock_entry)
        db.flush()

    stock_entry.quantity = round(stock_entry.quantity + quantity_to_restore, 6)

    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=None,
        to_warehouse_id=warehouse_id,
        quantity=quantity_to_restore,
        movement_type=MovementType.RECOVERY,
        reference=f"Corrección OT #{item.work_order_id}{reference_suffix}",
        user_id=user_id,
        notes=f"Reversa bitácora: {product.name} x{quantity_to_restore}",
    )
    db.add(movement)


def _reverse_serialized_item(
    db: Session,
    item: WorkOrderItem,
    product,
    user_id: int,
    reference_suffix: str = "",
) -> None:
    """Devuelve un SerialItem a su estado pre-cierre y retira el ConnectionAsset."""
    if not item.serial_number:
        raise CompletionError(f"Item serializado #{item.id} ({product.name}) no tiene número de serie")

    serial_item = (
        db.query(SerialItem)
        .filter(SerialItem.serial_number == item.serial_number)
        .first()
    )
    if not serial_item:
        raise CompletionError(f"Serial {item.serial_number} no encontrado en inventario")

    warehouse_id = _resolve_reversal_warehouse(db, item, user_id)

    serial_item.status = _coerce_serial_status(item.previous_serial_status)
    serial_item.warehouse_id = warehouse_id
    serial_item.connection_id = None
    serial_item.ticket_related_id = None

    # Marcar el ConnectionAsset generado en el cierre como REMOVED.
    asset = (
        db.query(ConnectionAsset)
        .filter(
            ConnectionAsset.serial_item_id == serial_item.id,
            ConnectionAsset.status == ConnectionAssetStatus.INSTALLED.value,
        )
        .order_by(ConnectionAsset.installed_at.desc())
        .first()
    )
    if asset:
        asset.status = ConnectionAssetStatus.REMOVED.value
        asset.removed_at = datetime.now(timezone.utc)
        asset.removed_by_wo_id = item.work_order_id
        asset.notes = (
            (asset.notes + " | " if asset.notes else "")
            + "Retirado por corrección de bitácora"
        )

    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=None,
        to_warehouse_id=warehouse_id,
        serial_item_id=serial_item.id,
        movement_type=MovementType.RECOVERY,
        reference=f"Corrección OT #{item.work_order_id}{reference_suffix}",
        user_id=user_id,
        notes=f"Reversa bitácora: {product.name} SN:{item.serial_number}",
    )
    db.add(movement)


def _reverse_composite_tracked_item(
    db: Session,
    item: WorkOrderItem,
    product,
    user_id: int,
    reference_suffix: str = "",
) -> None:
    """Restaura el saldo de una unidad trazable compuesta (ej: bobina de drop)."""
    if not item.serial_number:
        raise CompletionError(
            f"Item compuesto trazable #{item.id} ({product.name}) no tiene número de serie"
        )

    serial_item = (
        db.query(SerialItem)
        .filter(SerialItem.serial_number == item.serial_number)
        .first()
    )
    if not serial_item:
        raise CompletionError(f"Serial {item.serial_number} no encontrado en inventario")

    consume_qty = float(item.quantity)
    current_remaining = serial_item.remaining_quantity

    prev_remaining = item.previous_remaining_quantity
    if prev_remaining is None:
        prev_remaining = (current_remaining or 0.0) + consume_qty
    prev_remaining = round(float(prev_remaining), 6)

    serial_item.remaining_quantity = prev_remaining

    # Si la unidad se había agotado (INSTALLED/VIRTUAL), devolverla a su estado previo.
    if serial_item.status == SerialItemStatus.INSTALLED:
        warehouse_id = _resolve_reversal_warehouse(db, item, user_id)
        serial_item.status = _coerce_serial_status(item.previous_serial_status)
        serial_item.warehouse_id = warehouse_id
        serial_item.connection_id = None
        serial_item.ticket_related_id = None

    origin_warehouse_id = item.previous_warehouse_id or serial_item.warehouse_id

    # Log inverso: cantidad negativa para que las sumas históricas sigan cuadrando.
    reversal_log = ConsumptionLog(
        tracked_unit_id=serial_item.id,
        work_order_id=item.work_order_id,
        quantity_consumed=-consume_qty,
        quantity_before=(current_remaining or 0.0),
        quantity_after=prev_remaining,
        user_id=user_id,
        warehouse_id=origin_warehouse_id,
        notes="Reversa bitácora",
    )
    db.add(reversal_log)

    movement = StockMovement(
        product_id=item.product_id,
        from_warehouse_id=None,
        to_warehouse_id=origin_warehouse_id,
        quantity=consume_qty,
        serial_item_id=serial_item.id,
        movement_type=MovementType.RECOVERY,
        reference=f"Corrección OT #{item.work_order_id}{reference_suffix}",
        user_id=user_id,
        notes=(
            f"Reversa bitácora: {product.name} SN:{item.serial_number} "
            f"devuelto {consume_qty} {product.unit_measure or 'base'}"
        ),
    )
    db.add(movement)
