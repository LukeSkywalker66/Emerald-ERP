"""Lookup MAC→FDB por OLT (Huawei/ZTE) para desambiguar la OLT de un cliente.

Dado el MAC del cliente (el `last_caller_id` del PPPoE), consulta la FDB de la OLT y
devuelve VLAN + ubicación (frame/slot/port/onu_id). Es la pieza **dirigida** que cierra
el join en routers multi-OLT: el llamador solo pasa las OLTs candidatas del router
(nunca se escanean todas).

Formatos relevados en campo:
- Huawei `display mac-address vlan <vlan>`:
    `477  -  gpon 0c84-0815-3dbd dynamic  0 /0 /2  50  1  100`
- ZTE `show mac`:
    `a8d4.e0d0.5a13   700   Dynamic   vport-1/4/1.1:1`
"""
from __future__ import annotations

import re
from typing import Optional

from src.olt.integration import _connect_transport
from src.olt.vendors import get_adapter

_MAC_RE = re.compile(
    r"\b(?:[0-9a-f]{4}[-.:][0-9a-f]{4}[-.:][0-9a-f]{4}|[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5})\b",
    re.IGNORECASE,
)

_HUAWEI_LINE_RE = re.compile(
    r"\b(?:gpon|eth)\s+([0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})\s+dynamic"
    r"\s+(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s+(\d+)\s+\d+\s+(\d{1,4})",
    re.IGNORECASE,
)

_ZTE_LINE_RE = re.compile(
    r"([0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})\s+(\d{1,4})\s+\w+\s+"
    r"vport-(\d+)/(\d+)/(\d+)\.(\d+):\d+",
    re.IGNORECASE,
)


def normalize_mac(raw: Optional[str]) -> Optional[str]:
    """Normaliza una MAC a 12 hex (`xxxxxxxxxxxx`) o None."""
    m = _MAC_RE.search(raw or "")
    if not m:
        return None
    digits = re.sub(r"[^0-9a-fA-F]", "", m.group(0)).lower()
    return digits if len(digits) == 12 else None


def _to_huawei(mac12: str) -> str:
    return "-".join(mac12[i : i + 4] for i in (0, 4, 8))


def _to_cisco(mac12: str) -> str:
    return ".".join(mac12[i : i + 4] for i in (0, 4, 8))


def _location(f: str, s: str, p: str, onu: Optional[str] = None) -> dict:
    return {"frame": f, "slot": s, "port": p, "onu_id": onu}


def _huawei_fdb(olt, mac12: str, vlan: Optional[int]) -> Optional[dict]:
    t, _method = _connect_transport(olt, get_adapter("huawei"))
    if t is None:
        return None
    try:
        t.send_command("enable")
        t.settle()
        # El line editor Huawei come los espacios alrededor del pipe `|`, así que
        # NO usamos `| include`. Consultamos por VLAN (acotado y confiable).
        out = t.send_command(f"display mac-address vlan {vlan}")
        for line in (out or "").splitlines():
            m = _HUAWEI_LINE_RE.search(line)
            if not m:
                continue
            if normalize_mac(m.group(1)) != mac12:
                continue
            return {
                "vlan": int(m.group(6)),
                # VPI en la FDB = ONT-ID (clave para `display ont info <f> <s> <p> <ontid>`).
                "location": _location(m.group(2), m.group(3), m.group(4), m.group(5)),
                "mac_type": "gpon" if "gpon" in line.lower() else "eth",
            }
    finally:
        t.close()
    return None


def _zte_fdb(olt, mac12: str) -> Optional[dict]:
    t, _method = _connect_transport(olt, get_adapter("zte"))
    if t is None:
        return None
    try:
        t.send_command("terminal length 0")
        out = t.send_command(f"show mac | include {_to_cisco(mac12)}")
        for line in (out or "").splitlines():
            m = _ZTE_LINE_RE.search(line)
            if not m:
                continue
            if normalize_mac(m.group(1)) != mac12:
                continue
            return {
                "vlan": int(m.group(2)),
                "location": _location(m.group(3), m.group(4), m.group(5), m.group(6)),
                "mac_type": "gpon",
            }
    finally:
        t.close()
    return None


