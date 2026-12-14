"""
Inventory Router - API endpoints para gestión de inventario operativo
Soporta almacenes móviles (camionetas) y seguimiento de seriales.
"""
from typing import List, Optional
from datetime import datetime
import logging
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import select, and_, or_, func, text, exists

from src.database import get_db
from src.core.security import require_permission
from src.models.inventory import (
    Warehouse, Product, ProductCategory, ProductGroup, ProductSpec,
    StockBulk, SerialItem, StockMovement, PurchaseScanSession,
    WarehouseType, ProductType, MovementType, SerialItemStatus,
    ConnectionAsset, ConnectionAssetStatus
)
from src.models.user import User
from src.models.coordination import Team, TeamMember
from src.models.fleet import Vehicle
from src.schemas.inventory import (
    WarehouseCreate, WarehouseUpdate, WarehouseResponse,
    ProductCreate, ProductUpdate, ProductResponse,
    ProductCategoryResponse,
    ProductGroupCreate, ProductGroupUpdate, ProductGroupResponse,
    ProductSpecUpdate, ProductSpecResponse,
    SerialItemCreate, SerialItemUpdate, SerialItemResponse,
    SerialItemReconcileRequest, StockBulkReconcileRequest,
    DiscrepancyItem,
    StockMovementResponse, WarehouseStockResponse, StockItemDetail,
    StockTransferRequest, StockTransferResponse,
    StockAdjustmentRequest, StockAdjustmentResponse,
    StockAlertItem,
    ProductAnalyticsItem,
    ProductSearchItem,
    AvailableStockItem,
    ScanCodeRequest, ScanCodeResponse,
    ScanSerialRequest, ScanSerialResponse,
    ScanSessionResponse, ScanSessionConfirmResponse,
)
from src.schemas.fleet import VehicleSummary
from src.utils.audit import log_create, log_update, log_delete, get_entity_dict
from src.barcode_reader.normalization import normalize_scanned_code
from src.services.barcode_generator_service import BarcodeGeneratorService

router = APIRouter(tags=["inventory"])
logger = logging.getLogger("uvicorn.error")


# ============================================
# HELPER FUNCTIONS
# ============================================

def _get_user_id_from_request() -> int:
    """
    Helper para obtener user_id desde request state.
    En producción, debe leer desde JWT/session.
    """
    # TODO: Implementar extracción de user_id desde JWT
    return 2  # Usuario admin por defecto (ID 2 en DB actual)


def _safe_user_name(user: Optional[User]) -> Optional[str]:
    """Helper para obtener nombre de usuario de forma segura."""
    if user is None:
        return None
    return user.full_name or user.username


def _product_to_response(product: Product) -> ProductResponse:
    """
    Convierte un Product ORM a ProductResponse incluyendo
    group_name (desde relación group) y specs (desde relación spec).
    """
    product_dict = product.__dict__.copy()
    product_dict["group_name"] = product.group.name if product.group else None
    product_dict["specs"] = product.spec.specs if product.spec else None
    return ProductResponse(**product_dict)


def _exclude_vehicle(d: dict) -> dict:
    """Excluir 'vehicle' del __dict__ del modelo ORM para evitar
    TypeError por duplicado con el kwarg explícito vehicle=..."""
    return {k: v for k, v in d.items() if k != 'vehicle'}


def _warehouse_team_name(warehouse) -> Optional[str]:
    """Cuadrilla del vehículo móvil asociado (si existe). Dinámica y nullable."""
    vehicle = getattr(warehouse, "vehicle", None)
    if vehicle is None:
        return None
    team = getattr(vehicle, "team", None)
    return team.name if team else None


def _technician_warehouse_ids(db: Session, user_id: int) -> list[int]:
    """IDs de warehouse MOBILE asignados a un técnico.

    La relación canónica de asignación es:
        User → TeamMember → Team → Vehicle → Warehouse (MOBILE).

    El campo `Warehouse.user_id` quedó deprecated (hoy todos están NULL), por lo
    que filtrar solo por él rompía la vista del técnico (no le mostraba su móvil).
    Se mantiene como fallback por compatibilidad.
    """
    ids: set[int] = set()

    # 1) team → vehicle → warehouse
    rows = (
        db.query(Vehicle.warehouse_id)
        .join(Team, Team.vehicle_id == Vehicle.id)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .filter(TeamMember.user_id == user_id)
        .filter(Vehicle.warehouse_id.is_not(None))
        .all()
    )
    ids.update(int(r[0]) for r in rows if r[0] is not None)

    # 2) fallback directo (deprecated)
    direct = (
        db.query(Warehouse.id)
        .filter(Warehouse.user_id == user_id, Warehouse.type == WarehouseType.MOBILE)
        .all()
    )
    ids.update(int(r[0]) for r in direct if r[0] is not None)

    return list(ids)


# ============================================
# STOCK ALERTS ENDPOINT (OPTIMIZADO — Una sola query)
# ============================================

@router.get("/stock/alerts", response_model=List[StockAlertItem])
def get_stock_alerts(
    db: Session = Depends(get_db)
):
    """
    **Endpoint optimizado** para alertas de stock mínimo.
    
    En lugar de que el frontend haga N×M consultas (productos × warehouses),
    esta única query agrega stock BULK y cuenta seriales por producto,
    comparando contra min_stock_alert.

    Para productos compuestos, el stock y el mínimo ya deben estar
    normalizados a unidades compuestas (bobinas/blisters/cajas).
    
    **Retorna:** Lista de productos cuyo stock total es menor a su mínimo configurado.
    """
    # Agregados independientes (subqueries) para evitar el "join fanout":
    # un LEFT JOIN directo products → stock_bulk → serial_items multiplica las
    # filas cuando un producto tiene ambas fuentes de stock, inflando SUM/COUNT.
    #
    # Regla de negocio: la alerta valida el stock que QUEDA EN LOS DEPÓSITOS
    # (CENTRAL / AUXILIAR / VIRTUAL). Lo que está en almacenes MOBILE (móviles)
    # ya salió del depósito y no debe enmascarar un faltante real de reposición.
    bulk_agg = (
        select(
            StockBulk.product_id.label("product_id"),
            func.coalesce(func.sum(StockBulk.quantity), 0).label("bulk_qty"),
        )
        .join(Warehouse, StockBulk.warehouse_id == Warehouse.id)
        .where(StockBulk.quantity > 0)
        .where(Warehouse.type != WarehouseType.MOBILE)
        .group_by(StockBulk.product_id)
        .subquery()
    )

    serial_agg = (
        select(
            SerialItem.product_id.label("product_id"),
            func.count(SerialItem.id).label("serial_count"),
        )
        .join(Warehouse, SerialItem.warehouse_id == Warehouse.id)
        .where(SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE]))
        .where(Warehouse.type != WarehouseType.MOBILE)
        .group_by(SerialItem.product_id)
        .subquery()
    )

    stmt = (
        select(
            Product.id,
            Product.name,
            Product.sku,
            Product.type,
            Product.category,
            Product.min_stock_alert,
            func.coalesce(bulk_agg.c.bulk_qty, 0).label("total_bulk"),
            func.coalesce(serial_agg.c.serial_count, 0).label("total_serialized"),
        )
        .outerjoin(bulk_agg, bulk_agg.c.product_id == Product.id)
        .outerjoin(serial_agg, serial_agg.c.product_id == Product.id)
        .where(
            func.coalesce(bulk_agg.c.bulk_qty, 0) +
            func.coalesce(serial_agg.c.serial_count, 0) < Product.min_stock_alert
        )
        .order_by(Product.name)
    )
    
    results = db.execute(stmt).all()
    
    alerts = []
    for row in results:
        total_stock = float(row.total_bulk or 0) + float(row.total_serialized or 0)
        alerts.append(StockAlertItem(
            product_id=row.id,
            product_name=row.name,
            product_sku=row.sku,
            product_type=row.type,
            category=row.category,
            total_stock=total_stock,
            min_stock_alert=row.min_stock_alert,
            deficit=float(row.min_stock_alert) - total_stock
        ))
    
    return alerts


# ============================================
# WAREHOUSES ENDPOINTS
# ============================================

@router.get("/warehouses", response_model=List[WarehouseResponse])
def list_warehouses(
    warehouse_type: Optional[WarehouseType] = Query(None, description="Filtrar por tipo de warehouse"),
    user_id: Optional[int] = Query(None, description="Filtrar por técnico asignado (solo para MOBILE)"),
    db: Session = Depends(get_db)
):
    """
    Listar warehouses con filtros opcionales.
    
    - **warehouse_type**: Filtrar por CENTRAL, MOBILE o VIRTUAL
    - **user_id**: Filtrar por técnico asignado (útil para listar camionetas de un técnico)
    """
    stmt = select(Warehouse).options(
        joinedload(Warehouse.user),
        joinedload(Warehouse.vehicle),
    )
    
    if warehouse_type:
        stmt = stmt.where(Warehouse.type == warehouse_type)
    
    if user_id:
        # Resolver por team → vehicle → warehouse (la relación real de asignación),
        # no por el campo deprecado Warehouse.user_id (hoy NULL en toda la tabla).
        warehouse_ids = _technician_warehouse_ids(db, user_id)
        if not warehouse_ids:
            return []
        stmt = stmt.where(Warehouse.id.in_(warehouse_ids))
    
    stmt = stmt.order_by(Warehouse.type, Warehouse.name)
    warehouses = db.execute(stmt).scalars().all()
    
    return [
        WarehouseResponse(
            **_exclude_vehicle(warehouse.__dict__),
            user_name=_safe_user_name(warehouse.user),
            vehicle=VehicleSummary.model_validate(warehouse.vehicle) if warehouse.vehicle else None,
            team_name=_warehouse_team_name(warehouse),
        )
        for warehouse in warehouses
    ]


@router.post("/warehouses", response_model=WarehouseResponse, status_code=status.HTTP_201_CREATED)
def create_warehouse(
    payload: WarehouseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("inventory.edit")),
):
    """
    Crear un nuevo warehouse.
    
    - Si es tipo **MOBILE**, debe especificar `user_id` (técnico asignado).
    - Si es tipo **CENTRAL** o **VIRTUAL**, `user_id` debe ser null.
    """
    # FASE 6: MOBILE warehouses deben crearse exclusivamente desde el módulo Flota
    # (create_vehicle en fleet.py → _create_mobile_warehouse)
    if payload.type == WarehouseType.MOBILE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Los almacenes MOBILE deben crearse desde el módulo Flota"
        )
    
    # Validar: CENTRAL/AUXILIAR/VIRTUAL no deben tener user_id
    if payload.type in [WarehouseType.CENTRAL, WarehouseType.AUXILIAR, WarehouseType.VIRTUAL] and payload.user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Warehouses tipo {payload.type.value} no pueden tener user_id asignado"
        )
    
    # Validar que user_id existe
    if payload.user_id:
        user = db.get(User, payload.user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Usuario con id {payload.user_id} no encontrado"
            )
    
    warehouse = Warehouse(**payload.model_dump())
    db.add(warehouse)
    db.commit()
    db.refresh(warehouse)
    return WarehouseResponse(
        **_exclude_vehicle(warehouse.__dict__),
        user_name=_safe_user_name(warehouse.user),
        vehicle=VehicleSummary.model_validate(warehouse.vehicle) if warehouse.vehicle else None,
        team_name=_warehouse_team_name(warehouse),
    )


