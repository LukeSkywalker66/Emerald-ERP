"""Modelo de registro de OLTs (acceso directo SNMP/SSH).

Los secretos (ssh_password_enc, snmp_community_enc) se guardan SIEMPRE cifrados
(Fernet vía src.utils.crypto) y nunca se exponen por la API.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from src.database.base import Base


class Olt(Base):
    """OLT registrada para acceso directo (SNMP lectura, SSH/OMCI)."""

    __tablename__ = "olts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    vendor: Mapped[str] = mapped_column(
        String(50), nullable=False, default="huawei", index=True, comment="huawei | zte | tplink | generic"
    )
    model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    node_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("nodes.node_id", ondelete="SET NULL"), nullable=True, index=True
    )
    # ID de la OLT en SmartOLT (para mapear `subscribers.olt_id` → esta OLT durante
    # la migración). El modelo canónico a futuro es `ont_inventory.olt_id` (directo).
    smartolt_olt_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    host: Mapped[str] = mapped_column(String(255), nullable=False)

    # SSH / OMCI
    ssh_port: Mapped[int] = mapped_column(Integer, default=22, nullable=False)
    ssh_username: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ssh_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # SNMP (lectura / monitoreo)
    snmp_version: Mapped[str] = mapped_column(String(10), default="2c", nullable=False)
    snmp_port: Mapped[int] = mapped_column(Integer, default=161, nullable=False)
    snmp_community_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    omci_mode: Mapped[str] = mapped_column(
        String(20), default="vendor", nullable=False, comment="vendor | multivendor"
    )
    data_vlan: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Estado básico de monitoreo
    last_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_check_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    credentials_updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    credentials_updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Integración / onboarding automático
    access_method: Mapped[str] = mapped_column(
        String(10), default="auto", nullable=False, comment="auto | ssh | telnet"
    )
    telnet_port: Mapped[int] = mapped_column(Integer, default=23, nullable=False)
    telnet_username: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    telnet_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_integrated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    integration_status: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True, comment="pending | running | ok | failed"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OltUplink(Base):
    """Relación OLT ↔ nodo+vlan (uplink de tráfico y enlace de management).

    Una OLT puede tener varios uplinks (mismo nodo o nodos distintos) y varios VLAN.
    El par (node_id, vlan) apunta a la OLT que sirve ese segmento, y es la pieza que
    cierra el join PPPoE → router → OLT de forma automática.
    """

    __tablename__ = "olt_uplinks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    olt_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("olts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("router_nodes.id", ondelete="CASCADE"), nullable=True, index=True
    )
    vlan: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    role: Mapped[str] = mapped_column(
        String(20), default="uplink", nullable=False, comment="uplink | management"
    )
    source: Mapped[str] = mapped_column(
        String(20), default="auto", nullable=False, comment="auto | manual"
    )
    confidence: Mapped[Optional[str]] = mapped_column(
        String(20), default="high", nullable=True, comment="high | medium | low"
    )
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("olt_id", "node_id", "vlan", "role", name="uq_olt_uplink_node_vlan_role"),
    )
