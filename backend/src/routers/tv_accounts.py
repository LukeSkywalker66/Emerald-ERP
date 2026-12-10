"""Router para cuentas de TV (usuarios PPPoE de IPTV)."""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.core.security import get_current_user
from src.database import get_db
from src.models import Connection, Ticket, TicketTimeline, TicketTimelineEventType
from src.models.installation import TvAccount
from src.models.user import User
from src.utils.audit import log_audit_action
from src.models.audit import AuditAction

router = APIRouter(tags=["tv-accounts"])


class TvAccountResponse(BaseModel):
    id: int
    username: str
    password: str
    connection_id: Optional[int] = None
    status: str
    assigned_at: Optional[datetime] = None
    released_at: Optional[datetime] = None
    # Enriquecimiento: a quién está asignada
    client_name: Optional[str] = None
    pppoe_username: Optional[str] = None
    address: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class TvAccountAssignRequest(BaseModel):
    connection_id: int = Field(..., description="Conexión a la que se asigna la cuenta")


class TvAccountReleaseRequest(BaseModel):
    ticket_id: Optional[int] = Field(
        None, description="Ticket que da contexto a la liberación (se registra en su timeline)"
    )


@router.get("", response_model=list[TvAccountResponse])
def list_tv_accounts(
    status_filter: Optional[str] = Query(None, alias="status"),
    db: Session = Depends(get_db),
):
    """Listar cuentas de TV (opcional filtrar por status: available | assigned)."""
    rows = db.execute(
        text(
            """
            SELECT
                ta.id,
                ta.username,
                ta.password,
                ta.connection_id,
                ta.status,
                ta.assigned_at,
                ta.released_at,
                c.pppoe_username,
                cl.name AS client_name,
                COALESCE(c.direccion, cl.address) AS address
            FROM tv_accounts ta
            LEFT JOIN connections c ON ta.connection_id = c.connection_id
            LEFT JOIN clientes cl ON c.customer_id = cl.id
            WHERE (:status IS NULL OR ta.status = :status)
            ORDER BY ta.username ASC
            """
        ),
        {"status": status_filter},
    ).mappings().all()

    return [TvAccountResponse(**row) for row in rows]


@router.get("/next-available", response_model=TvAccountResponse)
def next_available_tv_account(db: Session = Depends(get_db)):
    """Proponer la próxima cuenta de TV disponible (menor número libre)."""
    account = (
        db.query(TvAccount)
        .filter(TvAccount.status == "available", TvAccount.connection_id.is_(None))
        .order_by(TvAccount.username.asc())
        .first()
    )
    if not account:
        raise HTTPException(status_code=404, detail="No hay cuentas de TV disponibles")
    return account


@router.post("/{account_id}/assign", response_model=TvAccountResponse)
def assign_tv_account(
    account_id: int,
    payload: TvAccountAssignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Asignar una cuenta de TV a una conexión (con validaciones y auditoría)."""
    account = db.get(TvAccount, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cuenta de TV no encontrada")
    if account.status == "assigned" or account.connection_id is not None:
        raise HTTPException(
            status_code=409,
            detail=f"La cuenta {account.username} ya está asignada",
        )

    connection = db.get(Connection, payload.connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Conexión no encontrada")

    # La conexión no puede tener otra cuenta activa
    other_account = (
        db.query(TvAccount)
        .filter(
            TvAccount.connection_id == payload.connection_id,
            TvAccount.status == "assigned",
            TvAccount.id != account_id,
        )
        .first()
    )
    if other_account:
        raise HTTPException(
            status_code=409,
            detail=(
                f"La conexión #{payload.connection_id} ya tiene asignada la cuenta "
                f"{other_account.username}"
            ),
        )

    account.connection_id = payload.connection_id
    account.status = "assigned"
    account.assigned_at = datetime.utcnow()
    account.released_at = None
    db.commit()
    db.refresh(account)

    try:
        log_audit_action(
            db=db,
            user_id=current_user.id,
            action=AuditAction.UPDATE,
            entity_name="tv_accounts",
            entity_id=account.id,
            old_values={"connection_id": None, "status": "available"},
            new_values={"connection_id": account.connection_id, "status": account.status},
            commit=True,
        )
    except Exception:
        pass

    return account


@router.post("/{account_id}/release", response_model=TvAccountResponse)
def release_tv_account(
    account_id: int,
    payload: Optional[TvAccountReleaseRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Liberar una cuenta de TV (reutilizable), opcionalmente bajo un ticket."""
    account = db.get(TvAccount, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Cuenta de TV no encontrada")

    old_connection_id = account.connection_id
    old_status = account.status

    account.connection_id = None
    account.status = "available"
    account.released_at = datetime.utcnow()

    # Si viene un ticket, registrar el evento en su bitácora
    ticket_id = payload.ticket_id if payload else None
    if ticket_id:
        ticket = db.get(Ticket, ticket_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="Ticket no encontrado")
        db.add(
            TicketTimeline(
                ticket_id=ticket.id,
                author_id=current_user.id,
                event_type=TicketTimelineEventType.note,
                content=(
                    f"Cuenta de TV {account.username} desasignada de la conexión "
                    f"#{old_connection_id} (baja del servicio)"
                ),
                meta_data={
                    "tv_account_id": account.id,
                    "tv_account_username": account.username,
                    "connection_id": old_connection_id,
                    "action": "release_tv_account",
                },
            )
        )

    db.commit()
    db.refresh(account)

    try:
        log_audit_action(
            db=db,
            user_id=current_user.id,
            action=AuditAction.UPDATE,
            entity_name="tv_accounts",
            entity_id=account.id,
            old_values={"connection_id": old_connection_id, "status": old_status},
            new_values={"connection_id": None, "status": "available"},
            commit=True,
        )
    except Exception:
        pass

    return account
