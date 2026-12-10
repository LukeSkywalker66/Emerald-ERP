"""Router para búsqueda global."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Table, MetaData, or_, select, text
from sqlalchemy.orm import Session

from src.database import get_db
from src.services import ispcube as ispcube_service
from src.services.geo_normalizer import extract_lat_lng, extract_address_parts
from src.models import User  # Para obtener usuarios

router = APIRouter()


def _enrich_external_connection(conn: dict, customer: dict) -> dict:
    """Enriquece una conexión cruda de ISPCube con ubicación normalizada."""
    lat, lng = extract_lat_lng(conn, customer)
    return {
        **conn,
        "external_id": conn.get("id"),
        "pppoe_username": conn.get("user"),
        "address": conn.get("address") or conn.get("direccion"),
        "plan_id": conn.get("plan_id"),
        "node_id": conn.get("node_id"),
        "status": conn.get("status") or conn.get("state") or "unknown",
        "latitude": float(lat) if lat is not None else None,
        "longitude": float(lng) if lng is not None else None,
        "address_parts": extract_address_parts(conn, customer),
    }


class ConnectionSearchResult(BaseModel):
    """Resultado de búsqueda de conexiones."""
    connection_id: Optional[int] = None
    client_name: str
    client_dni: Optional[str] = None
    pppoe_username: Optional[str] = None
    installation_address: Optional[str] = None
    source: str = "ispcube"

    model_config = ConfigDict(from_attributes=True)


class UserSimpleResponse(BaseModel):
    """Usuario simple para asignación."""
    id: int
    name: str
    
    model_config = ConfigDict(from_attributes=True)


@router.get("/v2/search", response_model=List[ConnectionSearchResult])
def search_connections(
    q: str = Query(..., min_length=2, description="Término de búsqueda"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """
    Búsqueda de conexiones/clientes por:
    - Nombre del cliente
    - DNI
    - Usuario PPPoE
    - Dirección de instalación
    """
    search_term = f"%{q}%"
    
    # JOIN con tabla clientes para obtener datos del cliente
    query = text("""
        SELECT 
            c.connection_id,
            cl.name as client_name,
            cl.doc_number as client_dni,
            c.pppoe_username,
            COALESCE(c.direccion, cl.address) as installation_address
        FROM connections c
        LEFT JOIN clientes cl ON c.customer_id = cl.id
        WHERE 
            cl.name ILIKE :search
            OR cl.doc_number ILIKE :search
            OR c.pppoe_username ILIKE :search
            OR c.direccion ILIKE :search
            OR cl.address ILIKE :search
        LIMIT :limit
    """)
    
    result = db.execute(query, {"search": search_term, "limit": limit})
    connections = result.fetchall()
    
    results = [
        ConnectionSearchResult(
            connection_id=row.connection_id,
            client_name=row.client_name or "Cliente sin nombre",
            client_dni=row.client_dni,
            pppoe_username=row.pppoe_username,
            installation_address=row.installation_address,
            source="ispcube",
        )
        for row in connections
    ]

    # PPPoE que existen en SmartOLT (`subscribers`) o en el router (`ppp_secrets`)
    # pero NO en ISPCube (`connections`). Se exponen como resultados "pppoe" para que
    # el panel de conexión los consulte por usuario PPPoE sin romper el flujo ISPCube.
    if len(results) < limit:
        pppoe_query = text("""
            SELECT s.pppoe_username AS pppoe
            FROM subscribers s
            WHERE s.pppoe_username ILIKE :search
              AND NOT EXISTS (SELECT 1 FROM connections c WHERE c.pppoe_username = s.pppoe_username)
            UNION
            SELECT ps.name AS pppoe
            FROM ppp_secrets ps
            WHERE ps.name ILIKE :search
              AND NOT EXISTS (SELECT 1 FROM connections c WHERE c.pppoe_username = ps.name)
            LIMIT :limit
        """)
        pppoe_rows = db.execute(pppoe_query, {"search": search_term, "limit": limit}).fetchall()
        for r in pppoe_rows:
            pppoe = r.pppoe
            if not any(res.pppoe_username == pppoe for res in results):
                results.append(
                    ConnectionSearchResult(
                        connection_id=None,
                        client_name=f"PPPoE {pppoe} (sin ISPCube)",
                        pppoe_username=pppoe,
                        source="pppoe",
                    )
                )
            if len(results) >= limit:
                break

    return results[:limit]


@router.get("/external/customer-lookup")
def external_customer_lookup(
    dni: str = Query(..., min_length=3, description="DNI del cliente en ISPCube"),
):
    """Consulta read-only al API de ISPCube para obtener un cliente y sus conexiones."""
    data = ispcube_service.get_customer_by_dni(dni)

    if not data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cliente no encontrado en ISPCube",
        )

    customer = data.get("customer", {})
    connections = data.get("connections") or []

    return {
        "customer": {
            **customer,
            "external_id": customer.get("id"),
        },
        "connections": [_enrich_external_connection(conn, customer) for conn in connections],
    }


@router.get("/external/customer-lookup-new-connections")
def external_customer_lookup_new_connections(
    dni: str = Query(..., min_length=3, description="DNI del cliente en ISPCube"),
    db: Session = Depends(get_db),
):
    """
    Consulta ISPCube y filtra solo conexiones que NO existen en Emerald (para instalaciones nuevas).
    Útil para wizard de instalación: evita mostrar conexiones ya sincronizadas.
    """
    from src.models import Connection
    from sqlalchemy import select
    
    data = ispcube_service.get_customer_by_dni(dni)

    if not data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cliente no encontrado en ISPCube",
        )

    customer = data.get("customer", {})
    all_connections = data.get("connections") or []

    # Determinar qué connection_ids ya existen en Emerald.
    # Se valida contra la tabla connections (mirror de ISPCube) para evitar
    # duplicados y mantener integridad. El rollback se maneja al cancelar
    # el ticket de instalación, no debilitando esta validación.
    used_connection_ids: set[str] = set()
    try:
        existing_conns = db.execute(
            select(Connection.connection_id)
        ).scalars().all()
        used_connection_ids = {str(cid) for cid in existing_conns if cid}
    except Exception:
        pass

    # Filtrar solo conexiones nuevas (no existe ticket que referencie ese connection_id)
    new_connections = [
        _enrich_external_connection(conn, customer)
        for conn in all_connections
        if str(conn.get("id") or conn.get("external_id")) not in used_connection_ids
    ]

    return {
        "customer": {
            **customer,
            "external_id": customer.get("id"),
        },
        "connections": new_connections,
        "total_in_ispcube": len(all_connections),
        "new_count": len(new_connections),
    }


@router.get("/v2/users", response_model=List[UserSimpleResponse])
def list_users(
    db: Session = Depends(get_db),
):
    """Listar todos los usuarios activos (para asignación de tickets)."""
    stmt = select(User).where(User.is_active == True).order_by(User.full_name)
    users = db.execute(stmt).scalars().all()
    
    return [
        UserSimpleResponse(
            id=user.id,
            name=user.full_name or user.username,
        )
        for user in users
    ]