def find_mac_in_fdb(olt, mac: str, vlan: Optional[int] = None) -> Optional[dict]:
    """Busca el MAC del cliente en la FDB de la OLT.

    Devuelve `{"vlan", "location", "mac_type"}` si está, o None.
    TP-Link no está implementado (Fase 2): hoy reside en routers de OLT única.
    """
    mac12 = normalize_mac(mac)
    if not mac12:
        return None
    vendor = (olt.vendor or "").strip().lower()
    try:
        if vendor == "zte":
            return _zte_fdb(olt, mac12)
        if vendor == "huawei":
            if vlan is None:
                return None
            return _huawei_fdb(olt, mac12, vlan)
    except Exception:
        return None
    return None


def _huawei_fdb_map(olt, vlan: int) -> dict:
    """Vuelca la FDB de una VLAN de la OLT a `{mac12: {vlan, location, mac_type}}`."""
    t, _method = _connect_transport(olt, get_adapter("huawei"))
    if t is None:
        return {}
    result: dict = {}
    try:
        t.send_command("enable")
        t.settle()
        t.send_command("scroll")  # MA5800: desactiva paging (---- More ----) de la sesión
        out = t.send_command(f"display mac-address vlan {vlan}")
        for line in (out or "").splitlines():
            m = _HUAWEI_LINE_RE.search(line)
            if not m:
                continue
            mac12 = normalize_mac(m.group(1))
            if not mac12:
                continue
            result[mac12] = {
                "vlan": int(m.group(6)),
                "location": _location(m.group(2), m.group(3), m.group(4), m.group(5)),
                "mac_type": "gpon" if "gpon" in line.lower() else "eth",
            }
    finally:
        t.close()
    return result


def _zte_fdb_map(olt) -> dict:
    """Vuelca la FDB completa de la OLT ZTE a `{mac12: {vlan, location, mac_type}}`."""
    t, _method = _connect_transport(olt, get_adapter("zte"))
    if t is None:
        return {}
    result: dict = {}
    try:
        t.send_command("terminal length 0")
        out = t.send_command("show mac")
        for line in (out or "").splitlines():
            m = _ZTE_LINE_RE.search(line)
            if not m:
                continue
            mac12 = normalize_mac(m.group(1))
            if not mac12:
                continue
            result[mac12] = {
                "vlan": int(m.group(2)),
                "location": _location(m.group(3), m.group(4), m.group(5), m.group(6)),
                "mac_type": "gpon",
            }
    finally:
        t.close()
    return result


def _field(out: str, key: str) -> Optional[str]:
    m = re.search(rf"{key}\s*:\s*(\S+)", out or "", re.IGNORECASE)
    return m.group(1).strip() if m else None


def _zte_ont_info_via(t, location: dict) -> Optional[dict]:
    """Lee serial/modelo ZTE usando un transporte YA abierto (para batch)."""
    loc = (
        f"gpon_onu-{location.get('frame')}/{location.get('slot')}/"
        f"{location.get('port')}:{location.get('onu_id')}"
    )
    out = t.send_command(f"show gpon onu detail-info {loc}")
    serial = _field(out, "Serial number")
    if not serial:
        return None
    return {"serial_number": serial, "ont_model": _field(out, "Type")}


def _zte_ont_info(olt, location: dict) -> Optional[dict]:
    t, _method = _connect_transport(olt, get_adapter("zte"))
    if t is None:
        return None
    try:
        t.send_command("terminal length 0")
        return _zte_ont_info_via(t, location)
    finally:
        t.close()


def _huawei_ont_info_via(t, location: dict) -> Optional[dict]:
    """Serial directo Huawei usando un transporte YA abierto (para batch).

    El ONT-ID llega en `location["onu_id"]` (el VPI de la FDB = ONT-ID).
    """
    if not location or not location.get("onu_id"):
        return None
    out = t.send_command(
        f"display ont info {location.get('frame')} {location.get('slot')} "
        f"{location.get('port')} {location.get('onu_id')}"
    )
    # SN: 48575443655EAF81 (HWTC-655EAF81) → normalizamos a HWTC655EAF81
    m = re.search(r"SN\s*:\s*\S+\s*\((\S+)\)", out or "", re.IGNORECASE)
    if not m:
        return None
    serial = re.sub(r"[^0-9A-Za-z]", "", m.group(1)).upper()
    if not serial:
        return None
    return {"serial_number": serial, "ont_model": None}