@router.put("/warehouses/{warehouse_id}", response_model=WarehouseResponse)
def update_warehouse(
    warehouse_id: int,
    payload: WarehouseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("inventory.edit")),
):
    """
    Actualizar un warehouse existente.
    
    Permite modificar:
    - Nombre del warehouse
    - Tipo (con validaciones)
    - Usuario asignado (solo para MOBILE)
    
    **Validaciones:**
    - Si cambia a MOBILE, requiere user_id
    - Si cambia a CENTRAL/VIRTUAL, user_id debe ser null
    """
    warehouse = db.get(Warehouse, warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse con id {warehouse_id} no encontrado"
        )
    
    # 🔒 AUDIT LOG: Capturar valores antiguos ANTES del update
    old_values = {
        "name": warehouse.name,
        "type": warehouse.type.value,
        "user_id": warehouse.user_id
    }
    
    # Obtener datos del payload (solo campos que vienen en el request)
    update_data = payload.model_dump(exclude_unset=True)
    
    # Determinar tipo final (si se está cambiando o mantener actual)
    final_type = update_data.get('type', warehouse.type)
    final_user_id = update_data.get('user_id', warehouse.user_id)
    
    # Validar: MOBILE requiere user_id
    if final_type == WarehouseType.MOBILE and final_user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Warehouses tipo MOBILE requieren user_id (técnico asignado)"
        )
    
    # Validar: CENTRAL/AUXILIAR/VIRTUAL no deben tener user_id
    if final_type in [WarehouseType.CENTRAL, WarehouseType.AUXILIAR, WarehouseType.VIRTUAL] and final_user_id is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Warehouses tipo {final_type.value} no pueden tener user_id asignado"
        )
    
    # Validar que user_id existe si se especifica
    if 'user_id' in update_data and update_data['user_id'] is not None:
        user = db.get(User, update_data['user_id'])
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Usuario con id {update_data['user_id']} no encontrado"
            )
    
    # Aplicar actualizaciones
    for field, value in update_data.items():
        setattr(warehouse, field, value)
    
    db.commit()
    db.refresh(warehouse)
    db.refresh(warehouse, attribute_names=["user"])
    
    # 🔒 AUDIT LOG: Registrar actualización de warehouse
    try:
        new_values = {
            "name": warehouse.name,
            "type": warehouse.type.value,
            "user_id": warehouse.user_id
        }
        log_update(
            db=db,
            user_id=_get_user_id_from_request(),
            entity_name="warehouses",
            entity_id=warehouse.id,
            old_values=old_values,
            new_values=new_values
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar actualización de warehouse {warehouse.id}: {audit_error}")
    
    return WarehouseResponse(
        **_exclude_vehicle(warehouse.__dict__),
        user_name=_safe_user_name(warehouse.user),
        vehicle=VehicleSummary.model_validate(warehouse.vehicle) if warehouse.vehicle else None,
        team_name=_warehouse_team_name(warehouse),
    )


@router.delete("/warehouses/{warehouse_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_warehouse(
    warehouse_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("inventory.edit")),
):
    """
    Eliminar un warehouse.
    
    **VALIDACIONES CRÍTICAS:**
    - No se puede eliminar si tiene stock bulk (quantity > 0)
    - No se puede eliminar si tiene serial items asignados
    - No se puede eliminar si tiene movimientos registrados
    
    **Retorna:**
    - 204 No Content si se elimina exitosamente
    - 404 si el warehouse no existe
    - 409 Conflict si tiene datos asociados
    """
    warehouse = db.get(Warehouse, warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse con id {warehouse_id} no encontrado"
        )
    
    # Validación 1: Verificar stock bulk (SELECT COUNT optimizado)
    bulk_count = db.execute(
        select(func.count()).select_from(StockBulk).where(
            and_(
                StockBulk.warehouse_id == warehouse_id,
                StockBulk.quantity > 0
            )
        )
    ).scalar()
    
    if bulk_count and bulk_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El almacén tiene {bulk_count} producto(s) con stock BULK. Transfiera o ajuste el stock antes de eliminar."
        )
    
    # Validación 2: Verificar serial items (SELECT COUNT optimizado)
    serial_count = db.execute(
        select(func.count()).select_from(SerialItem).where(
            and_(
                SerialItem.warehouse_id == warehouse_id,
                SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE])
            )
        )
    ).scalar()
    
    if serial_count and serial_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El almacén tiene {serial_count} item(s) serializados activos. Transfiera o dé de baja los items antes de eliminar."
        )
    
    # Validación 3: Verificar movimientos (origen o destino) (SELECT COUNT optimizado)
    movements_count = db.execute(
        select(func.count()).select_from(StockMovement).where(
            or_(
                StockMovement.from_warehouse_id == warehouse_id,
                StockMovement.to_warehouse_id == warehouse_id
            )
        )
    ).scalar()
    
    if movements_count and movements_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El almacén tiene {movements_count} movimiento(s) registrado(s) en el historial. No se puede eliminar un almacén con historial de auditoría."
        )
    
    # 🔒 AUDIT LOG: Capturar valores ANTES del delete
    old_values = {
        "name": warehouse.name,
        "type": warehouse.type.value,
        "user_id": warehouse.user_id
    }
    
    # Si pasa todas las validaciones, proceder a eliminar
    db.delete(warehouse)
    
    # 🔒 AUDIT LOG: Registrar eliminación de warehouse
    try:
        log_delete(
            db=db,
            user_id=_get_user_id_from_request(),
            entity_name="warehouses",
            entity_id=warehouse_id,
            old_values=old_values,
            commit=False  # Ya estamos en una transacción
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar eliminación de warehouse {warehouse_id}: {audit_error}")
    
    db.commit()
    
    # No return (204 No Content)


@router.get("/warehouses/{warehouse_id}/stock", response_model=WarehouseStockResponse)
def get_warehouse_stock(
    warehouse_id: int,
    db: Session = Depends(get_db)
):
    """
    Obtener stock completo de un warehouse.
    
    Devuelve lista unificada:
    - **BULK**: Muestra cantidad
    - **SERIALIZED**: Muestra conteo y lista de seriales disponibles

    Para productos compuestos, quantity ya representa unidades compuestas
    (bobinas/blisters/cajas). El frontend no debe inferir metros aquí.
    """
    warehouse = db.get(Warehouse, warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse con id {warehouse_id} no encontrado"
        )
    
    # Obtener stock bulk
    bulk_stmt = (
        select(StockBulk)
        .options(joinedload(StockBulk.product))
        .where(StockBulk.warehouse_id == warehouse_id)
        .where(StockBulk.quantity > 0)
    )
    bulk_items = db.execute(bulk_stmt).scalars().all()
    
    # Obtener serial items
    serial_stmt = (
        select(SerialItem)
        .options(joinedload(SerialItem.product))
        .where(SerialItem.warehouse_id == warehouse_id)
        .where(SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE]))
        # Excluir unidades trazables agotadas (remaining_quantity = 0) que por
        # un bug de float quedaron en estado NEW/IN_VEHICLE: no deben mostrarse
        # como "0 disponibles".
        .where(or_(SerialItem.remaining_quantity.is_(None), SerialItem.remaining_quantity > 0))
    )
    serial_items = db.execute(serial_stmt).scalars().all()
    
    # Agrupar seriales por producto y construir mapa de datos de producto
    serials_by_product = {}
    product_orm_map: dict = {}  # product_id → Product ORM (para leer atributos)
    for item in serial_items:
        if item.product_id not in serials_by_product:
            serials_by_product[item.product_id] = []
        if item.product_id not in product_orm_map and item.product:
            product_orm_map[item.product_id] = item.product
        serials_by_product[item.product_id].append(
            SerialItemResponse(
                **{k: v for k, v in item.__dict__.items() if not k.startswith('_')},
                product_name=item.product.name,
                product_sku=item.product.sku,
                warehouse_name=warehouse.name
            )
        )
    
    # Construir respuesta unificada
    items = []
    
    def _category_to_name(category_value):
        if category_value is None:
            return None
        if isinstance(category_value, str):
            return category_value
        return getattr(category_value, "name", str(category_value))

    # Agregar items BULK
    for bulk in bulk_items:
        cat_name = _category_to_name(bulk.product.category)
        items.append(
            StockItemDetail(
                product_id=bulk.product.id,
                product_name=bulk.product.name,
                product_sku=bulk.product.sku,
                product_type=bulk.product.type,
                category=cat_name,
                is_composite=bulk.product.is_composite,
                unit_size=float(bulk.product.unit_size) if bulk.product.unit_size is not None else None,
                unit_measure=bulk.product.unit_measure,
                composite_unit_label=bulk.product.composite_unit_label,
                display_unit=(bulk.product.composite_unit_label or "u.") if bulk.product.is_composite else "u.",
                quantity=bulk.quantity,
                serial_items=None,
                serial_count=None
            )
        )
    
    # Agregar items SERIALIZED — incluir atributos compuestos del producto
    for product_id, serials in serials_by_product.items():
        prod_orm = product_orm_map.get(product_id)
        cat_name = _category_to_name(prod_orm.category) if prod_orm else None
        is_comp = prod_orm.is_composite if prod_orm else False
        unit_sz = float(prod_orm.unit_size) if (prod_orm and prod_orm.unit_size is not None) else None
        unit_ms = prod_orm.unit_measure if prod_orm else None
        comp_lbl = prod_orm.composite_unit_label if prod_orm else None
        # Para compuestos: display_unit = unidad base (metros)
        disp_unit = (unit_ms or comp_lbl or "u.") if is_comp else "u."

        items.append(
            StockItemDetail(
                product_id=product_id,
                product_name=serials[0].product_name,
                product_sku=serials[0].product_sku,
                product_type=ProductType.SERIALIZED,
                category=cat_name,
                is_composite=is_comp,
                unit_size=unit_sz,
                unit_measure=unit_ms,
                composite_unit_label=comp_lbl,
                display_unit=disp_unit,
                quantity=None,
                serial_items=serials,
                serial_count=len(serials)
            )
        )
    
    return WarehouseStockResponse(
        warehouse_id=warehouse.id,
        warehouse_name=warehouse.name,
        warehouse_type=warehouse.type,
        user_id=warehouse.user_id,
        vehicle=VehicleSummary.model_validate(warehouse.vehicle) if warehouse.vehicle else None,
        team_name=_warehouse_team_name(warehouse),
        items=items
    )


# ============================================
# PRODUCTS ENDPOINTS
# ============================================

