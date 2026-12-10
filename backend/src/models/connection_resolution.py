"""Tabla canónica de resolución de conexiones (identidad PPPoE propia de Emerald).

Espeja la PK de `ppp_secrets` (pppoe + router_ip) y agrega la resolución de red
independiente de ISPCube/SmartOLT: router, OLT, VLAN, MAC y (Fase 1b) serial/ubicación.

Principio: el PPPoE vivo del Mikrotik es la identidad base. ISPCube (`connection_id`)
y SmartOLT pasan a ser enriquecedores, no la llave. Esta tabla es paralela: no altera
`connections`, `subscribers`, `ont_inventory` ni `ppp_secrets`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from src.database.base import Base


class PppoeResolution(Base):
    """Resolución de una conexión por identidad PPPoE (fuente: Mikrotik)."""

    __tablename__ = "pppoe_resolutions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    pppoe_username: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    router_ip: Mapped[str] = mapped_column(String(64), nullable=False, index=True)

    # Resolución de red
    router_node_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("router_nodes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    mac_address: Mapped[Optional[str]] = mapped_column(String(17), nullable=True)
    olt_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("olts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    vlan: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Fase 1b: detalle de la ONT (resuelto desde la OLT)
    serial_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    ont_location: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    ont_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Enriquecimiento ISPCube (no exclusivo)
    connection_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("connections.connection_id", ondelete="SET NULL"), nullable=True, index=True
    )
    in_ispcube: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Fase 2: TR-069
    tr069_enabled: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)

    # Auditoría de resolución
    resolution_source: Mapped[Optional[str]] = mapped_column(
        String(30), nullable=True,
        comment="uplink_vlan | mac_fdb | smartolt | manual | unresolved",
    )
    resolution_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("pppoe_username", "router_ip", name="uq_pppoe_resolution_pppoe_router"),
    )