def _huawei_ont_info(olt, location: dict) -> Optional[dict]:
    """Serial directo Huawei: `display ont info <f> <s> <p> <ont-id>` → SN."""
    if not location or not location.get("onu_id"):
        return None
    t, _method = _connect_transport(olt, get_adapter("huawei"))
    if t is None:
        return None
    try:
        t.send_command("enable")
        t.settle()
        return _huawei_ont_info_via(t, location)
    finally:
        t.close()


def read_ont_by_location(olt, location: dict) -> Optional[dict]:
    """Lee serial/modelo de una ONT por su ubicación (frame/slot/port/onu_id).

    Devuelve `{"serial_number", "ont_model"}` o None. Usado on-demand (no en batch).
    """
    if not location or not location.get("port"):
        return None
    vendor = (olt.vendor or "").strip().lower()
    try:
        if vendor == "zte":
            return _zte_ont_info(olt, location)
        if vendor == "huawei":
            return _huawei_ont_info(olt, location)
    except Exception:
        return None
    return None


def location_key(location: Optional[dict]) -> Optional[str]:
    """Clave estable de una ubicación (frame/slot/port/onu_id) para matchear en memoria."""
    if not location:
        return None
    return "/".join(str(location.get(k) or "") for k in ("frame", "slot", "port", "onu_id"))


def read_onts_by_location_batch(olt, locations: list) -> dict:
    """Lee serial/modelo de varias ONTs con UNA sola conexión CLI.

    Devuelve `{location_key: {"serial_number", "ont_model"}}`. Reutiliza los comandos
    verificados por vendor (`show gpon onu detail-info` / `display ont info`), abriendo
    una única sesión por OLT (evita SSH por cliente en el job nocturno).
    """
    vendor = (olt.vendor or "").strip().lower()
    if vendor not in ("huawei", "zte"):
        return {}
    adapter = get_adapter(vendor)
    t, _method = _connect_transport(olt, adapter)
    if t is None:
        return {}
    if vendor == "huawei":
        reader = _huawei_ont_info_via
        setup = ("enable",)
    else:
        reader = _zte_ont_info_via
        setup = ("terminal length 0",)
    result: dict = {}
    try:
        for cmd in setup:
            t.send_command(cmd)
            t.settle()
        for loc in locations:
            if not loc:
                continue
            key = location_key(loc)
            if key is None or key in result:
                continue
            try:
                info = reader(t, loc)
            except Exception:
                info = None
            if info:
                result[key] = info
    finally:
        t.close()
    return result


def load_fdb_map(olt, vlan: Optional[int] = None) -> dict:
    """Vuelca la FDB de la OLT a un mapa `{mac12: {vlan, location, mac_type}}`.

    Pensado para el job nocturno: se vuelca UNA vez por OLT candidata y se matchean
    todos los clientes del router contra el mapa (sin abrir SSH por cliente).
    Huawei requiere `vlan` (consulta acotada); ZTE vuelca `show mac` completo.
    """
    vendor = (olt.vendor or "").strip().lower()
    try:
        if vendor == "zte":
            return _zte_fdb_map(olt)
        if vendor == "huawei" and vlan is not None:
            return _huawei_fdb_map(olt, vlan)
    except Exception:
        return {}
    return {}


# ───────────────────────── Huawei ONT table (bulk) ─────────────────────────

# `display ont info <frame> all` → una fila por ONT:
#   F/S/P   ONT         SN         Control  Run     Config  Match  Protect
#           ID                     flag     state   state   state  side
#   0/ 1/0    0  5A544547D8EB4278  active   online  normal  match  no
_HUAWEI_ONT_ROW_RE = re.compile(
    r"(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s+(\d+)\s+([0-9A-Fa-f]{16})\s+\S+\s+(online|offline)\b",
    re.IGNORECASE,
)