@router.get("/products", response_model=List[ProductResponse])
def list_products(
    type: Optional[ProductType] = Query(None, description="Filtrar por tipo (BULK o SERIALIZED)"),
    category: Optional[str] = Query(None, description="Filtrar por categoría"),
    search: Optional[str] = Query(None, description="Buscar por nombre o SKU"),
    group_id: Optional[int] = Query(None, description="Filtrar por grupo de producto"),
    db: Session = Depends(get_db)
):
    """
    Listar productos con filtros opcionales (Server-Side Filtering).
    
    **Parámetros Query:**
    - type: BULK o SERIALIZED (opcional)
    - category: Categoría del producto (opcional)
    - search: Buscar en nombre o SKU (opcional)
    - group_id: Filtrar por grupo de producto (opcional)
    """
    stmt = select(Product).options(
        joinedload(Product.group),
        joinedload(Product.spec)
    )
    
    if type:
        stmt = stmt.where(Product.type == type)
    
    if category:
        stmt = stmt.where(Product.category == category)
    
    if group_id:
        stmt = stmt.where(Product.group_id == group_id)
    
    if search:
        search_pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                Product.name.ilike(search_pattern),
                Product.sku.ilike(search_pattern)
            )
        )
    
    stmt = stmt.order_by(Product.category, Product.name)
    products = db.execute(stmt).scalars().unique().all()
    
    return [_product_to_response(p) for p in products]


@router.get("/products/search", response_model=List[ProductSearchItem])
def search_products(
    q: str = Query(..., min_length=2, description="Texto: nombre, grupo, SN o SKU"),
    warehouse_id: Optional[int] = Query(None, description="Depósito para calcular disponibilidad"),
    type: Optional[ProductType] = Query(None, description="Filtrar por tipo"),
    limit: int = Query(15, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """
    Búsqueda liviana de productos para pickers/combo.

    Matchea `q` contra nombre, grupo, número de serie (SN) y SKU.
    Si se pasa `warehouse_id`, devuelve la disponibilidad en ese depósito
    (bulk + seriales NEW/IN_VEHICLE). Pensado para flujos CENTRAL/AUXILIAR.
    """
    pattern = f"%{q.strip()}%"

    id_stmt = (
        select(Product.id)
        .outerjoin(ProductGroup, Product.group_id == ProductGroup.id)
        .outerjoin(SerialItem, SerialItem.product_id == Product.id)
        .where(
            or_(
                Product.name.ilike(pattern),
                Product.sku.ilike(pattern),
                ProductGroup.name.ilike(pattern),
                SerialItem.serial_number.ilike(pattern),
            )
        )
        .distinct()
    )
    if type is not None:
        id_stmt = id_stmt.where(Product.type == type)

    ids = [row[0] for row in db.execute(id_stmt.limit(limit)).all()]
    if not ids:
        return []

    products = db.execute(
        select(Product).where(Product.id.in_(ids)).order_by(Product.name)
    ).scalars().all()

    available_bulk: dict[int, float] = {}
    available_serial: dict[int, int] = {}
    if warehouse_id:
        for pid, qty in db.execute(
            select(StockBulk.product_id, func.sum(StockBulk.quantity))
            .where(StockBulk.warehouse_id == warehouse_id, StockBulk.product_id.in_(ids))
            .group_by(StockBulk.product_id)
        ).all():
            available_bulk[int(pid)] = float(qty or 0)
        for pid, cnt in db.execute(
            select(SerialItem.product_id, func.count(SerialItem.id))
            .where(
                SerialItem.warehouse_id == warehouse_id,
                SerialItem.product_id.in_(ids),
                SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE]),
            )
            .group_by(SerialItem.product_id)
        ).all():
            available_serial[int(pid)] = int(cnt or 0)

    rep_serial: dict[int, str] = {}
    for pid, sn in db.execute(
        select(SerialItem.product_id, SerialItem.serial_number)
        .where(SerialItem.product_id.in_(ids))
        .order_by(SerialItem.id)
    ).all():
        rep_serial.setdefault(int(pid), sn)

    result: List[ProductSearchItem] = []
    for p in products:
        pid = p.id
        avail = None
        if warehouse_id:
            avail = available_bulk.get(pid, 0.0) + float(available_serial.get(pid, 0))
        sn = rep_serial.get(pid)
        result.append(
            ProductSearchItem(
                id=p.id,
                name=p.name,
                sku=p.sku,
                type=p.type,
                is_composite=p.is_composite,
                category=p.category,
                group_id=p.group_id,
                group_name=p.group.name if p.group else None,
                unit_measure=p.unit_measure,
                composite_unit_label=p.composite_unit_label,
                unit_size=p.unit_size,
                available_in_warehouse=avail,
                barcode_label=sn or p.sku,
                has_serial=sn is not None,
            )
        )

    return result


@router.get("/stock/available-search", response_model=List[AvailableStockItem])
def search_available_stock(
    q: str = Query(..., min_length=2, description="Texto: SN, nombre de producto, grupo o SKU"),
    warehouse_id: int = Query(..., description="Depósito donde buscar disponibilidad (CENTRAL/AUXILIAR)"),
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """
    Búsqueda de unidades disponibles en un depósito para pickers.

    Devuelve **unidades individuales**: seriales disponibles (SERIALIZED y compuestos
    trazables) y productos BULK con stock. Pensado para que el operador seleccione el
    item puntual a cargar (mismo concepto que el combo de materiales de las OT).
    """
    pattern = f"%{q.strip()}%"

    serial_rows = db.execute(
        select(SerialItem)
        .join(Product, SerialItem.product_id == Product.id)
        .outerjoin(ProductGroup, Product.group_id == ProductGroup.id)
        .options(joinedload(SerialItem.product), joinedload(SerialItem.warehouse))
        .where(
            SerialItem.warehouse_id == warehouse_id,
            SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE]),
            or_(
                SerialItem.serial_number.ilike(pattern),
                Product.name.ilike(pattern),
                Product.sku.ilike(pattern),
                ProductGroup.name.ilike(pattern),
            ),
        )
        .order_by(Product.name, SerialItem.serial_number)
        .limit(limit)
    ).scalars().all()

    items: List[AvailableStockItem] = []
    for s in serial_rows:
        p = s.product
        items.append(
            AvailableStockItem(
                kind="serial",
                serial_item_id=s.id,
                serial_number=s.serial_number,
                product_id=s.product_id,
                product_name=p.name if p else "",
                product_sku=p.sku if p else None,
                product_type=p.type.value if p else None,
                group_name=p.group.name if p and p.group else None,
                category=p.category if p else None,
                status=s.status.value,
                unit_measure=p.unit_measure if p else None,
                composite_unit_label=p.composite_unit_label if p else None,
                unit_size=p.unit_size if p else None,
                is_composite=bool(p and p.is_composite),
                remaining_quantity=s.remaining_quantity,
            )
        )

    if len(items) < limit:
        remaining = limit - len(items)
        bulk_rows = db.execute(
            select(StockBulk, Product)
            .join(Product, StockBulk.product_id == Product.id)
            .outerjoin(ProductGroup, Product.group_id == ProductGroup.id)
            .where(
                StockBulk.warehouse_id == warehouse_id,
                StockBulk.quantity > 0,
                Product.is_composite.is_(False),
                or_(
                    Product.name.ilike(pattern),
                    Product.sku.ilike(pattern),
                    ProductGroup.name.ilike(pattern),
                ),
            )
            .order_by(Product.name)
            .limit(remaining)
        ).all()

        for stock, product in bulk_rows:
            items.append(
                AvailableStockItem(
                    kind="bulk",
                    product_id=product.id,
                    product_name=product.name,
                    product_sku=product.sku,
                    product_type=product.type.value,
                    group_name=product.group.name if product.group else None,
                    category=product.category,
                    unit_measure=product.unit_measure,
                    available_quantity=float(stock.quantity),
                )
            )

    return items


@router.get("/products/{product_id}/detail")
def get_product_detail(product_id: int, db: Session = Depends(get_db)):
    """
    Detalle completo de un producto para el Product Explorer:
    info general, stock agregado, seriales y historial de movimientos.
    """
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {product_id} no encontrado",
        )

    bulk_total = db.execute(
        select(func.coalesce(func.sum(StockBulk.quantity), 0.0)).where(
            StockBulk.product_id == product_id
        )
    ).scalar() or 0.0

    serial_rows = db.execute(
        select(SerialItem.status, func.count(SerialItem.id))
        .where(SerialItem.product_id == product_id)
        .group_by(SerialItem.status)
    ).all()
    serial_summary = {
        (row[0].value if hasattr(row[0], "value") else str(row[0])): int(row[1] or 0)
        for row in serial_rows
    }

    serials = db.execute(
        select(SerialItem)
        .options(joinedload(SerialItem.warehouse))
        .where(SerialItem.product_id == product_id)
        .order_by(SerialItem.id.desc())
        .limit(200)
    ).scalars().all()

    movements = db.execute(
        select(StockMovement)
        .options(
            joinedload(StockMovement.from_warehouse),
            joinedload(StockMovement.to_warehouse),
            joinedload(StockMovement.serial_item),
            joinedload(StockMovement.user),
        )
        .where(StockMovement.product_id == product_id)
        .order_by(StockMovement.date.desc())
        .limit(50)
    ).scalars().all()

    purchase_date = db.execute(
        select(func.min(StockMovement.date)).where(
            StockMovement.product_id == product_id,
            StockMovement.movement_type == MovementType.PURCHASE,
        )
    ).scalar()

    return {
        "product": {
            "id": product.id,
            "name": product.name,
            "sku": product.sku,
            "type": product.type.value,
            "category": product.category,
            "group_id": product.group_id,
            "group_name": product.group.name if product.group else None,
            "is_composite": product.is_composite,
            "unit_size": product.unit_size,
            "unit_measure": product.unit_measure,
            "composite_unit_label": product.composite_unit_label,
            "min_stock_alert": product.min_stock_alert,
            "description": product.description,
            "barcode_prefix": product.barcode_prefix,
            "specs": product.spec.specs if product.spec else None,
            "created_at": product.created_at,
        },
        "bulk_in_stock": float(bulk_total),
        "serial_summary": serial_summary,
        "purchase_date": purchase_date,
        "serial_items": [
            {
                "id": s.id,
                "serial_number": s.serial_number,
                "status": s.status.value,
                "warehouse_id": s.warehouse_id,
                "warehouse_name": s.warehouse.name if s.warehouse else None,
                "connection_id": s.connection_id,
                "initial_quantity": s.initial_quantity,
                "remaining_quantity": s.remaining_quantity,
                "created_at": s.created_at,
            }
            for s in serials
        ],
        "movements": [
            {
                "id": m.id,
                "date": m.date,
                "movement_type": m.movement_type.value,
                "from_warehouse_name": m.from_warehouse.name if m.from_warehouse else None,
                "to_warehouse_name": m.to_warehouse.name if m.to_warehouse else None,
                "quantity": m.quantity,
                "serial_number": m.serial_item.serial_number if m.serial_item else None,
                "reference": m.reference,
                "user_name": _safe_user_name(m.user),
            }
            for m in movements
        ],
    }


# ============================================
# PRODUCT ANALYTICS ENDPOINT (Product Explorer)
# ============================================

