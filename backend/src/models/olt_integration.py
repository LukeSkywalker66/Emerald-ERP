"""Modelos de integración/onboarding automático de OLTs.

Guarda el historial de cada integración (run + pasos con su salida) y los
perfiles SNMP data-driven que surgen del discovery/mapping.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from src.database.base import Base


class OltIntegrationRun(Base):
    """Una ejecución de integración de una OLT."""

    __tablename__ = "olt_integration_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    olt_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("olts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default="running", nullable=False, comment="running | ok | failed"
    )
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OltIntegrationStep(Base):
    """Un paso individual dentro de un run (con su salida para el log en pantalla)."""

    __tablename__ = "olt_integration_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("olt_integration_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False,
        comment="pending | running | ok | failed | skipped",
    )
    output: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OltSnmpProfile(Base):
    """Perfil SNMP data-driven por vendor/modelo (resultado del OidMapper)."""

    __tablename__ = "olt_snmp_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    vendor: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    oids: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    source: Mapped[str] = mapped_column(
        String(20), default="auto", nullable=False, comment="auto | manual"
    )
    status: Mapped[str] = mapped_column(
        String(20), default="unconfirmed", nullable=False, comment="unconfirmed | confirmed"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("vendor", "model", name="uq_olt_snmp_profile_vendor_model"),
    )