def _huawei_hex_serial(hex16: str) -> str:
    """Decodifica el SN de 16 hex de Huawei a `VENDORXXXXXXXX`.

    Ej.: `4857544318085FA6` → `HWTC18085FA6`; `54504C47B5565238` → `TPLGB5565238`.
    """
    raw = (hex16 or "").strip()
    if len(raw) != 16:
        return raw.upper()
    try:
        prefix = bytes.fromhex(raw[:8]).decode("ascii", errors="ignore")
    except ValueError:
        prefix = ""
    if prefix and len(prefix) == 4 and prefix.isalnum():
        return (prefix + raw[8:]).upper()
    return raw.upper()


def load_huawei_ont_table(olt, frame: int = 0) -> dict:
    """Vuelca `display ont info <frame> all` → `{(frame,slot,port,ont_id): {serial_number, run_state}}`.

    Es el comando BULK de Huawei: una sola llamada devuelve TODAS las ONTs del frame
    (serial + estado), evitando `display ont info <f> <s> <p> <ont-id>` por ONT.
    """
    t, _method = _connect_transport(olt, get_adapter("huawei"))
    if t is None:
        return {}
    result: dict = {}
    try:
        t.send_command("enable")
        t.settle()
        t.send_command("scroll")  # MA5800: desactiva paging (---- More ----) de la sesión
        out = t.send_command(f"display ont info {frame} all")
        out = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out or "")
        for line in out.splitlines():
            m = _HUAWEI_ONT_ROW_RE.search(line)
            if not m:
                continue
            f, s, p, onu = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
            result[(f, s, p, onu)] = {
                "serial_number": _huawei_hex_serial(m.group(5)),
                "run_state": (m.group(6) or "").lower(),
            }
    finally:
        t.close()
    return result


# ───────────────────────── ZTE ONT table (bulk) ─────────────────────────

# `show gpon onu baseinfo gpon_olt-<f>/<s>/<p>` → una fila por ONT del puerto PON:
#   OnuIndex            Type        Mode    AuthInfo                State
#   gpon_onu-1/4/1:1    EG8021V5    sn      SN:HWTCDCA898B1         ready
#   gpon_onu-1/4/1:2    EG8021V5    sn      SN:HWTCA4690BB1         ready
#   gpon_onu-1/4/1:3    F670LV9.0   sn      SN:ZTEGD6D14291         ready
_ZTE_BASEINFO_ROW_RE = re.compile(
    r"gpon_onu-(\d+)/(\d+)/(\d+):(\d+)\s+(\S+)\s+\S+\s+SN:(\S+)\s+(\S+)",
    re.IGNORECASE,
)


def load_zte_ont_table(olt, ports: list) -> dict:
    """Vuelca `show gpon onu baseinfo gpon_olt-<f>/<s>/<p>` → `{(f,s,p,onu): {serial_number, ont_model}}`.

    Es el comando BULK de ZTE: una llamada por puerto PON devuelve TODAS las ONTs del
    puerto (OnuIndex + Type + AuthInfo SN + State), evitando `show gpon onu detail-info`
    por ONT. El serial ya viene ASCII (`SN:HWTCDCA898B1`), sin decodificar hex.
    `ports` = lista de tuplas `(frame, slot, port)` distintas a consultar.
    """
    t, _method = _connect_transport(olt, get_adapter("zte"))
    if t is None:
        return {}
    result: dict = {}
    try:
        t.send_command("terminal length 0")
        t.settle()
        for f, s, p in ports:
            out = t.send_command(f"show gpon onu baseinfo gpon_olt-{f}/{s}/{p}")
            out = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out or "")
            for line in out.splitlines():
                m = _ZTE_BASEINFO_ROW_RE.search(line)
                if not m:
                    continue
                key = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
                result[key] = {
                    "serial_number": m.group(6),
                    "ont_model": m.group(5),
                }
    finally:
        t.close()
    return result
