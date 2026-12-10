"""Conectividad y discovery de nodos (routers Mikrotik) vía RouterOS API.

Tanto el test de conectividad como el sondeo de inventario (pools, IPs e
interfaces) usan la API RouterOS, compatible con v6 y v7.
"""
from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from typing import Optional

from routeros_api import RouterOsApiPool

from src import config
from src.utils.crypto import decrypt_secret


def _credentials_for(node) -> tuple[str, str, int]:
    """Resuelve credenciales: las del nodo (si están) o las globales de .env."""
    username = node.api_user or config.MK_USER or "admin"
    password = decrypt_secret(node.api_password_enc) or config.MK_PASS or ""
    port = int(node.api_port or config.MK_PORT or 8728)
    return username, password, port


def _candidate_hosts(node) -> list[str]:
    """IPs candidatas para conectar, en orden: gestión → pública."""
    hosts: list[str] = []
    for h in (getattr(node, "management_ip", None), getattr(node, "router_pub", None)):
        h = (h or "").strip()
        if h and h not in hosts:
            hosts.append(h)
    return hosts


def _connect_to(host: str, username: str, password: str, port: int):
    pool = RouterOsApiPool(
        host,
        username=username,
        password=password,
        port=port,
        plaintext_login=True,
    )
    # Timeout más ágil para que el fallback multi-IP no tarde 15s por intento.
    pool.socket_timeout = 10
    api = pool.get_api()
    return pool, api


def _connect(node):
    """Conecta al nodo intentando `management_ip` y, si falla, `router_pub`.

    Cubre el caso de routers cuya IP de gestión todavía no es alcanzable desde
    Emerald pero sí lo son por su IP pública.
    """
    username, password, port = _credentials_for(node)
    hosts = _candidate_hosts(node)
    if not hosts:
        raise ConnectionError("sin IP de gestión ni IP pública configuradas")

    last_exc = None
    for host in hosts:
        try:
            return _connect_to(host, username, password, port)
        except Exception as exc:
            last_exc = exc
            config.logger.warning(f"No se pudo conectar al nodo por {host}: {exc}")
    raise last_exc if last_exc else ConnectionError("no se pudo conectar al router")


def _disconnect(pool) -> None:
    try:
        if pool is not None:
            pool.disconnect()
    except Exception:
        pass


def _safe_get(api, path: str) -> list:
    try:
        return api.get_resource(path).get() or []
    except Exception:
        return []


def test_node_connectivity(node) -> dict:
    """Login RouterOS + lectura de `/system/resource` (versión)."""
    if not node.management_ip:
        return {"ok": False, "detail": "IP de gestión no configurada"}

    pool = None
    try:
        pool, api = _connect(node)
        resource = _safe_get(api, "/system/resource")
        identity_rows = _safe_get(api, "/system/identity")
        return {
            "ok": True,
            "detail": "Conectividad OK",
            "identity": identity_rows[0].get("name") if identity_rows else None,
            "version": resource[0].get("version") if resource else None,
            "board": resource[0].get("board-name") if resource else None,
        }
    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:500]}
    finally:
        _disconnect(pool)


def _ip_in_ranges(ip: str, ranges: list[str]) -> bool:
    """True si `ip` cae dentro de alguno de los CIDR de `ranges`."""
    if not ip or not ranges:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for cidr in ranges:
        try:
            if addr in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def _is_wireguard(name: Optional[str], iface_type: Optional[str]) -> bool:
    """Detecta interfaces WireGuard por nombre o por tipo."""
    n = (name or "").lower()
    t = (iface_type or "").lower()
    return "wireguard" in n or n.startswith("wg") or "wireguard" in t


def get_isp_public_ranges(db) -> list[str]:
    """Rangos públicos del ISP configurados en Settings (key `isp_public_ranges`).

    El valor se guarda como JSONB (lista de CIDR). Se tolera que venga como
    string (separado por comas o saltos de línea) por robustez.
    """
    try:
        from src.services.settings_service import SystemConfigService
    except Exception:
        return []

    value = SystemConfigService.get_value(db, "isp_public_ranges", [])
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [v.strip() for v in value.replace("\n", ",").split(",") if v.strip()]
    return []


