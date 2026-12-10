"""Modelos del módulo CPE/OLT (TR-069 + perfiles OMCI)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from src.database.base import Base


class OltProvisioningProfile(Base):
    """Perfil OMCI por combinación OLT × ONT (data-driven)."""

    __tablename__ = "olt_provisioning_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    olt_vendor: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    olt_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ont_vendor: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    ont_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    omci_template: Mapped[Optional[dict]] = mapped_column(
        JSONB, nullable=True, comment="Comandos OMCI con placeholders (acs_url/user/pass)"
    )
    tr069_supported: Mapped[bool] = mapped_column(
        Boolean, default=True, comment="False = combinación sin OMCI TR-069 (requiere visita)"
    )
    status: Mapped[str] = mapped_column(
        String(20), default="draft", index=True, comment="draft | tested | deprecated"
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    tested_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    tested_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "olt_vendor", "olt_model", "ont_vendor", "ont_model", "version",
            name="uq_olt_profile_combo_version",
        ),
    )


class OntInventory(Base):
    """Estado de normalización por ONT."""

    __tablename__ = "ont_inventory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    connection_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("connections.connection_id", ondelete="SET NULL"), nullable=True, index=True
    )
    serial_number: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    olt_vendor: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    olt_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ont_vendor: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    ont_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    tr069_manageable: Mapped[bool] = mapped_column(Boolean, default=False)
    tr069_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    normalization_status: Mapped[str] = mapped_column(
        String(30), default="pending", index=True,
        comment="pending | profile_missing | enabled | unsupported | failed",
    )
    last_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_check_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Registro canónico ONT de Emerald (acceso directo a OLT; no compite con
    # `subscribers`, que sigue siendo la copia de SmartOLT hasta el cutover).
    olt_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("olts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    frame: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    slot: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    port: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    onu_id: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    rx_power_dbm: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tx_power_dbm: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    onu_state: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    source: Mapped[Optional[str]] = mapped_column(
        String(20), default="smartolt", nullable=True, comment="smartolt | olt_direct | tr069 | manual"
    )
    first_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("serial_number", name="uq_ont_inventory_serial"),)


class CpeDevice(Base):
    """Índice/caché de dispositivos TR-069."""

    __tablename__ = "cpe_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    serial_number: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    device_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    vendor: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    model_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    product_class: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    software_version: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    last_inform: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    connection_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("connections.connection_id", ondelete="SET NULL"), nullable=True, index=True
    )
    synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CpeParameterProfile(Base):
    """Mapa TR-181 por vendor/modelo (data-driven)."""

    __tablename__ = "cpe_parameter_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    vendor: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    model_pattern: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    params: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CpeHost(Base):
    """Host conectado (LAN/WiFi) snapshot por CPE."""

    __tablename__ = "cpe_hosts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    connection_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    mac: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    ip: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False, comment="lan | wifi")
    band: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, comment="2.4 | 5")
    ssid: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    rssi: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lease_time: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rx_bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tx_bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_seen: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CpeWifiStatus(Base):
    """Estado WiFi del CPE."""

    __tablename__ = "cpe_wifi_status"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    connection_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    ssid_2g: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ssid_5g: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    channel_2g: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    channel_5g: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    enabled_2g: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    enabled_5g: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    psk_masked: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CpeLanPort(Base):
    """Estado de puertos LAN del CPE."""

    __tablename__ = "cpe_lan_ports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    connection_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    port_index: Mapped[int] = mapped_column(Integer, nullable=False)
    admin_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    link_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    speed: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    duplex: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CpeOperation(Base):
    """Auditoría de operaciones CPE (escrituras y asignaciones de servicio)."""

    __tablename__ = "cpe_operations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    connection_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    serial_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    operation_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    payload_before: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    payload_after: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    genieacs_task_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ticket_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