_ANALYTICS_FLOW_CONDITIONS = {
    "in_stock": "(bulk_in_stock > 0 OR serial_new > 0 OR serial_in_vehicle > 0)",
    "consumed": "total_consumed > 0",
    "purchased": "total_purchased > 0",
    "transferred": "total_transferred > 0",
    "installed": "serial_installed > 0",
    "defective": "serial_defective > 0",
    "damaged": "serial_damaged > 0",
    "decommissioned": "serial_decommissioned > 0",
    "sold": "(serial_sold > 0 OR total_sold > 0)",
}

_ANALYTICS_ORDER_COLUMNS = {
    "name": "name",
    "sku": "sku",
    "type": "type",
    "category": "category",
    "group_name": "group_name",
    "bulk_in_stock": "bulk_in_stock",
    "serial_total": "serial_total",
    "serial_installed": "serial_installed",
    "serial_defective": "serial_defective",
    "serial_sold": "serial_sold",
    "total_purchased": "total_purchased",
    "total_consumed": "total_consumed",
    "total_transferred": "total_transferred",
    "total_sold": "total_sold",
}


@router.get("/products/analytics", response_model=List[ProductAnalyticsItem])
def list_products_analytics(
    search: Optional[str] = Query(None, description="Buscar por nombre o SKU"),
    type: Optional[ProductType] = Query(None, description="BULK o SERIALIZED"),
    group_id: Optional[int] = Query(None, description="Filtrar por grupo de producto"),
    category: Optional[str] = Query(None, description="Filtrar por categoría"),
    warehouse_id: Optional[int] = Query(None, description="Stock en un almacén puntual"),
    flow: Optional[str] = Query(
        None,
        description="Estado de flujo: in_stock|consumed|purchased|transferred|installed|defective|damaged|decommissioned|sold",
    ),
    below_min_stock: Optional[bool] = Query(None, description="Solo productos bajo alerta de mínimo"),
    order_by: str = Query("name", description="Columna de orden"),
    order_dir: str = Query("asc", description="asc | desc"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """
    Analítica de productos para el Product Explorer.

    Devuelve por producto métricas agregadas de stock y flujo en UNA sola query
    (sin N+1): stock bulk, seriales por estado, y acumulados de compra/consumo/
    transferencia/recupero/ajuste. Admite filtros y orden.
    """
    params: dict = {"limit": limit, "offset": offset}

    product_where: list[str] = []
    if search:
        product_where.append("(p.name ILIKE :search OR p.sku ILIKE :search)")
        params["search"] = f"%{search}%"
    if type:
        product_where.append("p.type = :ptype")
        params["ptype"] = type.value
    if group_id:
        product_where.append("p.group_id = :group_id")
        params["group_id"] = group_id
    if category:
        product_where.append("p.category = :category")
        params["category"] = category

    bulk_where = ""
    serial_where = ""
    if warehouse_id:
        # bulk_where va como AND porque el subquery de bulk ya trae un WHERE
        # (filtro de tipo de depósito).
        bulk_where = "AND sb.warehouse_id = :wid"
        serial_where = "WHERE si.warehouse_id = :wid"
        params["wid"] = warehouse_id

    where_sql = f"WHERE {' AND '.join(product_where)}" if product_where else ""

    agg_sql = f"""
        SELECT
            p.id,
            p.name,
            p.sku,
            p.type,
            p.category,
            p.group_id,
            g.name AS group_name,
            p.unit_measure,
            p.is_composite,
            p.min_stock_alert,
            COALESCE(b.bulk_qty, 0) AS bulk_in_stock,
            COALESCE(s.serial_new, 0) AS serial_new,
            COALESCE(s.serial_in_vehicle, 0) AS serial_in_vehicle,
            COALESCE(s.serial_installed, 0) AS serial_installed,
            COALESCE(s.serial_defective, 0) AS serial_defective,
            COALESCE(s.serial_damaged, 0) AS serial_damaged,
            COALESCE(s.serial_decommissioned, 0) AS serial_decommissioned,
            COALESCE(s.serial_sold, 0) AS serial_sold,
            COALESCE(s.serial_total, 0) AS serial_total,
            COALESCE(m.total_purchased, 0) AS total_purchased,
            COALESCE(m.total_consumed, 0) AS total_consumed,
            COALESCE(m.total_transferred, 0) AS total_transferred,
            COALESCE(m.total_recovered, 0) AS total_recovered,
            COALESCE(m.total_adjusted, 0) AS total_adjusted,
            (COALESCE(b.bulk_qty, 0) + COALESCE(s.serial_new, 0)) < p.min_stock_alert AS below_min_stock
        FROM products p
        LEFT JOIN product_groups g ON g.id = p.group_id
        LEFT JOIN (
            SELECT sb.product_id, SUM(sb.quantity) AS bulk_qty
            FROM stock_bulk sb
            JOIN warehouses w ON w.id = sb.warehouse_id
            WHERE w.type != 'MOBILE'
            {bulk_where}
            GROUP BY sb.product_id
        ) b ON b.product_id = p.id
        LEFT JOIN (
            SELECT si.product_id,
                COUNT(*) FILTER (WHERE si.status = 'NEW' AND w.type != 'MOBILE') AS serial_new,
                COUNT(*) FILTER (WHERE si.status = 'IN_VEHICLE') AS serial_in_vehicle,
                COUNT(*) FILTER (WHERE si.status = 'INSTALLED') AS serial_installed,
                COUNT(*) FILTER (WHERE si.status = 'DEFECTIVE') AS serial_defective,
                COUNT(*) FILTER (WHERE si.status = 'DAMAGED') AS serial_damaged,
                COUNT(*) FILTER (WHERE si.status = 'DECOMMISSIONED') AS serial_decommissioned,
                COUNT(*) FILTER (WHERE si.status = 'SOLD') AS serial_sold,
                COUNT(*) AS serial_total
            FROM serial_items si
            JOIN warehouses w ON w.id = si.warehouse_id
            {serial_where}
            GROUP BY si.product_id
        ) s ON s.product_id = p.id
        LEFT JOIN (
            SELECT product_id,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'PURCHASE'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'PURCHASE'), 0) AS total_purchased,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'CONSUMPTION'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'CONSUMPTION'), 0) AS total_consumed,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'TRANSFER'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'TRANSFER'), 0) AS total_transferred,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'RECOVERY'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'RECOVERY'), 0) AS total_recovered,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'ADJUSTMENT'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'ADJUSTMENT'), 0) AS total_adjusted,
                COALESCE(SUM(quantity) FILTER (WHERE movement_type = 'SALE'), 0)
                    + COALESCE(COUNT(serial_item_id) FILTER (WHERE movement_type = 'SALE'), 0) AS total_sold
            FROM stock_movements
            GROUP BY product_id
        ) m ON m.product_id = p.id
        {where_sql}
    """

    outer_where: list[str] = []
    if flow and flow in _ANALYTICS_FLOW_CONDITIONS:
        outer_where.append(_ANALYTICS_FLOW_CONDITIONS[flow])
    if below_min_stock is True:
        outer_where.append("below_min_stock = true")

    order_col = _ANALYTICS_ORDER_COLUMNS.get(order_by, "name")
    order_dir_sql = "DESC" if (order_dir or "asc").lower() == "desc" else "ASC"

    sql = f"""
        SELECT * FROM (
            {agg_sql}
        ) agg
        {"WHERE " + " AND ".join(outer_where) if outer_where else ""}
        ORDER BY {order_col} {order_dir_sql}
        LIMIT :limit OFFSET :offset
    """

    rows = db.execute(text(sql), params).fetchall()
    return [ProductAnalyticsItem(**dict(row._mapping)) for row in rows]


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db)
):
    """
    Crear un nuevo producto en el catálogo.
    
    El SKU debe ser único en todo el sistema.
    """
    # Validar SKU único
    existing = db.execute(
        select(Product).where(Product.sku == payload.sku)
    ).scalar_one_or_none()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Producto con SKU '{payload.sku}' ya existe"
        )
    
    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    
    # 🔒 AUDIT LOG: Registrar creación de producto
    try:
        log_create(
            db=db,
            user_id=_get_user_id_from_request(),
            entity_name="products",
            entity_id=product.id,
            new_values=get_entity_dict(product)
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar creación de producto {product.id}: {audit_error}")
    
    # Recargar con relaciones para la respuesta
    product = db.execute(
        select(Product).options(joinedload(Product.group), joinedload(Product.spec))
        .where(Product.id == product.id)
    ).scalar_one()
    
    return _product_to_response(product)


# ============================================
# PRODUCT CATEGORY ENDPOINTS
# ============================================


@router.get("/product-categories", response_model=List[ProductCategoryResponse])
def list_product_categories(
    active_only: bool = Query(True, description="Solo categorías activas"),
    db: Session = Depends(get_db)
):
    """
    Listar categorías de productos desde la tabla product_categories.
    Los valores se siembran en migración: Cableado, Equipos, Accesorios, Herramientas.
    """
    try:
        stmt = select(ProductCategory)
        if active_only:
            stmt = stmt.where(ProductCategory.is_active == True)
        stmt = stmt.order_by(ProductCategory.name)
        result = db.execute(stmt).scalars().all()
        return [ProductCategoryResponse.model_validate(cat) for cat in result]
    except Exception as e:
        logger.error(f"Error al listar categorías de productos: {e}")
        raise HTTPException(status_code=500, detail="Error al obtener categorías de productos")


# ============================================
# PRODUCT ENDPOINTS (continuación)
# ============================================


@router.put("/products/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db)
):
    """
    Actualizar un producto existente.
    
    **Campos editables:**
    - name, sku (validar unicidad si cambia), category, description, min_stock_alert
    
    **CRÍTICO - type es INMUTABLE:**
    - No se puede cambiar ProductType una vez creado
    - Si el request intenta cambiarlo, se ignora
    - El tipo es permanente para garantizar integridad de datos
    """
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {product_id} no encontrado"
        )
    
    # Capturar valores anteriores para auditoría
    old_values = get_entity_dict(product)
    
    # Obtener datos del payload (solo campos que vienen en el request)
    update_data = payload.model_dump(exclude_unset=True)
    
    # CRÍTICO: Prevenir cambio de type
    if 'type' in update_data:
        del update_data['type']  # Ignorar type si viene en el request
    
    # Validar SKU único si se está cambiando
    if 'sku' in update_data and update_data['sku'] != product.sku:
        existing = db.execute(
            select(Product).where(Product.sku == update_data['sku'])
        ).scalar_one_or_none()
        
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Producto con SKU '{update_data['sku']}' ya existe"
            )
    
    # Aplicar actualizaciones
    for field, value in update_data.items():
        setattr(product, field, value)
    
    db.commit()
    db.refresh(product)
    
    # 🔒 AUDIT LOG: Registrar actualización de producto
    try:
        log_update(
            db=db,
            user_id=_get_user_id_from_request(),
            entity_name="products",
            entity_id=product.id,
            old_values=old_values,
            new_values=get_entity_dict(product)
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar actualización de producto {product.id}: {audit_error}")
    
    # Recargar con relaciones para la respuesta
    product = db.execute(
        select(Product).options(joinedload(Product.group), joinedload(Product.spec))
        .where(Product.id == product.id)
    ).scalar_one()
    return _product_to_response(product)


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: int,
    db: Session = Depends(get_db)
):
    """
    Eliminar un producto del catálogo.
    
    **VALIDACIONES CRÍTICAS:**
    - No se puede eliminar si tiene stock actual (stock_bulk.quantity > 0 O serial_items activos)
    - No se puede eliminar si tiene movimientos históricos en stock_movements
    
    La razón: Mantener integridad de auditoría y trazabilidad.
    
    **Retorna:**
    - 204 No Content si se elimina exitosamente
    - 404 si el producto no existe
    - 409 Conflict si tiene datos asociados
    """
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {product_id} no encontrado"
        )
    
    # Validación 1: Verificar stock bulk (SELECT COUNT optimizado)
    bulk_count = db.execute(
        select(func.count()).select_from(StockBulk).where(
            and_(
                StockBulk.product_id == product_id,
                StockBulk.quantity > 0
            )
        )
    ).scalar()
    
    if bulk_count and bulk_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El producto tiene stock BULK disponible en {bulk_count} almacén(es). Transfiera o consume el stock antes de eliminar."
        )
    
    # Validación 2: Verificar serial items activos (SELECT COUNT optimizado)
    serial_count = db.execute(
        select(func.count()).select_from(SerialItem).where(
            and_(
                SerialItem.product_id == product_id,
                SerialItem.status.in_([SerialItemStatus.NEW, SerialItemStatus.IN_VEHICLE])
            )
        )
    ).scalar()
    
    if serial_count and serial_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El producto tiene {serial_count} item(s) serializados activos. Transfiera o dé de baja los items antes de eliminar."
        )
    
    # Validación 3: Verificar movimientos históricos (SELECT COUNT optimizado)
    movements_count = db.execute(
        select(func.count()).select_from(StockMovement).where(
            StockMovement.product_id == product_id
        )
    ).scalar()
    
    if movements_count and movements_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar: El producto tiene {movements_count} movimiento(s) registrado(s) en el historial. No se pueden eliminar productos con historial de auditoría."
        )
    
    # Capturar valores anteriores para auditoría
    old_values = get_entity_dict(product)
    product_id_for_audit = product.id
    
    # Si pasa todas las validaciones, proceder a eliminar
    db.delete(product)
    db.commit()
    
    # 🔒 AUDIT LOG: Registrar eliminación de producto
    try:
        log_delete(
            db=db,
            user_id=_get_user_id_from_request(),
            entity_name="products",
            entity_id=product_id_for_audit,
            old_values=old_values
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar eliminación de producto {product_id_for_audit}: {audit_error}")
    
    # No return (204 No Content)


# ============================================
# SERIAL ITEMS ENDPOINTS
# ============================================

@router.post("/serial-items", response_model=SerialItemResponse, status_code=status.HTTP_201_CREATED)
def create_serial_item(
    payload: SerialItemCreate,
    db: Session = Depends(get_db)
):
    """
    Registrar un nuevo item con serial único.
    
    El serial_number debe ser único en todo el sistema.
    Crea automáticamente un movimiento de tipo PURCHASE.
    """
    # Validar que producto existe y es SERIALIZED
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {payload.product_id} no encontrado"
        )
    
    if product.type != ProductType.SERIALIZED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Producto '{product.sku}' no es tipo SERIALIZED"
        )
    
    # Validar serial único
    existing = db.execute(
        select(SerialItem).where(SerialItem.serial_number == payload.serial_number)
    ).scalar_one_or_none()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Serial '{payload.serial_number}' ya está registrado"
        )
    
    # Validar warehouse existe
    warehouse = db.get(Warehouse, payload.warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse con id {payload.warehouse_id} no encontrado"
        )
    
    # Crear serial item
    serial_item = SerialItem(**payload.model_dump())
    db.add(serial_item)
    db.flush()
    
    # Crear movimiento de PURCHASE
    user_id = _get_user_id_from_request()
    movement = StockMovement(
        product_id=product.id,
        from_warehouse_id=None,  # Compra no tiene origen
        to_warehouse_id=warehouse.id,
        quantity=None,
        serial_item_id=serial_item.id,
        movement_type=MovementType.PURCHASE,
        reference=f"Alta de serial {payload.serial_number}",
        user_id=user_id
    )
    db.add(movement)
    
    db.commit()
    db.refresh(serial_item)
    db.refresh(serial_item, attribute_names=["product", "warehouse"])
    
    return SerialItemResponse(
        **serial_item.__dict__,
        product_name=serial_item.product.name,
        product_sku=serial_item.product.sku,
        warehouse_name=serial_item.warehouse.name
    )


