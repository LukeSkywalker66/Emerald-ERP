"""Modelo canónico de nodos de red (routers Mikrotik) para telemetría y diagnóstico.

Tabla paralela a `nodes` (legacy ISPCube): `ispcube_node_id` es un vínculo blando
con la fuente original. Las credenciales de la API RouterOS se guardan SIEMPRE
cifradas (Fernet vía src.utils.crypto) y nunca se exponen por la API.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from src.database.base import Base


class RouterNode(Base):
    """Nodo de red registrado para diagnóstico y resolución de telemetría.

    La resolución de pools usa `router_pub` + `identities` (vector de IPs con las
    que el router exporta netflow). `pools` e `interfaces` se rellenan con el
    sondeo Mikrotik (discovery) para renderizar el middleware de Telegraf.
    """

    __tablename__ = "router_nodes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)

    # Vínculo blando con `nodes.node_id` (ISPCube). Sin FK estricto para no
    # trabar la carga manual (misma filosofía que Subscriber.node_id).
    ispcube_node_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    ispcube_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Acceso RouterOS (API, compatible v6 y v7)
    management_ip: Mapped[str] = mapped_column(String(255), nullable=False)
    api_port: Mapped[int] = mapped_column(Integer, default=8728, nullable=False)
    api_user: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    api_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Identidad de red del router (con la que exporta netflow a Telegraf).
    router_pub: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    identities: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    routeros_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    # Inventario descubierto por el sondeo Mikrotik (pools/IPs/interfaces).
    pools: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    interfaces: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # Topología L2/L3 para deducir la relación nodo+vlan→OLT automáticamente:
    # `vlans` = /interface vlan (name, interface, vlan_id, comment)
    # `arp`   = /ip arp (address, mac_address, interface, comment)
    vlans: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    arp: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Estado de conectividad (test manual)
    last_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_check_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Estado del sondeo/discovery (pools, IPs, interfaces)
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_ok: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    last_sync_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    credentials_updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    credentials_updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
