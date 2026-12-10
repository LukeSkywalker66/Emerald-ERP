"""Router del módulo Nodos (registro manual + test de conectividad + sondeo).

- CRUD de nodos (capability `nodes.manage`).
- Listado/detalle/test/sondeo (capability `nodes.view`).
- La contraseña de la API RouterOS se guarda cifrada (Fernet) y NUNCA se
  devuelve por API: solo se expone si está configurada o no.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.core.security import require_permission
from src.database import get_db
from src.models.audit import AuditAction
from src.models.node import RouterNode
from src.jobs.node_sync import sync_node_task
from src.models.user import User
from src.services.logserver import deploy_config
from src.services.node_sync import (
    apply_discovery,
    discover_node,
    get_isp_public_ranges,
    test_node_connectivity,
)
from src.services.telegraf_render import render_config
from src.utils.audit import log_audit_action
from src.utils.crypto import encrypt_secret

router = APIRouter(tags=["Nodes"])


# ───────────────────────── Schemas ─────────────────────────

class NodeCreate(BaseModel):
    name: str
    ispcube_node_id: Optional[int] = None
    ispcube_name: Optional[str] = None
    management_ip: str
    api_port: int = 8728
    api_user: Optional[str] = None
    api_password: Optional[str] = None
    router_pub: Optional[str] = None
    enabled: bool = True
    notes: Optional[str] = None


class NodeUpdate(BaseModel):
    name: Optional[str] = None
    ispcube_node_id: Optional[int] = None
    ispcube_name: Optional[str] = None
    management_ip: Optional[str] = None
    api_port: Optional[int] = None
    api_user: Optional[str] = None
    api_password: Optional[str] = None  # vacío = limpiar; ausente = conservar
    router_pub: Optional[str] = None
    enabled: Optional[bool] = None
    notes: Optional[str] = None


class NodeResponse(BaseModel):
    id: int
    name: str
    ispcube_node_id: Optional[int] = None
    ispcube_name: Optional[str] = None
    management_ip: str
    api_port: int
    api_user: Optional[str] = None
    api_password_set: bool
    router_pub: Optional[str] = None
    identities: Optional[list] = None
    routeros_version: Optional[str] = None
    pools: Optional[list] = None
    interfaces: Optional[list] = None
    enabled: bool
    notes: Optional[str] = None
    last_check_at: Optional[datetime] = None
    last_check_ok: Optional[bool] = None
    last_error: Optional[str] = None
    last_sync_at: Optional[datetime] = None
    last_sync_ok: Optional[bool] = None
    last_sync_error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


# ───────────────────────── Helpers ─────────────────────────

def _to_response(node: RouterNode) -> dict:
    return {
        "id": node.id,
        "name": node.name,
        "ispcube_node_id": node.ispcube_node_id,
        "ispcube_name": node.ispcube_name,
        "management_ip": node.management_ip,
        "api_port": node.api_port,
        "api_user": node.api_user,
        "api_password_set": bool(node.api_password_enc),
        "router_pub": node.router_pub,
        "identities": node.identities,
        "routeros_version": node.routeros_version,
        "pools": node.pools,
        "interfaces": node.interfaces,
        "enabled": node.enabled,
        "notes": node.notes,
        "last_check_at": node.last_check_at,
        "last_check_ok": node.last_check_ok,
        "last_error": node.last_error,
        "last_sync_at": node.last_sync_at,
        "last_sync_ok": node.last_sync_ok,
        "last_sync_error": node.last_sync_error,
        "created_at": node.created_at,
        "updated_at": node.updated_at,
    }


# ───────────────────────── Endpoints ─────────────────────────

@router.get("/", response_model=list[NodeResponse])
def list_nodes(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.view")),
):
    """Lista nodos (sin secretos, con estado de último chequeo/sondeo)."""
    nodes = db.query(RouterNode).order_by(RouterNode.name.asc()).all()
    return [_to_response(n) for n in nodes]


@router.get("/{node_id}", response_model=NodeResponse)
def get_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.view")),
):
    node = db.get(RouterNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")
    return _to_response(node)


@router.post("/", response_model=NodeResponse, status_code=201)
def create_node(
    payload: NodeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.manage")),
):
    if db.query(RouterNode).filter(RouterNode.name == payload.name).first():
        raise HTTPException(status_code=409, detail="Ya existe un nodo con ese nombre")

    node = RouterNode(
        name=payload.name,
        ispcube_node_id=payload.ispcube_node_id,
        ispcube_name=payload.ispcube_name,
        management_ip=payload.management_ip,
        api_port=payload.api_port,
        api_user=payload.api_user,
        api_password_enc=encrypt_secret(payload.api_password),
        router_pub=payload.router_pub,
        enabled=payload.enabled,
        notes=payload.notes,
    )
    if payload.api_password:
        node.credentials_updated_at = datetime.now(timezone.utc)
        node.credentials_updated_by = str(current_user.id)

    db.add(node)
    db.commit()
    db.refresh(node)

    # Sondeo automático al dar de alta (background): pools/IPs/interfaces.
    try:
        sync_node_task.delay(node.id)
    except Exception:
        # Si el broker no está disponible, se puede relanzar con /sync o el
        # sondeo diario; no bloqueamos el alta por esto.
        pass

    log_audit_action(
        db,
        current_user.id,
        AuditAction.CREATE,
        "router_nodes",
        node.id,
        new_values={"name": node.name, "management_ip": node.management_ip},
    )
    return _to_response(node)


@router.patch("/{node_id}", response_model=NodeResponse)
def update_node(
    node_id: int,
    payload: NodeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.manage")),
):
    node = db.get(RouterNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    data = payload.model_dump(exclude_unset=True)

    new_name = data.get("name")
    if new_name and new_name != node.name:
        if db.query(RouterNode).filter(RouterNode.name == new_name).first():
            raise HTTPException(status_code=409, detail="Ya existe un nodo con ese nombre")

    credentials_changed = False
    if "api_password" in data:
        node.api_password_enc = encrypt_secret(data.pop("api_password"))
        credentials_changed = True

    for field, value in data.items():
        setattr(node, field, value)

    if credentials_changed:
        node.credentials_updated_at = datetime.now(timezone.utc)
        node.credentials_updated_by = str(current_user.id)

    db.commit()
    db.refresh(node)

    log_audit_action(
        db,
        current_user.id,
        AuditAction.UPDATE,
        "router_nodes",
        node.id,
        new_values={"name": node.name, "management_ip": node.management_ip},
    )
    return _to_response(node)


@router.delete("/{node_id}", status_code=204)
def delete_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.manage")),
):
    node = db.get(RouterNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    db.delete(node)
    db.commit()

    log_audit_action(
        db,
        current_user.id,
        AuditAction.DELETE,
        "router_nodes",
        node_id,
        old_values={"name": node.name, "management_ip": node.management_ip},
    )
    return None


@router.post("/{node_id}/test")
def test_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.view")),
):
    """Prueba la API RouterOS (login + versión); actualiza el estado."""
    node = db.get(RouterNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    result = test_node_connectivity(node)

    node.last_check_at = datetime.now(timezone.utc)
    node.last_check_ok = result["ok"]
    node.last_error = None if result["ok"] else result["detail"][:1000]
    if result["ok"]:
        node.routeros_version = result.get("version") or node.routeros_version
    db.commit()
    db.refresh(node)

    return {
        "ok": result["ok"],
        "detail": result["detail"],
        "identity": result.get("identity"),
        "version": result.get("version"),
        "board": result.get("board"),
        "last_check_at": node.last_check_at,
        "last_check_ok": node.last_check_ok,
    }


@router.post("/{node_id}/sync")
def sync_node(
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.view")),
):
    """Sondea pools, IPs e interfaces y persiste el inventario descubierto."""
    node = db.get(RouterNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Nodo no encontrado")

    isp_ranges = get_isp_public_ranges(db)
    result = discover_node(node, isp_ranges=isp_ranges)
    apply_discovery(node, result)
    db.commit()
    db.refresh(node)

    return {
        "ok": result["ok"],
        "detail": result["detail"],
        "version": result.get("version"),
        "pools": result.get("pools"),
        "identities": result.get("identities"),
        "interfaces": result.get("interfaces"),
        "last_sync_at": node.last_sync_at,
        "last_sync_ok": node.last_sync_ok,
    }


# ───────────────────────── Telegraf (middleware por pools) ─────────────────────────


@router.get("/telegraf/preview")
def preview_telegraf(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.view")),
):
    """Vista previa del `telegraf.conf` generado desde el inventario de nodos."""
    nodes = db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all()
    content = render_config(nodes)
    return {"ok": True, "routers": len(nodes), "content": content}


@router.post("/telegraf/deploy")
def deploy_telegraf(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("nodes.manage")),
):
    """Renderiza y publica el `telegraf.conf` (atómico + test + reload vía SSH)."""
    nodes = db.query(RouterNode).filter(RouterNode.enabled.is_(True)).all()
    content = render_config(nodes)
    result = deploy_config(content)
    result["routers"] = len(nodes)
    return result