@router.get("/serial-items/search", response_model=SerialItemResponse)
def search_serial_item(
    serial_number: str = Query(..., min_length=1, description="Serial a buscar"),
    db: Session = Depends(get_db),
):
    """Buscar un SerialItem por su número de serie (para reconciliación)."""
    serial_item = (
        db.query(SerialItem)
        .filter(SerialItem.serial_number == serial_number.strip())
        .first()
    )
    if not serial_item:
        raise HTTPException(status_code=404, detail="Serial no encontrado")

    return SerialItemResponse(
        **serial_item.__dict__,
        product_name=serial_item.product.name if serial_item.product else None,
        product_sku=serial_item.product.sku if serial_item.product else None,
        warehouse_name=serial_item.warehouse.name if serial_item.warehouse else None,
    )


@router.post("/serial-items/{serial_item_id}/reconcile", response_model=SerialItemResponse)
def reconcile_serial_item(
    serial_item_id: int,
    payload: SerialItemReconcileRequest,
    db: Session = Depends(get_db),
):
    """Reconciliar un SerialItem (status/warehouse/connection) con motivo obligatorio."""
    serial_item = db.get(SerialItem, serial_item_id)
    if not serial_item:
        raise HTTPException(status_code=404, detail="Serial item no encontrado")

    if not (payload.status or payload.warehouse_id or payload.connection_id or payload.clear_connection):
        raise HTTPException(
            status_code=400,
            detail="Indicá al menos un cambio (status, warehouse o connection)",
        )

    user_id = _get_user_id_from_request()
    previous_status = serial_item.status
    previous_warehouse_id = serial_item.warehouse_id
    previous_connection_id = serial_item.connection_id

    if payload.status is not None:
        serial_item.status = payload.status
    if payload.warehouse_id is not None:
        warehouse = db.get(Warehouse, payload.warehouse_id)
        if not warehouse:
            raise HTTPException(
                status_code=404,
                detail=f"Warehouse {payload.warehouse_id} no encontrado",
            )
        serial_item.warehouse_id = payload.warehouse_id
    if payload.clear_connection:
        serial_item.connection_id = None
    elif payload.connection_id is not None:
        serial_item.connection_id = payload.connection_id

    movement = StockMovement(
        product_id=serial_item.product_id,
        from_warehouse_id=previous_warehouse_id,
        to_warehouse_id=(
            serial_item.warehouse_id
            if serial_item.warehouse_id != previous_warehouse_id
            else None
        ),
        quantity=None,
        serial_item_id=serial_item.id,
        movement_type=MovementType.ADJUSTMENT,
        reference=payload.reference or f"Reconciliación serial {serial_item.serial_number}",
        notes=payload.motive,
        user_id=user_id,
    )
    db.add(movement)

    db.commit()
    db.refresh(serial_item, attribute_names=["product", "warehouse"])

    try:
        log_update(
            db=db,
            user_id=user_id,
            entity_name="serial_items",
            entity_id=serial_item.id,
            old_values={
                "status": previous_status.value if hasattr(previous_status, "value") else str(previous_status),
                "warehouse_id": previous_warehouse_id,
                "connection_id": previous_connection_id,
            },
            new_values={
                "status": serial_item.status.value if hasattr(serial_item.status, "value") else str(serial_item.status),
                "warehouse_id": serial_item.warehouse_id,
                "connection_id": serial_item.connection_id,
                "motive": payload.motive,
            },
        )
    except Exception as audit_error:
        logger.error(f"Error al auditar reconciliación de serial {serial_item.id}: {audit_error}")

    return SerialItemResponse(
        **serial_item.__dict__,
        product_name=serial_item.product.name if serial_item.product else None,
        product_sku=serial_item.product.sku if serial_item.product else None,
        warehouse_name=serial_item.warehouse.name if serial_item.warehouse else None,
    )


# ============================================
# STOCK TRANSFER ENDPOINT (CRÍTICO)
# ============================================