def discover_node(node, isp_ranges: Optional[list[str]] = None) -> dict:
    """Sondea pools, IPs e interfaces del router.

    `identities` se arma con las IPs "puertas afuera" del router:
    - toda IP de `/ip/address` dentro de `isp_ranges` (CIDR), y
    - toda IP asociada a una interfaz WireGuard.

    Devuelve además `pools` (nombre + rangos), `interfaces` y la versión.
    """
    if not node.management_ip:
        return {"ok": False, "detail": "IP de gestión no configurada"}

    isp_ranges = isp_ranges or []

    pool = None
    try:
        pool, api = _connect(node)

        resource = _safe_get(api, "/system/resource")
        version = resource[0].get("version") if resource else None

        pools: list[dict] = []
        for row in _safe_get(api, "/ip/pool"):
            ranges_raw = row.get("ranges") or ""
            pools.append(
                {
                    "name": row.get("name"),
                    "ranges": [r.strip() for r in ranges_raw.split(",") if r.strip()],
                    "comment": row.get("comment"),
                }
            )

        interfaces: list[dict] = []
        for row in _safe_get(api, "/interface"):
            # Descarta interfaces dinámicas (sesiones PPPoE por cliente, etc.):
            # son efímeras y no sirven para identificar el router puertas afuera.
            if row.get("dynamic") == "true":
                continue
            if (row.get("type") or "").lower() == "pppoe-in":
                continue
            interfaces.append(
                {
                    "name": row.get("name"),
                    "type": row.get("type"),
                    "mac_address": row.get("mac-address"),
                    "disabled": row.get("disabled") == "true",
                    "running": row.get("running") == "true",
                }
            )
        wg_ifaces = {
            i["name"] for i in interfaces if _is_wireguard(i.get("name"), i.get("type"))
        }

        addresses: list[dict] = []
        for row in _safe_get(api, "/ip/address"):
            addresses.append(
                {
                    "address": row.get("address"),
                    "interface": row.get("interface"),
                    "network": row.get("network"),
                }
            )

        # Topología L2/L3: interfaces VLAN y tabla ARP. Claves para deducir
        # automáticamente la relación nodo+vlan→OLT (uplink/management).
        vlans: list[dict] = []
        for row in _safe_get(api, "/interface/vlan"):
            vlans.append(
                {
                    "name": row.get("name"),
                    "interface": row.get("interface"),
                    "vlan_id": row.get("vlan-id"),
                    "comment": row.get("comment"),
                }
            )

        arp: list[dict] = []
        for row in _safe_get(api, "/ip/arp"):
            arp.append(
                {
                    "address": row.get("address"),
                    "mac_address": row.get("mac-address"),
                    "interface": row.get("interface"),
                    "comment": row.get("comment"),
                }
            )

        identities: list[str] = []
        for a in addresses:
            ip = (a.get("address") or "").split("/")[0].strip()
            if not ip:
                continue
            iface = (a.get("interface") or "").strip()
            if iface in wg_ifaces or _ip_in_ranges(ip, isp_ranges):
                identities.append(ip)
        identities = list(dict.fromkeys(identities))

        return {
            "ok": True,
            "detail": "Sondeo OK",
            "version": version,
            "pools": pools,
            "identities": identities,
            "interfaces": interfaces,
            "vlans": vlans,
            "arp": arp,
        }
    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:500]}
    finally:
        _disconnect(pool)


def apply_discovery(node, result: dict) -> None:
    """Aplica el resultado de un sondeo al nodo (no hace commit).

    Compartido entre el endpoint `/sync` y el job Celery de sync diario para
    no duplicar la lógica de persistencia.
    """
    node.last_sync_at = datetime.now(timezone.utc)
    node.last_sync_ok = result["ok"]
    node.last_sync_error = None if result["ok"] else result["detail"][:1000]
    if result["ok"]:
        node.routeros_version = result.get("version") or node.routeros_version
        node.pools = result.get("pools")
        node.identities = result.get("identities")
        node.interfaces = result.get("interfaces")
        node.vlans = result.get("vlans")
        node.arp = result.get("arp")
