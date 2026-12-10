"""Cosecha de seriales/modelo de ONTs por OLT (job dedicado, no bloqueante).

Objetivo: poblar `pppoe_resolutions.serial_number` / `ont_model` para las conexiones
ya resueltas (`olt_id` no nulo) sin depender de SmartOLT. Cada OLT se visita UNA vez
por corrida con una única sesión CLI.

Vendors:
- ZTE / Huawei: MAC del cliente (`ppp_secrets.last_caller_id`) → FDB → ubicación → serial.
- TP-Link: `show running-config` (serial ↔ pon/onu) + scan `show ont wan` (pppoe ↔ pon/onu).
  La MAC de la ONT ya viene del Mikrotik (`last_caller_id`); acá se cosecha el serial.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict

from src.models.connection_resolution import PppoeResolution
from src.models.olt import Olt
from src.olt.mac_fdb import load_fdb_map, normalize_mac
from src.olt.tplink_cli import TplinkCliReader, is_tplink

logger = logging.getLogger(__name__)


def _harvest_by_mac(olt: Olt, macs: set[str], vlans: list[int]) -> dict:
    """Huawei/ZTE: FDB (1 dump) → ubicación → serial.

    Huawei usa el comando BULK `display ont info <frame> all` (1 llamada, todas las
    ONTs); ZTE usa el BULK `show gpon onu baseinfo gpon_olt-<f>/<s>/<p>` (1 llamada por
    puerto PON). Devuelve `{mac12: {"serial_number", "ont_model"}}`.
    """
    vendor = (olt.vendor or "").strip().lower()
    fdb_map: dict = {}
    if vendor == "zte":
        fdb_map = load_fdb_map(olt, vlan=None)
    elif vendor == "huawei":
        for vlan in (vlans or []):
            if vlan is None:
                continue
            fdb_map.update(load_fdb_map(olt, vlan=vlan))
    if not fdb_map:
        return {}

    mac_to_loc: dict = {}
    for mac in macs:
        mac12 = normalize_mac(mac)
        if not mac12 or mac12 in mac_to_loc:
            continue
        hit = fdb_map.get(mac12)
        if hit and hit.get("location"):
            mac_to_loc[mac12] = hit["location"]

    if not mac_to_loc:
        return {}

    if vendor == "huawei":
        # BULK: `display ont info <frame> all` → {(f,s,p,ont_id): serial}.
        from src.olt.mac_fdb import load_huawei_ont_table

        ont_table = load_huawei_ont_table(olt)
        result: dict = {}
        for mac12, loc in mac_to_loc.items():
            try:
                key = (
                    int(loc.get("frame") or 0),
                    int(loc.get("slot") or 0),
                    int(loc.get("port") or 0),
                    int(loc.get("onu_id") or 0),
                )
            except (TypeError, ValueError):
                continue
            info = ont_table.get(key)
            if info and info.get("serial_number"):
                result[mac12] = {"serial_number": info["serial_number"], "ont_model": None}
        return result

    # ZTE: BULK por puerto PON (`show gpon onu baseinfo gpon_olt-<f>/<s>/<p>`).
    from src.olt.mac_fdb import load_zte_ont_table

    ports: set = set()
    for loc in mac_to_loc.values():
        try:
            ports.add(
                (
                    int(loc.get("frame") or 0),
                    int(loc.get("slot") or 0),
                    int(loc.get("port") or 0),
                )
            )
        except (TypeError, ValueError):
            continue
    ont_table = load_zte_ont_table(olt, sorted(ports))
    result: dict = {}
    for mac12, loc in mac_to_loc.items():
        try:
            key = (
                int(loc.get("frame") or 0),
                int(loc.get("slot") or 0),
                int(loc.get("port") or 0),
                int(loc.get("onu_id") or 0),
            )
        except (TypeError, ValueError):
            continue
        info = ont_table.get(key)
        if info and info.get("serial_number"):
            result[mac12] = info
    return result


def _harvest_tplink_by_mac(olt: Olt, macs: set[str], vlan: int = 300) -> dict:
    """TP-Link ROUTER: correlación determinística MAC→serial (sin scan O(N)).

    Verificado 228/228 en campo: el serial de la ONT es los últimos 4 bytes de su MAC
    base, y la MAC WAN aprendida en la VLAN es `base + offset` (offset 0..7) en el
    último byte. Devuelve `{mac12: {serial_number, ont_model, pon_port, onu_id}}`.

    Las ONTs BRIDGE (TX-6610) quedan sin resolver: la MAC aprendida en la VLAN es la
    del router del cliente (no la de la ONT), así que la correlación no aplica. Esas
    se resuelven por PPPoE Circuit-ID, no por MAC.
    """
    mac_table, inventory = TplinkCliReader(olt).read_mac_and_ont_inventory(vlan)
    if not mac_table or not inventory:
        return {}
    serial_index: dict = {}
    for x in inventory:
        hexpart = re.sub(r"[^0-9A-F]", "", (x.get("serial_number") or "").upper())
        if len(hexpart) >= 8:
            serial_index.setdefault(hexpart[-8:], x)
    result: dict = {}
    for mac in macs:
        mac12 = normalize_mac(mac)
        if not mac12:
            continue
        pon = mac_table.get(mac12)
        if pon is None:
            continue
        last8 = int(mac12[-8:], 16)
        for off in range(8):
            cand = f"{(last8 - off) & 0xFFFFFFFF:08X}"
            x = serial_index.get(cand)
            if x and x.get("pon_port") == pon:
                result[mac12] = {
                    "serial_number": x["serial_number"],
                    "ont_model": x.get("model") or "",
                    "pon_port": x.get("pon_port"),
                    "onu_id": x.get("onu_id"),
                }
                break
    return result


def harvest_olt(olt: Olt, rows: list[PppoeResolution], vlans: list[int]) -> dict:
    """Cosecha seriales para las filas de una OLT y muta `serial_number`/`ont_model`.

    Devuelve `{"matched": int}` con la cantidad de filas actualizadas.
    """
    macs = {r.mac_address for r in rows if r.mac_address}
    matched = 0

    if is_tplink(olt.vendor):
        # TP-Link ROUTER: correlación MAC→serial determinística (1 sesión, sin scan O(N)).
        vlan = vlans[0] if vlans else 300
        by_mac = _harvest_tplink_by_mac(olt, macs, vlan=vlan)
        for r in rows:
            mac12 = normalize_mac(r.mac_address) if r.mac_address else None
            hit = by_mac.get(mac12) if mac12 else None
            if not hit or not hit.get("serial_number"):
                continue
            r.serial_number = hit["serial_number"]
            r.ont_model = hit.get("ont_model") or None
            r.ont_location = {
                "frame": None,
                "slot": None,
                "port": str(hit["pon_port"]),
                "onu_id": str(hit["onu_id"]),
            }
            matched += 1
    else:
        by_mac = _harvest_by_mac(olt, macs, vlans)
        for r in rows:
            mac12 = normalize_mac(r.mac_address) if r.mac_address else None
            hit = by_mac.get(mac12) if mac12 else None
            if not hit or not hit.get("serial_number"):
                continue
            r.serial_number = hit["serial_number"]
            r.ont_model = hit.get("ont_model") or None
            matched += 1

    return {"matched": matched}