@router.post("/transfer", response_model=StockTransferResponse)
def transfer_stock(
    payload: StockTransferRequest,
    db: Session = Depends(get_db)
):
    """
    **Endpoint crítico:** Transferir stock entre warehouses.
    
    Lógica:
    1. Valida que producto, origen y destino existan
    2. Valida stock suficiente en origen
    3. Para **BULK**: ajusta cantidades en StockBulk
    4. Para **SERIALIZED**: actualiza warehouse_id en SerialItem
    5. Registra movimientos en StockMovement
    
    **Validaciones:**
    - Producto BULK requiere `quantity` (no `serial_item_ids`)
    - Producto SERIALIZED requiere `serial_item_ids` (no `quantity`)
    """
    user_id = _get_user_id_from_request()
    
    # Validar producto existe
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {payload.product_id} no encontrado"
        )
    
    # Validar warehouses existen
    from_warehouse = db.get(Warehouse, payload.from_warehouse_id)
    if not from_warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse origen con id {payload.from_warehouse_id} no encontrado"
        )
    
    to_warehouse = db.get(Warehouse, payload.to_warehouse_id)
    if not to_warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse destino con id {payload.to_warehouse_id} no encontrado"
        )
    
    # Validar que origen != destino
    if payload.from_warehouse_id == payload.to_warehouse_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Warehouse origen y destino no pueden ser el mismo"
        )
    
    movements_created = []

    has_quantity = payload.quantity is not None and payload.quantity > 0
    has_serials = bool(payload.serial_item_ids)

    if has_quantity and has_serials:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No se puede combinar 'quantity' con 'serial_item_ids'",
        )

    # CASO 1: transferencia por seriales.
    # Aplica a SERIALIZED y a BULK compuesto (unidades trazables), que se
    # trackean como SerialItem y se transfieren enteros (bobina/blister).
    if has_serials:
        for serial_id in payload.serial_item_ids:
            serial_item = db.get(SerialItem, serial_id)

            if not serial_item:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Serial item con id {serial_id} no encontrado"
                )

            if serial_item.product_id != payload.product_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Serial {serial_item.serial_number} no pertenece al producto especificado"
                )

            if serial_item.warehouse_id != payload.from_warehouse_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Serial {serial_item.serial_number} no está en warehouse origen"
                )

            serial_item.warehouse_id = payload.to_warehouse_id

            movement = StockMovement(
                product_id=product.id,
                from_warehouse_id=payload.from_warehouse_id,
                to_warehouse_id=payload.to_warehouse_id,
                quantity=None,
                serial_item_id=serial_item.id,
                movement_type=MovementType.TRANSFER,
                reference=payload.reference or f"Transferencia serial {serial_item.serial_number}",
                user_id=user_id,
                notes=payload.notes
            )
            db.add(movement)
            db.flush()
            movements_created.append(movement.id)

    # CASO 2: transferencia por cantidad (solo BULK no compuesto).
    elif has_quantity:
        if product.type != ProductType.BULK:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Solo productos BULK se transfieren por 'quantity'"
            )

        # Validar stock suficiente en origen
        origin_stock = db.execute(
            select(StockBulk).where(
                and_(
                    StockBulk.warehouse_id == payload.from_warehouse_id,
                    StockBulk.product_id == payload.product_id
                )
            )
        ).scalar_one_or_none()

        if not origin_stock or origin_stock.quantity < payload.quantity:
            available = origin_stock.quantity if origin_stock else 0
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Stock insuficiente en warehouse origen. Disponible: {available}, Solicitado: {payload.quantity}"
            )

        # Reducir stock en origen
        origin_stock.quantity -= payload.quantity

        # Aumentar stock en destino (crear si no existe)
        dest_stock = db.execute(
            select(StockBulk).where(
                and_(
                    StockBulk.warehouse_id == payload.to_warehouse_id,
                    StockBulk.product_id == payload.product_id
                )
            )
        ).scalar_one_or_none()

        if dest_stock:
            dest_stock.quantity += payload.quantity
        else:
            dest_stock = StockBulk(
                warehouse_id=payload.to_warehouse_id,
                product_id=payload.product_id,
                quantity=payload.quantity
            )
            db.add(dest_stock)

        movement = StockMovement(
            product_id=product.id,
            from_warehouse_id=payload.from_warehouse_id,
            to_warehouse_id=payload.to_warehouse_id,
            quantity=payload.quantity,
            serial_item_id=None,
            movement_type=MovementType.TRANSFER,
            reference=payload.reference or f"Transferencia de {from_warehouse.name} a {to_warehouse.name}",
            user_id=user_id,
            notes=payload.notes
        )
        db.add(movement)
        db.flush()
        movements_created.append(movement.id)

    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Debés indicar 'quantity' (BULK) o 'serial_item_ids' (seriales) para transferir"
        )
    
    db.commit()
    
    # 🔒 AUDIT LOG: Registrar transferencia de stock
    try:
        log_create(
            db=db,
            user_id=user_id,
            entity_name="stock_transfers",
            entity_id=movements_created[0] if movements_created else None,
            new_values={
                "product_id": payload.product_id,
                "from_warehouse_id": payload.from_warehouse_id,
                "to_warehouse_id": payload.to_warehouse_id,
                "quantity": payload.quantity,
                "serial_item_ids": payload.serial_item_ids,
                "movements_created": movements_created,
                "reference": payload.reference
            }
        )
    except Exception as audit_error:
        logger.error(f"❌ [AUDIT] Error al registrar transferencia de stock: {audit_error}")
    
    return StockTransferResponse(
        success=True,
        movements_created=movements_created,
        message=f"Transferencia exitosa: {len(movements_created)} movimiento(s) registrado(s)"
    )


# ============================================
# STOCK MOVEMENTS (AUDITORÍA)
# ============================================

@router.get("/movements", response_model=List[StockMovementResponse])
def list_stock_movements(
    product_id: Optional[int] = Query(None, description="Filtrar por producto"),
    warehouse_id: Optional[int] = Query(None, description="Filtrar por warehouse (origen o destino)"),
    movement_type: Optional[List[MovementType]] = Query(None, description="Filtrar por tipo(s) de movimiento (separar por coma)"),
    start_date: Optional[datetime] = Query(None, description="Fecha mínima del movimiento (inclusive)"),
    end_date: Optional[datetime] = Query(None, description="Fecha máxima del movimiento (inclusive)"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db)
):
    """
    Listar movimientos de stock (auditoría) con filtros opcionales.
    Ordenado por fecha descendente (más recientes primero).
    """
    stmt = (
        select(StockMovement)
        .options(
            joinedload(StockMovement.product),
            joinedload(StockMovement.from_warehouse),
            joinedload(StockMovement.to_warehouse),
            joinedload(StockMovement.serial_item),
            joinedload(StockMovement.user)
        )
    )
    
    if product_id:
        stmt = stmt.where(StockMovement.product_id == product_id)
    
    if warehouse_id:
        stmt = stmt.where(
            or_(
                StockMovement.from_warehouse_id == warehouse_id,
                StockMovement.to_warehouse_id == warehouse_id
            )
        )
    
    if movement_type:
        stmt = stmt.where(StockMovement.movement_type.in_(movement_type))
    
    if start_date:
        stmt = stmt.where(StockMovement.date >= start_date)
    
    if end_date:
        stmt = stmt.where(StockMovement.date <= end_date)
    
    stmt = stmt.order_by(StockMovement.date.desc()).offset(offset).limit(limit)
    movements = db.execute(stmt).scalars().all()
    
    return [
        StockMovementResponse(
            **m.__dict__,
            user_name=_safe_user_name(m.user),
            product_name=m.product.name if m.product else None,
            product_sku=m.product.sku if m.product else None,
            from_warehouse_name=m.from_warehouse.name if m.from_warehouse else None,
            to_warehouse_name=m.to_warehouse.name if m.to_warehouse else None,
            serial_number=m.serial_item.serial_number if m.serial_item else None
        )
        for m in movements
    ]


# ============================================
# STOCK ADJUSTMENT ENDPOINT
# ============================================

@router.post("/adjustments", response_model=StockAdjustmentResponse)
def create_stock_adjustment(
    payload: StockAdjustmentRequest,
    db: Session = Depends(get_db)
):
    """
    **Endpoint para ajustes de inventario** (compras, ingresos, correcciones).
    
    Permite ingresar stock BULK a un warehouse específico.
    Para productos compuestos, `quantity` debe venir en unidades compuestas
    (bobinas/blisters/cajas), no en metros ni unidades base.
    
    **Casos de uso:**
    - Compra de materiales (MovementType.PURCHASE)
    - Ajustes de inventario (MovementType.ADJUSTMENT)
    - Correcciones de stock
    
    **Validaciones:**
    - Producto debe existir y ser tipo BULK
    - Warehouse debe existir
    - Cantidad debe ser > 0
    
        **Comportamiento:**
        - Flujo normal: si stock_bulk existe para ese warehouse+producto → suma cantidad
        - Flujo normal: si NO existe → crea nuevo registro
        - Si `generate_barcodes=true` y el producto es compuesto:
            genera unidades trazables (SerialItem) sin incrementar stock_bulk
        - Siempre crea movimientos en stock_movements para auditoría
    """
    user_id = _get_user_id_from_request()
    
    # Validar que el producto existe y es BULK
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Producto con id {payload.product_id} no encontrado"
        )
    
    if product.type != ProductType.BULK:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"El producto '{product.sku}' no es tipo BULK. Los ajustes solo aplican a productos BULK."
        )
    
    # Validar que el warehouse existe
    warehouse = db.get(Warehouse, payload.warehouse_id)
    if not warehouse:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Warehouse con id {payload.warehouse_id} no encontrado"
        )
    
    # Validar movement_type (solo PURCHASE o ADJUSTMENT)
    if payload.movement_type not in [MovementType.PURCHASE, MovementType.ADJUSTMENT]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se permiten movement_type PURCHASE o ADJUSTMENT para ajustes de stock"
        )
    
    # Flujo de serialización propia para compuestos (Tracked Units).
    # Regla: TODO compuesto comprado tiene identidad individual (SerialItem),
    # independientemente de si se imprimen etiquetas en el momento.
    # `generate_barcodes` se conserva por compatibilidad pero ya no decide
    # la creación de identidad.
    if product.is_composite and payload.movement_type == MovementType.PURCHASE:
        if float(payload.quantity).is_integer() is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Para productos compuestos, la cantidad debe ser un entero de unidades"
            )

        count = int(payload.quantity)
        generator = BarcodeGeneratorService()
        try:
            serial_items = generator.generate_batch(
                product_id=product.id,
                count=count,
                warehouse_id=warehouse.id,
                db=db,
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            )

        movement_ids: List[int] = []
        for serial_item in serial_items:
            movement = StockMovement(
                product_id=product.id,
                from_warehouse_id=None,
                to_warehouse_id=warehouse.id,
                quantity=1.0,
                serial_item_id=serial_item.id,
                movement_type=payload.movement_type,
                reference=payload.reference or f"Compra serializada - {payload.movement_type.value}",
                notes=payload.notes,
                user_id=user_id,
            )
            db.add(movement)
            db.flush()
            movement_ids.append(movement.id)

        db.commit()

        return StockAdjustmentResponse(
            success=True,
            movement_id=movement_ids[0] if movement_ids else None,
            stock_bulk_id=None,
            previous_quantity=0.0,
            new_quantity=0.0,
            tracked_units_created=len(serial_items),
            generated_serial_item_ids=[s.id for s in serial_items],
            generated_barcodes=[s.serial_number for s in serial_items],
            message=(
                f"Compra registrada: {len(serial_items)} unidad(es) trazable(s) "
                f"generada(s) para '{product.name}'"
            ),
        )

    # Buscar si ya existe stock_bulk para este warehouse + producto
    existing_stock = db.execute(
        select(StockBulk).where(
            and_(
                StockBulk.warehouse_id == payload.warehouse_id,
                StockBulk.product_id == payload.product_id
            )
        )
    ).scalar_one_or_none()
    
    previous_quantity = 0.0
    
    if existing_stock:
        # Actualizar stock existente
        previous_quantity = existing_stock.quantity
        existing_stock.quantity += payload.quantity
        stock_bulk_id = existing_stock.id
    else:
        # Crear nuevo registro de stock
        new_stock = StockBulk(
            warehouse_id=payload.warehouse_id,
            product_id=payload.product_id,
            quantity=payload.quantity
        )
        db.add(new_stock)
        db.flush()
        stock_bulk_id = new_stock.id
    
    new_quantity = previous_quantity + payload.quantity
    
    # Crear movimiento para auditoría
    movement = StockMovement(
        product_id=payload.product_id,
        from_warehouse_id=None,  # No hay origen en ajustes/compras
        to_warehouse_id=payload.warehouse_id,
        quantity=payload.quantity,
        serial_item_id=None,
        movement_type=payload.movement_type,
        reference=payload.reference or f"Ajuste de stock - {payload.movement_type.value}",
        notes=payload.notes,
        user_id=user_id
    )
    db.add(movement)
    
    db.commit()
    db.refresh(movement)
    
    return StockAdjustmentResponse(
        success=True,
        movement_id=movement.id,
        stock_bulk_id=stock_bulk_id,
        previous_quantity=previous_quantity,
        new_quantity=new_quantity,
        tracked_units_created=0,
        generated_serial_item_ids=[],
        generated_barcodes=[],
        message=f"Stock ajustado exitosamente. {previous_quantity} → {new_quantity} (+{payload.quantity})"
    )


