"""Router del módulo OLTs (registro dinámico + test de conectividad).

- CRUD de OLTs (capability `olts.manage`).
- Listado/detalle/test (capability `olts.view`).
- Los secretos (SSH password, SNMP community) se guardan cifrados (Fernet) y
  NUNCA se devuelven por API: solo se expone si están configurados o no.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.core.security import require_permission
from src.database import get_db
from src.models import Node
from src.models.audit import AuditAction
from src.models.olt import Olt, OltUplink
from src.models.node import RouterNode
from src.models.user import User
from src.olt.health import test_olt_connectivity
from src.utils.audit import log_audit_action
from src.models.olt_integration import OltIntegrationRun, OltIntegrationStep
from src.jobs.olt_integration import integrate_olt_task
from src.utils.crypto import encrypt_secret

router = APIRouter(tags=["OLTs"])


# ───────────────────────── Schemas ─────────────────────────

class UplinkInput(BaseModel):
    """Un uplink manual de la OLT: router de uplink + VLAN (dato fijo del alta)."""
    node_id: int
    vlan: Optional[int] = None


class UplinkResponse(BaseModel):
    node_id: int
    node_name: Optional[str] = None
    vlan: Optional[int] = None


class OltCreate(BaseModel):
    name: str
    vendor: str = "huawei"
    model: Optional[str] = None
    node_id: Optional[int] = None
    host: str
    ssh_port: int = 22
    ssh_username: Optional[str] = None
    ssh_password: Optional[str] = None
    snmp_version: str = "2c"
    snmp_port: int = 161
    snmp_community: Optional[str] = None
    omci_mode: str = "vendor"
    data_vlan: Optional[int] = None
    enabled: bool = True
    notes: Optional[str] = None
    access_method: str = "auto"
    telnet_port: int = 23
    telnet_username: Optional[str] = None
    telnet_password: Optional[str] = None
    smartolt_olt_id: Optional[int] = None
    uplinks: Optional[list[UplinkInput]] = None


class OltUpdate(BaseModel):
    name: Optional[str] = None
    vendor: Optional[str] = None
    model: Optional[str] = None
    node_id: Optional[int] = None
    host: Optional[str] = None
    ssh_port: Optional[int] = None
    ssh_username: Optional[str] = None
    ssh_password: Optional[str] = None  # vacío = limpiar; ausente = conservar
    snmp_version: Optional[str] = None
    snmp_port: Optional[int] = None
    snmp_community: Optional[str] = None  # vacío = limpiar; ausente = conservar
    omci_mode: Optional[str] = None
    data_vlan: Optional[int] = None
    enabled: Optional[bool] = None
    notes: Optional[str] = None
    access_method: Optional[str] = None
    telnet_port: Optional[int] = None
    telnet_username: Optional[str] = None
    telnet_password: Optional[str] = None  # vacío = limpiar; ausente = conservar
    smartolt_olt_id: Optional[int] = None
    uplinks: Optional[list[UplinkInput]] = None


class OltResponse(BaseModel):
    id: int
    name: str
    vendor: str
    model: Optional[str] = None
    node_id: Optional[int] = None
    node_name: Optional[str] = None
    host: str
    ssh_port: int
    ssh_username: Optional[str] = None
    ssh_password_set: bool
    snmp_version: str
    snmp_port: int
    snmp_community_set: bool
    omci_mode: str
    data_vlan: Optional[int] = None
    enabled: bool
    notes: Optional[str] = None
    access_method: str = "auto"
    telnet_port: int = 23
    telnet_username: Optional[str] = None
    telnet_password_set: bool = False
    smartolt_olt_id: Optional[int] = None
    last_integrated_at: Optional[datetime] = None
    integration_status: Optional[str] = None
    last_check_at: Optional[datetime] = None
    last_check_ok: Optional[bool] = None
    last_error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    uplinks: Optional[list[UplinkResponse]] = None


# ───────────────────────── Helpers ─────────────────────────

def _node_name(db: Session, node_id: Optional[int]) -> Optional[str]:
    if not node_id:
        return None
    node = db.get(Node, node_id)
    return node.name if node else None


def _node_name_map(db: Session, node_ids: list[Optional[int]]) -> dict[int, str]:
    ids = [i for i in node_ids if i]
    if not ids:
        return {}
    nodes = db.query(Node).filter(Node.node_id.in_(ids)).all()
    return {n.node_id: n.name for n in nodes}


def _router_node_name_map(db: Session, node_ids: list[Optional[int]]) -> dict[int, str]:
    ids = [i for i in node_ids if i]
    if not ids:
        return {}
    nodes = db.query(RouterNode).filter(RouterNode.id.in_(ids)).all()
    return {n.id: n.name for n in nodes}


def _sync_uplinks(db: Session, olt: Olt, uplinks) -> None:
    """Reemplaza los uplinks manuales de la OLT por los enviados desde la UI."""
    if uplinks is None:
        return
    ids = [u.node_id for u in uplinks if u.node_id]
    if ids:
        existing = {
            nid
            for (nid,) in db.query(RouterNode.id).filter(RouterNode.id.in_(ids)).all()
        }
        missing = sorted(set(ids) - existing)
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Nodos de uplink inexistentes: {missing}",
            )
    db.query(OltUplink).filter(
        OltUplink.olt_id == olt.id, OltUplink.source == "manual"
    ).delete(synchronize_session=False)
    now = datetime.now(timezone.utc)
    for u in uplinks:
        db.add(
            OltUplink(
                olt_id=olt.id,
                node_id=u.node_id,
                vlan=u.vlan,
                role="uplink",
                source="manual",
                confidence="high",
                first_seen_at=now,
                last_seen_at=now,
            )
        )


def _to_response(olt: Olt, node_name: Optional[str] = None, db: Optional[Session] = None) -> dict:
    uplinks = []
    if db is not None:
        rows = (
            db.query(OltUplink)
            .filter(OltUplink.olt_id == olt.id, OltUplink.source == "manual")
            .order_by(OltUplink.id)
            .all()
        )
        names = _router_node_name_map(db, [u.node_id for u in rows])
        uplinks = [
            {"node_id": u.node_id, "vlan": u.vlan, "node_name": names.get(u.node_id)}
            for u in rows
        ]
    return {
        "id": olt.id,
        "name": olt.name,
        "vendor": olt.vendor,
        "model": olt.model,
        "node_id": olt.node_id,
        "node_name": node_name,
        "host": olt.host,
        "ssh_port": olt.ssh_port,
        "ssh_username": olt.ssh_username,
        "ssh_password_set": bool(olt.ssh_password_enc),
        "snmp_version": olt.snmp_version,
        "snmp_port": olt.snmp_port,
        "snmp_community_set": bool(olt.snmp_community_enc),
        "omci_mode": olt.omci_mode,
        "data_vlan": olt.data_vlan,
        "enabled": olt.enabled,
        "notes": olt.notes,
        "last_check_at": olt.last_check_at,
        "last_check_ok": olt.last_check_ok,
        "last_error": olt.last_error,
        "created_at": olt.created_at,
        "updated_at": olt.updated_at,
        "access_method": olt.access_method,
        "telnet_port": olt.telnet_port,
        "telnet_username": olt.telnet_username,
        "telnet_password_set": bool(olt.telnet_password_enc),
        "smartolt_olt_id": olt.smartolt_olt_id,
        "last_integrated_at": olt.last_integrated_at,
        "integration_status": olt.integration_status,
        "uplinks": uplinks,
    }


# ───────────────────────── Endpoints ─────────────────────────

@router.get("/", response_model=list[OltResponse])
def list_olts(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.view")),
):
    """Lista OLTs (sin secretos, con estado de último chequeo)."""
    olts = db.query(Olt).order_by(Olt.name.asc()).all()
    names = _node_name_map(db, [o.node_id for o in olts])
    return [_to_response(o, names.get(o.node_id), db) for o in olts]


@router.get("/{olt_id}", response_model=OltResponse)
def get_olt(
    olt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.view")),
):
    olt = db.get(Olt, olt_id)
    if not olt:
        raise HTTPException(status_code=404, detail="OLT no encontrada")
    return _to_response(olt, _node_name(db, olt.node_id), db)


@router.post("/", response_model=OltResponse, status_code=201)
def create_olt(
    payload: OltCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.manage")),
):
    if db.query(Olt).filter(Olt.name == payload.name).first():
        raise HTTPException(status_code=409, detail="Ya existe una OLT con ese nombre")

    olt = Olt(
        name=payload.name,
        vendor=payload.vendor,
        model=payload.model,
        node_id=payload.node_id,
        host=payload.host,
        ssh_port=payload.ssh_port,
        ssh_username=payload.ssh_username,
        ssh_password_enc=encrypt_secret(payload.ssh_password),
        snmp_version=payload.snmp_version,
        snmp_port=payload.snmp_port,
        snmp_community_enc=encrypt_secret(payload.snmp_community),
        omci_mode=payload.omci_mode,
        data_vlan=payload.data_vlan,
        enabled=payload.enabled,
        notes=payload.notes,
        access_method=payload.access_method,
        telnet_port=payload.telnet_port,
        telnet_username=payload.telnet_username,
        telnet_password_enc=encrypt_secret(payload.telnet_password),
        smartolt_olt_id=payload.smartolt_olt_id,
    )
    if payload.ssh_password or payload.snmp_community or payload.telnet_password:
        olt.credentials_updated_at = datetime.now(timezone.utc)
        olt.credentials_updated_by = str(current_user.id)

    db.add(olt)
    db.commit()
    db.refresh(olt)

    _sync_uplinks(db, olt, payload.uplinks)
    db.commit()

    log_audit_action(
        db,
        current_user.id,
        AuditAction.CREATE,
        "olts",
        olt.id,
        new_values={"name": olt.name, "vendor": olt.vendor, "host": olt.host},
    )
    return _to_response(olt, _node_name(db, olt.node_id), db)


@router.patch("/{olt_id}", response_model=OltResponse)
def update_olt(
    olt_id: int,
    payload: OltUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.manage")),
):
    olt = db.get(Olt, olt_id)
    if not olt:
        raise HTTPException(status_code=404, detail="OLT no encontrada")

    data = payload.model_dump(exclude_unset=True)
    has_uplinks = "uplinks" in data
    # `payload.uplinks` son objetos `UplinkInput` (no el dict de model_dump),
    # que es lo que espera `_sync_uplinks`.
    uplinks = payload.uplinks
    data.pop("uplinks", None)

    # Unicidad de nombre (si cambia).
    new_name = data.get("name")
    if new_name and new_name != olt.name:
        if db.query(Olt).filter(Olt.name == new_name).first():
            raise HTTPException(status_code=409, detail="Ya existe una OLT con ese nombre")

    credentials_changed = False
    if "ssh_password" in data:
        olt.ssh_password_enc = encrypt_secret(data.pop("ssh_password"))
        credentials_changed = True
    if "snmp_community" in data:
        olt.snmp_community_enc = encrypt_secret(data.pop("snmp_community"))
        credentials_changed = True
    if "telnet_password" in data:
        olt.telnet_password_enc = encrypt_secret(data.pop("telnet_password"))
        credentials_changed = True

    for field, value in data.items():
        setattr(olt, field, value)

    if credentials_changed:
        olt.credentials_updated_at = datetime.now(timezone.utc)
        olt.credentials_updated_by = str(current_user.id)

    db.commit()
    db.refresh(olt)

    if has_uplinks:
        _sync_uplinks(db, olt, uplinks)
        db.commit()

    log_audit_action(
        db,
        current_user.id,
        AuditAction.UPDATE,
        "olts",
        olt.id,
        new_values={"name": olt.name, "vendor": olt.vendor, "host": olt.host},
    )
    return _to_response(olt, _node_name(db, olt.node_id), db)


@router.delete("/{olt_id}", status_code=204)
def delete_olt(
    olt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.manage")),
):
    olt = db.get(Olt, olt_id)
    if not olt:
        raise HTTPException(status_code=404, detail="OLT no encontrada")

    db.delete(olt)
    db.commit()

    log_audit_action(
        db,
        current_user.id,
        AuditAction.DELETE,
        "olts",
        olt_id,
        old_values={"name": olt.name, "host": olt.host},
    )
    return None


@router.post("/{olt_id}/test")
def test_olt(
    olt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.view")),
):
    """Prueba SNMP (sysDescr) y alcance del puerto SSH; actualiza el estado."""
    olt = db.get(Olt, olt_id)
    if not olt:
        raise HTTPException(status_code=404, detail="OLT no encontrada")

    result = test_olt_connectivity(olt)

    olt.last_check_at = datetime.now(timezone.utc)
    olt.last_check_ok = result["ok"]
    olt.last_error = None if result["ok"] else result["detail"][:1000]
    db.commit()
    db.refresh(olt)

    return {
        "ok": result["ok"],
        "detail": result["detail"],
        "snmp": result["snmp"],
        "ssh": result["ssh"],
        "last_check_at": olt.last_check_at,
        "last_check_ok": olt.last_check_ok,
    }


# ───────────────────────── Integración ─────────────────────────

class OltIntegrateRequest(BaseModel):
    provision_snmp: bool = False
    community: str = "emerald_ro"


class IntegrationStepResponse(BaseModel):
    id: int
    sequence: int
    name: str
    status: str
    output: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class IntegrationRunResponse(BaseModel):
    id: int
    olt_id: int
    status: str
    error: Optional[str] = None
    created_by: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    steps: list[IntegrationStepResponse] = []


def _run_to_response(run: OltIntegrationRun, steps: list[OltIntegrationStep]) -> dict:
    return {
        "id": run.id,
        "olt_id": run.olt_id,
        "status": run.status,
        "error": run.error,
        "created_by": run.created_by,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "steps": [
            {
                "id": s.id,
                "sequence": s.sequence,
                "name": s.name,
                "status": s.status,
                "output": s.output,
                "started_at": s.started_at,
                "finished_at": s.finished_at,
            }
            for s in steps
        ],
    }


@router.post("/{olt_id}/integrate", status_code=202)
def integrate_olt(
    olt_id: int,
    payload: OltIntegrateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.manage")),
):
    """Lanza la integración en background (Celery) y devuelve el run_id."""
    olt = db.get(Olt, olt_id)
    if not olt:
        raise HTTPException(status_code=404, detail="OLT no encontrada")

    run = OltIntegrationRun(olt_id=olt_id, status="running", created_by=str(current_user.id))
    db.add(run)
    db.commit()
    db.refresh(run)

    olt.integration_status = "running"
    db.commit()

    integrate_olt_task.delay(run.olt_id, run.id, payload.provision_snmp, payload.community)
    return {"run_id": run.id, "status": "running"}


@router.get("/{olt_id}/integration-runs", response_model=list[IntegrationRunResponse])
def list_integration_runs(
    olt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.view")),
):
    runs = (
        db.query(OltIntegrationRun)
        .filter(OltIntegrationRun.olt_id == olt_id)
        .order_by(OltIntegrationRun.id.desc())
        .limit(20)
        .all()
    )
    steps_map: dict[int, list[OltIntegrationStep]] = {}
    run_ids = [r.id for r in runs]
    if run_ids:
        steps = (
            db.query(OltIntegrationStep)
            .filter(OltIntegrationStep.run_id.in_(run_ids))
            .order_by(OltIntegrationStep.sequence.asc())
            .all()
        )
        for s in steps:
            steps_map.setdefault(s.run_id, []).append(s)
    return [_run_to_response(r, steps_map.get(r.id, [])) for r in runs]


@router.get("/integration-runs/{run_id}", response_model=IntegrationRunResponse)
def get_integration_run(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("olts.view")),
):
    run = db.get(OltIntegrationRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run no encontrado")
    steps = (
        db.query(OltIntegrationStep)
        .filter(OltIntegrationStep.run_id == run_id)
        .order_by(OltIntegrationStep.sequence.asc())
        .all()
    )
    return _run_to_response(run, steps)