@router.post("/stock-bulk/reconcile", response_model=StockAdjustmentResponse)
def reconcile_stock_bulk(
    payload: StockBulkReconcileRequest,
    db: Session = Depends(get_db),
):
    """Corregir stock BULK con delta con signo y motivo obligatorio (P1)."""
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(status_code=404, detail=f"Producto {payload.product_id} no encontrado")
    if product.type != ProductType.BULK:
        raise HTTPException(
            status_code=400,
            detail=f"El producto '{product.sku}' no es tipo BULK",
        )

    warehouse = db.get(Warehouse, payload.warehouse_id)
    if not warehouse:
        raise HTTPException(status_code=404, detail=f"Warehouse {payload.warehouse_id} no encontrado")

    stock_entry = (
        db.query(StockBulk)
        .filter(
            StockBulk.warehouse_id == payload.warehouse_id,
            StockBulk.product_id == payload.product_id,
        )
        .first()
    )

    previous_quantity = stock_entry.quantity if stock_entry else 0.0
    new_quantity = round(previous_quantity + payload.quantity_delta, 6)
    if new_quantity < 0:
        raise HTTPException(
            status_code=422,
            detail=f"Stock resultante negativo ({new_quantity}). Corrección rechazada.",
        )

    if stock_entry:
        stock_entry.quantity = new_quantity
    else:
        if payload.quantity_delta <= 0:
            raise HTTPException(status_code=422, detail="No existe stock para descontar")
        stock_entry = StockBulk(
            warehouse_id=payload.warehouse_id,
            product_id=payload.product_id,
            quantity=new_quantity,
        )
        db.add(stock_entry)

    user_id = _get_user_id_from_request()
    quantity_abs = abs(payload.quantity_delta)
    movement = StockMovement(
        product_id=payload.product_id,
        from_warehouse_id=payload.warehouse_id if payload.quantity_delta < 0 else None,
        to_warehouse_id=None if payload.quantity_delta < 0 else payload.warehouse_id,
        quantity=quantity_abs,
        serial_item_id=None,
        movement_type=MovementType.ADJUSTMENT,
        reference=payload.reference or f"Reconciliación stock {product.sku}",
        notes=payload.motive,
        user_id=user_id,
    )
    db.add(movement)

    db.commit()
    db.refresh(movement)

    try:
        log_update(
            db=db,
            user_id=user_id,
            entity_name="stock_bulk",
            entity_id=stock_entry.id,
            old_values={"quantity": previous_quantity},
            new_values={"quantity": new_quantity, "motive": payload.motive},
        )
    except Exception as audit_error:
        logger.error(f"Error al auditar corrección de stock bulk: {audit_error}")

    sign = "+" if payload.quantity_delta >= 0 else ""
    return StockAdjustmentResponse(
        success=True,
        movement_id=movement.id,
        stock_bulk_id=stock_entry.id,
        previous_quantity=previous_quantity,
        new_quantity=new_quantity,
        message=f"Stock corregido: {previous_quantity} → {new_quantity} ({sign}{payload.quantity_delta})",
    )


@router.get("/discrepancies", response_model=List[DiscrepancyItem])
def get_inventory_discrepancies(db: Session = Depends(get_db)):
    """Detectar inconsistencias de inventario (P4 - detección temprana)."""
    items: List[DiscrepancyItem] = []

    # 1. Serial con conexión pero sin estado INSTALLED.
    for s in (
        db.query(SerialItem)
        .filter(
            SerialItem.connection_id.isnot(None),
            SerialItem.status != SerialItemStatus.INSTALLED,
        )
        .all()
    ):
        items.append(
            DiscrepancyItem(
                type="serial_with_connection_not_installed",
                severity="warning",
                message=f"Serial {s.serial_number} tiene conexión #{s.connection_id} pero estado {s.status.value}",
                serial_item_id=s.id,
                serial_number=s.serial_number,
                connection_id=s.connection_id,
            )
        )

    # 2. Serial INSTALLED sin ConnectionAsset (huérfano).
    for s in (
        db.query(SerialItem)
        .filter(SerialItem.status == SerialItemStatus.INSTALLED)
        .filter(~exists().where(ConnectionAsset.serial_item_id == SerialItem.id))
        .all()
    ):
        items.append(
            DiscrepancyItem(
                type="installed_serial_without_asset",
                severity="warning",
                message=f"Serial {s.serial_number} está INSTALLED pero no tiene activo registrado",
                serial_item_id=s.id,
                serial_number=s.serial_number,
                connection_id=s.connection_id,
            )
        )

    # 3. ConnectionAsset INSTALLED cuyo serial no está INSTALLED.
    for a in (
        db.query(ConnectionAsset)
        .filter(ConnectionAsset.status == ConnectionAssetStatus.INSTALLED.value)
        .all()
    ):
        si = db.get(SerialItem, a.serial_item_id)
        if si and si.status != SerialItemStatus.INSTALLED:
            items.append(
                DiscrepancyItem(
                    type="asset_installed_serial_mismatch",
                    severity="critical",
                    message=f"Activo {a.serial_number} figura instalado pero el serial está {si.status.value}",
                    serial_item_id=si.id,
                    serial_number=si.serial_number,
                    connection_id=a.connection_id,
                )
            )

    # 4. StockBulk negativo.
    for sb in db.query(StockBulk).filter(StockBulk.quantity < 0).all():
        items.append(
            DiscrepancyItem(
                type="negative_bulk_stock",
                severity="critical",
                message=f"Stock negativo: producto #{sb.product_id} depósito #{sb.warehouse_id} → {sb.quantity}",
                warehouse_id=sb.warehouse_id,
            )
        )

    return items


# ============================================
# PRODUCT GROUP ENDPOINTS
# ============================================


@router.get("/product-groups", response_model=List[ProductGroupResponse])
def list_product_groups(
    active_only: bool = Query(True, description="Solo grupos activos"),
    db: Session = Depends(get_db)
):
    """
    Listar grupos de productos.
    Ej: ONU/ONT, Router Domiciliario, Conectores, Cableado.
    """
    stmt = select(ProductGroup)
    if active_only:
        stmt = stmt.where(ProductGroup.is_active == True)
    stmt = stmt.order_by(ProductGroup.name)
    result = db.execute(stmt).scalars().all()
    return [ProductGroupResponse.model_validate(g) for g in result]


@router.post("/product-groups", response_model=ProductGroupResponse, status_code=status.HTTP_201_CREATED)
def create_product_group(
    payload: ProductGroupCreate,
    db: Session = Depends(get_db)
):
    """Crear un nuevo grupo de productos."""
    existing = db.execute(
        select(ProductGroup).where(ProductGroup.name == payload.name)
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Grupo '{payload.name}' ya existe"
        )
    group = ProductGroup(**payload.model_dump())
    db.add(group)
    db.commit()
    db.refresh(group)
    return ProductGroupResponse.model_validate(group)


@router.put("/product-groups/{group_id}", response_model=ProductGroupResponse)
def update_product_group(
    group_id: int,
    payload: ProductGroupUpdate,
    db: Session = Depends(get_db)
):
    """Actualizar un grupo de productos."""
    group = db.get(ProductGroup, group_id)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grupo no encontrado")
    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(group, field, value)
    db.commit()
    db.refresh(group)
    return ProductGroupResponse.model_validate(group)


@router.delete("/product-groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product_group(
    group_id: int,
    db: Session = Depends(get_db)
):
    """Eliminar un grupo de productos (solo si no tiene productos asociados)."""
    group = db.get(ProductGroup, group_id)
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grupo no encontrado")
    # Verificar si hay productos usando este grupo
    product_count = db.execute(
        select(func.count(Product.id)).where(Product.group_id == group_id)
    ).scalar()
    if product_count and product_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se puede eliminar el grupo: {product_count} producto(s) lo usan"
        )
    db.delete(group)
    db.commit()


# ============================================
# PRODUCT SPEC ENDPOINTS
# ============================================


@router.get("/products/{product_id}/specs", response_model=ProductSpecResponse)
def get_product_specs(
    product_id: int,
    db: Session = Depends(get_db)
):
    """Obtener especificaciones técnicas de un producto."""
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto no encontrado")
    spec = db.execute(
        select(ProductSpec).where(ProductSpec.product_id == product_id)
    ).scalar_one_or_none()
    if not spec:
        return ProductSpecResponse(product_id=product_id, specs=None, created_at=datetime.utcnow(), updated_at=datetime.utcnow())
    return ProductSpecResponse.model_validate(spec)


@router.put("/products/{product_id}/specs", response_model=ProductSpecResponse)
def update_product_specs(
    product_id: int,
    payload: ProductSpecUpdate,
    db: Session = Depends(get_db)
):
    """Crear o actualizar especificaciones técnicas de un producto."""
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto no encontrado")
    
    spec = db.execute(
        select(ProductSpec).where(ProductSpec.product_id == product_id)
    ).scalar_one_or_none()
    
    if spec:
        spec.specs = payload.specs
    else:
        spec = ProductSpec(product_id=product_id, specs=payload.specs)
        db.add(spec)
    
    db.commit()
    db.refresh(spec)
    return ProductSpecResponse.model_validate(spec)


# ============================================
# BARCODE SCAN ENDPOINTS (Compra Inteligente)
# ============================================


@router.post("/stock/scan", response_model=ScanCodeResponse)
def scan_code(
    payload: ScanCodeRequest,
    db: Session = Depends(get_db)
):
    """
    Escanea un código de barra en contexto de compra/ingreso de stock.
    
    Usa el BarcodeScannerEngine para identificar automáticamente:
    - PRODUCT_CODE: código de producto (SKU)
    - SERIAL_NUMBER: número de serie válido
    - MAC_ADDRESS: descartado silenciosamente
    - UNKNOWN: código no reconocido

    Si se envía product_id, el motor valida el formato del serial
    contra la tabla serial_formats (con fallback ITU-T G.984 para ONU/ONT).
    """
    from src.barcode_reader import BarcodeScannerEngine, ScanContext
    from src.barcode_reader.validators import (
        MacAddressFilter,
        ProductCodeValidator,
        TrackedUnitValidator,
        SerialFormatValidator,
        ITUTG984Validator,
        GenericSerialValidator,
    )

    user_id = _get_user_id_from_request()
    cleaned = normalize_scanned_code(payload.code)

    # Construir engine con validadores.
    # Si no hay producto seleccionado, incluimos ProductCodeValidator para identificar SKU.
    # Si ya hay producto, cada scan es un intento de serial.
    engine = BarcodeScannerEngine()
    validators = [MacAddressFilter()]  # Prioridad 5: siempre descartar MAC
    if not payload.product_id:
        validators.append(ProductCodeValidator())  # Prioridad 10: identificar SKU
    validators.append(TrackedUnitValidator())  # Prioridad 15: unidades trazables
    validators += [
        SerialFormatValidator(),  # Prioridad 20: producto.serial_validation_regex
        ITUTG984Validator(),      # Prioridad 30: ITU-T G.984
        GenericSerialValidator(), # Prioridad 100: fallback
    ]
    engine.register_validators(*validators)

    # Cargar patrones desde DB
    engine.load_patterns(db)

    # Construir contexto
    context = ScanContext(
        module="PURCHASE",
        known_product_id=payload.product_id,
    )

    # Si hay product_id, obtener el nombre del grupo
    if payload.product_id:
        product = db.get(Product, payload.product_id)
        if product:
            context.known_group_name = product.group.name if product.group else None

    # Identificar
    result = engine.identify(cleaned, context, db=db)

    # Si es MAC address, responder con error informativo
    if result.type.name == "MAC_ADDRESS":
        return ScanCodeResponse(
            success=False,
            scan_type="MAC_ADDRESS",
            code=cleaned,
            validated=False,
            message="Dirección MAC detectada e ignorada. Escaneá el código de barras del producto.",
        )

    # NOTA: NO persistimos nada en DB hasta que el usuario confirma.
    # La validación (MAC filter, SN format) ya ocurrió en el engine.
    # El frontend mantiene el estado de la sesión de escaneo en memoria.

    # Construir respuesta
    product_name = None
    product_sku = None
    is_serialized = None

    if result.product_id:
        p = db.get(Product, result.product_id)
        if p:
            product_name = p.name
            product_sku = p.sku
            is_serialized = p.type == ProductType.SERIALIZED

    return ScanCodeResponse(
        success=result.is_acceptable(),
        scan_type=result.type.name,
        code=cleaned,
        product_id=result.product_id,
        product_name=product_name,
        product_sku=product_sku,
        is_serialized=is_serialized,
        validated=result.validated,
        message=result.message if result.validated else result.message or "Código no reconocido",
    )


@router.post("/stock/scan-serial", response_model=ScanSerialResponse)
def scan_serial(
    payload: ScanSerialRequest,
    db: Session = Depends(get_db)
):
    """
    Escanea un número de serie para un producto SERIALIZED en compra.
    
    - Valida el formato contra serial_formats (con fallback)
    - Verifica duplicados en la sesión activa
    - Mantiene contador en la sesión de escaneo
    """
    user_id = _get_user_id_from_request()
    cleaned = normalize_scanned_code(payload.serial_number)

    # Validar producto
    product = db.get(Product, payload.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")
    if product.type != ProductType.SERIALIZED:
        raise HTTPException(
            status_code=400,
            detail=f"El producto '{product.name}' no es SERIALIZED"
        )

    # Validar almacén
    warehouse = db.get(Warehouse, payload.warehouse_id)
    if not warehouse:
        raise HTTPException(status_code=404, detail="Almacén no encontrado")

    # Validar formato usando el engine
    from src.barcode_reader import BarcodeScannerEngine, ScanContext
    from src.barcode_reader.validators import (
        TrackedUnitValidator,
        SerialFormatValidator,
        ITUTG984Validator,
        GenericSerialValidator,
    )

    engine = BarcodeScannerEngine()
    engine.register_validators(
        TrackedUnitValidator(),
        SerialFormatValidator(),
        ITUTG984Validator(),
        GenericSerialValidator(),
    )
    engine.load_patterns(db)

    context = ScanContext(
        module="PURCHASE",
        known_product_id=payload.product_id,
        known_group_name=product.group.name if product.group else None,
    )
    result = engine.identify(cleaned, context, db=db)

    if not result.validated or result.type.name != "SERIAL_NUMBER":
        return ScanSerialResponse(
            success=False,
            serial_number=cleaned,
            product_id=payload.product_id,
            product_name=product.name,
            validated=False,
            message=result.message or "Formato de serial no válido para este producto",
        )

    # Regla de compra: un SN existente en cualquier ubicación/estado
    # ya pertenece a una compra previa y no puede registrarse nuevamente.
    existing = db.execute(
        select(SerialItem).where(SerialItem.serial_number == cleaned)
    ).scalar_one_or_none()
    if existing is not None:
        existing_wh = db.get(Warehouse, existing.warehouse_id) if existing.warehouse_id else None
        where_label = existing_wh.name if existing_wh else f"warehouse_id={existing.warehouse_id}"
        raise HTTPException(
            status_code=400,
            detail=(
                f"El serial {cleaned} ya fue ingresado previamente "
                f"(estado: {existing.status.value}, ubicación: {where_label}). "
                f"No se puede registrar nuevamente como compra."
            ),
        )

    # Solo validamos, NO persistimos. El frontend trackea los seriales.
    return ScanSerialResponse(
        success=True,
        serial_number=cleaned,
        product_id=payload.product_id,
        product_name=product.name,
        session_count=0,
        validated=True,
        message=f"Serial {cleaned} validado (formato correcto)",
    )


@router.get("/stock/scan-session/{session_id}", response_model=ScanSessionResponse)
def get_scan_session(
    session_id: int,
    db: Session = Depends(get_db)
):
    """Obtiene el estado actual de una sesión de escaneo."""
    session = db.get(PurchaseScanSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesión de escaneo no encontrada")

    product_name = session.product.name if session.product else None
    product_sku = session.product.sku if session.product else None

    return ScanSessionResponse(
        id=session.id,
        warehouse_id=session.warehouse_id,
        product_id=session.product_id,
        product_name=product_name,
        product_sku=product_sku,
        scanned_sns=session.scanned_sns,
        count=session.count,
        is_complete=session.is_complete,
        reference=session.reference,
        notes=session.notes,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


@router.delete(
    "/stock/scan-session/{session_id}/serial/{serial}",
    response_model=dict,
)
def remove_serial_from_session(
    session_id: int,
    serial: str,
    db: Session = Depends(get_db)
):
    """Elimina un serial de la sesión de escaneo."""
    session = db.get(PurchaseScanSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesión de escaneo no encontrada")
    if session.is_complete:
        raise HTTPException(
            status_code=400,
            detail="La sesión ya fue completada, no se puede modificar"
        )

    cleaned = serial.strip().upper()
    if cleaned not in session.scanned_sns:
        raise HTTPException(
            status_code=404,
            detail=f"Serial {cleaned} no encontrado en la sesión"
        )

    session.scanned_sns = [s for s in session.scanned_sns if s != cleaned]
    session.count = max(0, session.count - 1)
    db.commit()

    return {
        "success": True,
        "session_id": session_id,
        "serial": cleaned,
        "remaining": session.count,
        "message": f"Serial {cleaned} eliminado de la sesión",
    }


@router.post(
    "/stock/scan-session/{session_id}/confirm",
    response_model=ScanSessionConfirmResponse,
)
def confirm_scan_session(
    session_id: int,
    db: Session = Depends(get_db)
):
    """
    Confirma una sesión de escaneo y ejecuta el ingreso masivo de seriales.
    
    Para cada serial en la sesión:
    1. Crea un SerialItem en el almacén destino
    2. Crea un StockMovement tipo PURCHASE
    3. Marca la sesión como completa
    """
    user_id = _get_user_id_from_request()

    session = db.get(PurchaseScanSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesión de escaneo no encontrada")
    if session.is_complete:
        raise HTTPException(
            status_code=400,
            detail="La sesión ya fue completada"
        )
    if session.count == 0 or not session.scanned_sns:
        raise HTTPException(
            status_code=400,
            detail="No hay seriales para confirmar en esta sesión"
        )

    product = db.get(Product, session.product_id)
    warehouse = db.get(Warehouse, session.warehouse_id)
    serials_created = 0
    movements_created = 0

    for sn in session.scanned_sns:
        # Verificar que el serial no exista ya
        existing = db.execute(
            select(SerialItem).where(SerialItem.serial_number == sn)
        ).scalar_one_or_none()

        if existing:
            logger.warning(
                "Serial %s ya existe (id=%d), saltando",
                sn, existing.id
            )
            continue

        # Crear SerialItem
        serial_item = SerialItem(
            serial_number=sn,
            product_id=session.product_id,
            warehouse_id=session.warehouse_id,
            status=SerialItemStatus.NEW,
            notes=session.notes,
        )
        db.add(serial_item)
        db.flush()
        serials_created += 1

        # Crear StockMovement
        movement = StockMovement(
            product_id=session.product_id,
            from_warehouse_id=None,  # Es compra/alta
            to_warehouse_id=session.warehouse_id,
            quantity=1.0,
            serial_item_id=serial_item.id,
            movement_type=MovementType.PURCHASE,
            reference=session.reference or f"Compra - Sesión #{session.id}",
            notes=session.notes,
            user_id=user_id,
        )
        db.add(movement)
        movements_created += 1

    # Marcar sesión como completa
    session.is_complete = True
    db.commit()

    return ScanSessionConfirmResponse(
        success=True,
        session_id=session.id,
        total_serials=session.count,
        serials_created=serials_created,
        movements_created=movements_created,
        warehouse_name=warehouse.name if warehouse else None,
        product_name=product.name if product else None,
        message=(
            f"Compra completada: {serials_created} seriales de "
            f"'{product.name if product else 'N/A'}' ingresados "
            f"en '{warehouse.name if warehouse else 'N/A'}'"
        ),
    )


@router.get("/resolve-scan")
def resolve_scan(
    query: str = Query(..., min_length=1, description="Código escaneado"),
    db: Session = Depends(get_db),
):
    """
    Endpoint de resolución ciega de códigos escaneados.

    Busca el código en:
    1. Product.sku → retorna type=product
    2. SerialItem.serial_number → retorna type=serial con producto asociado
    Si no se encuentra → HTTP 404.

    El endpoint es agnóstico al tipo de código: no detecta MACs ni basura.
    Esa responsabilidad corresponde al pre-filtro del frontend (Capa 1).
    """
    cleaned = query.strip().upper()

    # 1. Buscar por SKU de producto
    product = db.execute(
        select(Product).where(Product.sku.ilike(cleaned))
    ).scalar_one_or_none()

    if product:
        return {
            "type": "product",
            "product": {
                "id": product.id,
                "name": product.name,
                "sku": product.sku,
                "group_id": product.group_id,
                "group_name": product.group.name if product.group else None,
                "is_serialized": product.type == ProductType.SERIALIZED,
                "serial_validation_regex": product.serial_validation_regex,
            },
        }

    # 2. Buscar por serial number
    serial_item = db.execute(
        select(SerialItem).where(SerialItem.serial_number == cleaned)
    ).scalar_one_or_none()

    if serial_item:
        if serial_item.status != SerialItemStatus.NEW:
            raise HTTPException(
                status_code=400,
                detail=f"Serial '{cleaned}' no está disponible (status: {serial_item.status.value})",
            )
        return {
            "type": "serial",
            "serial": {
                "id": serial_item.id,
                "serial_number": serial_item.serial_number,
                "product_id": serial_item.product_id,
                "warehouse_id": serial_item.warehouse_id,
                "status": serial_item.status.value,
            },
            "product": {
                "id": serial_item.product.id if serial_item.product else None,
                "name": serial_item.product.name if serial_item.product else None,
                "sku": serial_item.product.sku if serial_item.product else None,
                "group_id": serial_item.product.group_id if serial_item.product else None,
                "group_name": serial_item.product.group.name if serial_item.product and serial_item.product.group else None,
            } if serial_item.product else None,
        }

    # 3. No encontrado
    raise HTTPException(
        status_code=404,
        detail=f"Código '{query}' no encontrado en el sistema",
    )
