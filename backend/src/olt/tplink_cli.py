"""Lector CLI (telnet/SSH) para OLTs TP-Link GPON (DS-P7001-04 y similares).

Las TP-Link de la flota no exponen una MIB SNMP estándar de GPON (por eso no hay
fallback a SmartOLT), de modo que el estado por ONU se lee por CLI, tipo BDCOM:

- `enable`, `terminal length 0`
- `show running-config`  → mapa serial → (pon, onu)
- `show ont wan 1/0/{pon} {onu}`           → usuario PPPoE + modo (ROUTER/BRIDGE)
- `show ont optical-info 1/0/{pon} {onu}`  → potencia óptica / temperatura (best-effort)

Los regex se portan de la herramienta de migración histórica
(`reference/olt-omci/herramienta-propia/provision_onus/migration_bdcom.py`).
"""
from __future__ import annotations

import re
from typing import Optional

from src.olt.transport import SshTransport, TelnetTransport
from src.utils.crypto import decrypt_secret

_TPLINK_VENDORS = {"tplink", "tp-link", "tp_link", "ds-p7001"}


def is_tplink(vendor: Optional[str]) -> bool:
    return (vendor or "").strip().lower() in _TPLINK_VENDORS


def _normalize_sn(sn: Optional[str]) -> str:
    s = (sn or "").strip().upper()
    return re.sub(r"[-:.\s]", "", s)


# ───────────────────────── running-config → {(pon, onu): info} ─────────────────────────

_RE_INT_PHYS = [
    re.compile(r"^\s*interface\s+GPON0/(\d+)\s*$", re.IGNORECASE),
    re.compile(r"^\s*interface\s+GPON\s+\d+/\d+/(\d+)\s*$", re.IGNORECASE),
]
_RE_INT_LOG = [
    re.compile(r"^\s*interface\s+GPON0/(\d+):(\d+)\s*$", re.IGNORECASE),
    re.compile(r"^\s*interface\s+GPON\s+\d+/\d+/(\d+):(\d+)\s*$", re.IGNORECASE),
]
_RE_BIND_BDCOM = re.compile(r"\bgpon\s+bind-onu\s+sn\s+(\S+)\s+(\d+)\b", re.IGNORECASE)
_RE_BIND_A = re.compile(
    r"\b(?:onu|ont)\s+add\s+(\d+)\s+sn\s+(\S+)\s+ont-lineprofile-id\s+(\d+)\s+ont-srvprofile-id\s+(\d+)",
    re.IGNORECASE,
)
_RE_BIND_B = re.compile(
    r"\b(?:onu|ont)\s+add\s+sn\s+(\S+)\s+(\d+)\s+ont-lineprofile-id\s+(\d+)\s+ont-srvprofile-id\s+(\d+)",
    re.IGNORECASE,
)
_RE_BIND_SN_AUTH = re.compile(
    r"\b(?:onu|ont)\s+add\s+(\d+)\s+sn-auth\s+(\S+)\s+ont-lineprofile-id\s+(\d+)\s+ont-srvprofile-id\s+(\d+)",
    re.IGNORECASE,
)
_RE_MODEL = [
    re.compile(r"\bgpon\s+onu\s+model-id\s+(\S+)\b", re.IGNORECASE),
    re.compile(r"\b(?:onu|ont)\s+model(?:-id)?\s+(\S+)\b", re.IGNORECASE),
]

# MAC table por VLAN: `c4:16:88:b3:92:0e  300  Gpon1/0/2dynamic  aging`
# (el puerto `Gpon1/0/{pon}` y el tipo `dynamic` se concatenan; TP-Link solo da
# granularidad de puerto PON, NO de ONU).
_TP_MAC_ROW_RE = re.compile(
    r"^\s*([0-9a-f]{2}(?::[0-9a-f]{2}){5})\s+\d+\s+(?:Gpon\d+/\d+/(\d+)|Te\d+/\d+/\d+)",
    re.IGNORECASE,
)


def _infer_mode(lineprofile_id: Optional[str], line: str = "") -> str:
    line_lower = (line or "").lower()
    if "flow-mapping-default" in line_lower:
        return "BRIDGE"
    try:
        num = int(str(lineprofile_id or "").strip())
    except (TypeError, ValueError):
        return ""
    return "BRIDGE" if num == 0 else "ROUTER"


def _parse_running_config(text: str) -> dict:
    """Parsea `show running-config` de TP-Link → {(pon, onu): {sn, ont_model, ont_mode}}."""
    data: dict = {}
    current_pon: Optional[int] = None
    current_logical: Optional[int] = None

    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        line_lower = line.lower()

        matched_physical = False
        for pattern in _RE_INT_PHYS:
            m = pattern.match(line)
            if m:
                current_pon = int(m.group(1))
                current_logical = None
                matched_physical = True
                break
        if matched_physical:
            continue

        matched_logical = False
        for pattern in _RE_INT_LOG:
            m = pattern.match(line)
            if m:
                current_pon = int(m.group(1))
                current_logical = int(m.group(2))
                key = (current_pon, current_logical)
                data.setdefault(key, {"sn": "", "ont_model": "", "ont_mode": "BRIDGE"})
                matched_logical = True
                break
        if matched_logical:
            continue

        m = _RE_BIND_BDCOM.search(line)
        if m and current_pon is not None:
            key = (current_pon, int(m.group(2)))
            data.setdefault(key, {"sn": "", "ont_model": "", "ont_mode": ""})
            data[key]["sn"] = _normalize_sn(m.group(1))
            continue

        for pattern, order in ((_RE_BIND_A, "id_sn"), (_RE_BIND_B, "sn_id"), (_RE_BIND_SN_AUTH, "id_sn")):
            m = pattern.search(line)
            if not m or current_pon is None:
                continue
            if order == "id_sn":
                onu_id, sn, lineprofile = int(m.group(1)), m.group(2), m.group(3)
            else:
                sn, onu_id, lineprofile = m.group(1), int(m.group(2)), m.group(3)
            key = (current_pon, onu_id)
            data.setdefault(key, {"sn": "", "ont_model": "", "ont_mode": ""})
            data[key]["sn"] = _normalize_sn(sn)
            inferred = _infer_mode(lineprofile, line)
            if inferred:
                data[key]["ont_mode"] = inferred
            break

        for pattern in _RE_MODEL:
            m = pattern.search(line)
            if m and current_pon is not None and current_logical is not None:
                key = (current_pon, current_logical)
                data.setdefault(key, {"sn": "", "ont_model": "", "ont_mode": ""})
                data[key]["ont_model"] = m.group(1).strip()
                break

        if current_pon is not None and current_logical is not None:
            key = (current_pon, current_logical)
            data.setdefault(key, {"sn": "", "ont_model": "", "ont_mode": ""})
            if not data[key].get("ont_mode"):
                if "flow-mapping-default-hgu" in line_lower or " veip" in line_lower:
                    data[key]["ont_mode"] = "ROUTER"

    return data


# ───────────────────────── `show ont wan` parsing ─────────────────────────

_RE_PPPOE = [
    re.compile(r"pppoe\s+username\s*[:=]\s*(\S+)", re.IGNORECASE),
    re.compile(r"username\s*[:=]\s*(\S+)", re.IGNORECASE),
    re.compile(r"user\s*name\s*[:=]\s*(\S+)", re.IGNORECASE),
    re.compile(r"account\s*[:=]\s*(\S+)", re.IGNORECASE),
]


def _extract_pppoe(text: str) -> str:
    matches = []
    for line in (text or "").splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        for pattern in _RE_PPPOE:
            m = pattern.search(line_clean)
            if m:
                value = (m.group(1) or "").strip().strip('"').strip("'")
                if value and value.lower() not in {"-", "n/a", "none"}:
                    matches.append(value)
    return matches[-1] if matches else ""


def _extract_mode(text: str) -> str:
    has_router = False
    has_bridge = False
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if "connection type" in lower:
            parts = line.split(":", 1)
            value = parts[1].strip().lower() if len(parts) > 1 else ""
            if "bridge" in value:
                has_bridge = True
            if any(k in value for k in ("pppoe", "dynamic", "static", "ipoe", "dhcp")):
                has_router = True
    if has_router:
        return "ROUTER"
    if has_bridge:
        return "BRIDGE"
    lower = (text or "").lower()
    if "pppoe" in lower or "route" in lower or "routing" in lower:
        return "ROUTER"
    if "bridge" in lower or "bridging" in lower:
        return "BRIDGE"
    return ""


# ───────────────────────── `show ont optical-info` parsing (best-effort) ─────────────────────────

# Formato A (DS-P7001-08): tabla columnar.
#   NO. PON ID ONU ID SERIAL NUMBER ONLINE STATUS ACTIVE STATUS RX(dBm) TX(dBm) VCC(mV) BIAS(mA) TEMP(C)
#   1   7      0      TPLG-8BDDE71A  offline        inactive       -      -      -      -        -
_RE_OPTICAL_ROW = re.compile(
    r"^\s*\d+\s+\d+\s+\d+\s+\S+\s+(?P<online>\S+)\s+(?P<active>\S+)\s+"
    r"(?P<rx>\S+)\s+(?P<tx>\S+)\s+(?P<vcc>\S+)\s+(?P<bias>\S+)\s+(?P<temp>\S+)\s*$"
)

# Formato B (otras TP-Link/BDCOM): clave: valor.
_RE_RX = re.compile(r"rx\s*(?:optical\s*)?power\s*[:=]?\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_TX = re.compile(r"tx\s*(?:optical\s*)?power\s*[:=]?\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_TEMP = re.compile(r"temperature\s*[:=]?\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_DIST = re.compile(r"distance\s*[:=]?\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE)
_RE_STATE = re.compile(r"\b(online|offline|up|down)\b", re.IGNORECASE)


def _num_or_none(value: str) -> Optional[float]:
    v = (value or "").strip()
    if v in ("", "-", "--", "N/A", "n/a"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _parse_optical(text: str) -> dict:
    result: dict = {
        "rx_power_dbm": None,
        "tx_power_dbm": None,
        "optical_temp_c": None,
        "distance_m": None,
        "onu_state": None,
    }
    # 1) Tabla columnar (DS-P7001-08).
    for line in (text or "").splitlines():
        m = _RE_OPTICAL_ROW.match(line.strip())
        if not m:
            continue
        result["rx_power_dbm"] = _num_or_none(m.group("rx"))
        result["tx_power_dbm"] = _num_or_none(m.group("tx"))
        result["optical_temp_c"] = _num_or_none(m.group("temp"))
        state = (m.group("online") or "").lower()
        if state:
            result["onu_state"] = "online" if state == "online" else "offline"
        break

    # 2) Fallback clave: valor (otras TP-Link/BDCOM).
    if result["rx_power_dbm"] is None and result["tx_power_dbm"] is None:
        for line in (text or "").splitlines():
            m = _RE_RX.search(line)
            if m:
                result["rx_power_dbm"] = float(m.group(1))
            m = _RE_TX.search(line)
            if m:
                result["tx_power_dbm"] = float(m.group(1))
            m = _RE_TEMP.search(line)
            if m:
                result["optical_temp_c"] = float(m.group(1))
            m = _RE_DIST.search(line)
            if m:
                result["distance_m"] = float(m.group(1))
            m = _RE_STATE.search(line)
            if m and result["onu_state"] is None:
                state = m.group(1).lower()
                result["onu_state"] = "online" if state in ("online", "up") else "offline"
    return result


# ───────────────────────── `show ont info gpon` parsing ─────────────────────────

# Formato (DS-P7001-08):
#     PON ONU SERIAL        ONLINE  ADMIN       ACTIVE   CONFIG  MATCH    LINE    SERVICE
# NO.  ID  ID  NUMBER        STATUS  STATUS      STATUS   STATUS  STATUS   PROFILE PROFILE
# 1    1   0   HWTC-103A2FAB offline activated   inactive failed  mismatch 10      0
_RE_ONT_INFO_ROW = re.compile(
    r"^\s*\d+\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$",
    re.IGNORECASE,
)


def _parse_ont_info(text: str) -> list[dict]:
    """Parsea `show ont info gpon <rango>` → lista de ONTs (serial + estado + ubicación)."""
    rows: list[dict] = []
    for line in (text or "").splitlines():
        m = _RE_ONT_INFO_ROW.match(line)
        if not m:
            continue
        rows.append({
            "pon_port": int(m.group(1)),
            "onu_id": int(m.group(2)),
            "serial_number": _normalize_sn(m.group(3)),
            "online": (m.group(4) or "").lower(),
            "admin_status": (m.group(5) or "").lower(),
            "active_status": (m.group(6) or "").lower(),
            "config_status": (m.group(7) or "").lower(),
            "match_status": (m.group(8) or "").lower(),
            "line_profile": m.group(9),
            "service_profile": m.group(10),
        })
    return rows


# `show ont version` → serial + EQUIP ID (modelo). Es la fuente del modelo por ONU:
#   NO. PON ONU SERIAL        ONLINE  ACTIVE  VENDOR EQUIP      PRODUCT ...
#   1   2   1  TPLG-8BDDE715 online  active  TPLG   TX-6610    26467  ...
#   2   2   10 TPLG-B5564130 online  active  TPLG   XN020-G3   340    ...
_RE_ONT_VERSION_ROW = re.compile(
    r"^\s*\d+\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)",
    re.IGNORECASE,
)


def _parse_ont_version(text: str) -> list[dict]:
    """Parsea `show ont version` → [{pon_port, onu_id, serial_number, model, online, active}]."""
    rows: list[dict] = []
    for line in (text or "").splitlines():
        m = _RE_ONT_VERSION_ROW.match(line)
        if not m:
            continue
        model = m.group(7)
        rows.append({
            "pon_port": int(m.group(1)),
            "onu_id": int(m.group(2)),
            "serial_number": _normalize_sn(m.group(3)),
            "online": (m.group(4) or "").lower(),
            "active": (m.group(5) or "").lower(),
            "vendor": m.group(6),
            "model": "" if model == "-" else model,
        })
    return rows


# ───────────────────────── reader ─────────────────────────


class TplinkCliReader:
    """Consulta una ONT TP-Link por CLI (read-only)."""

    def __init__(self, olt):
        self.olt = olt
        self._transport = None
        self._method = None

    def _connect(self) -> bool:
        if self._transport is not None and self._transport.connected:
            return True
        olt = self.olt
        telnet_pass = decrypt_secret(olt.telnet_password_enc)
        ssh_pass = decrypt_secret(olt.ssh_password_enc)
        for name, t in (
            (
                "telnet",
                TelnetTransport(
                    olt.host, olt.telnet_username, telnet_pass, olt.telnet_port,
                    command_terminator="\r\n", login_terminator="\r\n",
                ),
            ),
            (
                "ssh",
                SshTransport(
                    olt.host, olt.ssh_username, ssh_pass, olt.ssh_port,
                    command_terminator="\r\n", login_terminator="\r\n",
                ),
            ),
        ):
            if t.connect():
                self._transport = t
                self._method = name
                return True
            t.close()
        return False

    def _send(self, command: str) -> str:
        if self._transport is None:
            return ""
        return (self._transport.send_command(command) or "").strip()

    def _enable(self) -> None:
        # `terminal length 0` solo funciona en prompt exec (`#`), NO en `(config)#`.
        # `enable` sube a exec; en lecturas nunca entramos a config mode.
        self._send("enable")
        self._send("terminal length 0")

    def read_ont(self, serial: str) -> dict:
        """Estado en vivo de una ONT por serial (running-config + show ont wan + optical-info)."""
        if not self._connect():
            return {"found": False, "detail": "Sin conexión CLI a la OLT (telnet/SSH)"}

        try:
            self._enable()
            cfg = self._send("show running-config")
            mapa = _parse_running_config(cfg)

            target = _normalize_sn(serial)
            key = None
            for k, v in mapa.items():
                if _normalize_sn(v.get("sn")) == target:
                    key = k
                    break
            if key is None:
                return {
                    "found": False,
                    "detail": f"Serial {serial} no encontrado en running-config de la OLT",
                }

            pon, onu = key
            wan = self._send(f"show ont wan 1/0/{pon} {onu}")
            pppoe = _extract_pppoe(wan)
            mode = _extract_mode(wan) or mapa[key].get("ont_mode") or ""

            optical = _parse_optical(self._send(f"show ont optical-info 1/0/{pon} {onu}"))

            return {
                "found": True,
                "pon_port": pon,
                "onu_id": onu,
                "rx_power_dbm": optical.get("rx_power_dbm"),
                "tx_power_dbm": optical.get("tx_power_dbm"),
                "optical_temp_c": optical.get("optical_temp_c"),
                "distance_m": optical.get("distance_m"),
                "onu_state": optical.get("onu_state") or "online",
                "pppoe_user": pppoe,
                "ont_mode": mode,
                "onu_model": mapa[key].get("ont_model") or "",
                "wan_raw": wan[:2000],
            }
        finally:
            self.close()

    def read_ont_by_pppoe(self, pppoe: str) -> dict:
        """Reverse lookup de ONT por usuario PPPoE (para PPPoE sin ISPCube ni serial).

        La running-config no expone el PPPoE; se escanea `show ont wan` ONT por ONT
        hasta encontrar coincidencia y luego se lee la óptica. Es O(N) y on-demand.
        """
        target = (pppoe or "").strip().lower()
        if not target:
            return {"found": False, "detail": "PPPoE vacío"}
        if not self._connect():
            return {"found": False, "detail": "Sin conexión CLI a la OLT (telnet/SSH)"}

        try:
            self._enable()
            cfg = self._send("show running-config")
            mapa = _parse_running_config(cfg)

            for pon, onu in sorted(mapa.keys()):
                wan = self._send(f"show ont wan 1/0/{pon} {onu}")
                if _extract_pppoe(wan).strip().lower() == target:
                    optical = _parse_optical(self._send(f"show ont optical-info 1/0/{pon} {onu}"))
                    return {
                        "found": True,
                        "pon_port": pon,
                        "onu_id": onu,
                        "serial_number": (mapa[(pon, onu)].get("sn") or ""),
                        "rx_power_dbm": optical.get("rx_power_dbm"),
                        "tx_power_dbm": optical.get("tx_power_dbm"),
                        "optical_temp_c": optical.get("optical_temp_c"),
                        "distance_m": optical.get("distance_m"),
                        "onu_state": optical.get("onu_state") or "online",
                        "pppoe_user": target,
                        "ont_mode": _extract_mode(wan) or mapa[(pon, onu)].get("ont_mode") or "",
                        "onu_model": mapa[(pon, onu)].get("ont_model") or "",
                        "wan_raw": wan[:2000],
                    }

            return {"found": False, "detail": f"PPPoE {pppoe} no encontrado en running-config/wan de la OLT"}
        finally:
            self.close()

    def harvest_pppoe_serial(self, pppoes: set[str], pon_ports: int = 8) -> dict:
        """Cosecha serial/modelo por PPPoE con UNA sesión CLI.

        Devuelve `{pppoe: {"serial_number", "ont_model", "pon_port", "onu_id"}}`.
        Usa el inventario (`show ont info gpon`) para serial + estado online, y escanea
        `show ont wan` SOLO de las ONTs online (evita recorrer 500+ ONTs registradas).
        La MAC de la ONT ya llega por `ppp_secrets.last_caller_id` (Mikrotik); acá se
        cosecha el serial, que es lo que identifica la ONT en el inventario.
        """
        targets = {p.strip().lower() for p in pppoes if p and p.strip()}
        if not targets:
            return {}
        if not self._connect():
            return {}
        try:
            self._enable()
            inventory = _parse_ont_info(self._send(f"show ont info gpon 1/0/1-{pon_ports}"))
            online = [r for r in inventory if r.get("online") == "online"]
            if not online:
                return {}
            # Modelo por (pon, onu) desde running-config (el inventario no trae modelo).
            mapa = _parse_running_config(self._send("show running-config"))
            result: dict = {}
            for r in online:
                wan = self._send(f"show ont wan 1/0/{r['pon_port']} {r['onu_id']}")
                pppoe = _extract_pppoe(wan).strip().lower()
                if pppoe and pppoe in targets:
                    info = mapa.get((r["pon_port"], r["onu_id"]), {})
                    result[pppoe] = {
                        "serial_number": r["serial_number"],
                        "ont_model": info.get("ont_model") or "",
                        "pon_port": r["pon_port"],
                        "onu_id": r["onu_id"],
                    }
                    if len(result) >= len(targets):
                        break
            return result
        finally:
            self.close()

    def read_ont_inventory(self, pon_ports: int = 8) -> list[dict]:
        """Inventario completo de ONTs (serial + estado) vía `show ont info gpon`.

        Devuelve lista de dicts {pon_port, onu_id, serial_number, online, ...}.
        Base del próximo release: enumerar TODAS las ONTs (online y offline) para
        distinguir `en cliente` / `depósito` / `baja`.
        """
        if not self._connect():
            return []
        try:
            self._enable()
            rows = _parse_ont_info(self._send(f"show ont info gpon 1/0/1-{pon_ports}"))
            if rows:
                return rows
            # Fallback puerto a puerto si el rango no está soportado.
            result: list[dict] = []
            for p in range(1, pon_ports + 1):
                parsed = _parse_ont_info(self._send(f"show ont info gpon 1/0/{p}"))
                if parsed:
                    result.extend(parsed)
            return result
        finally:
            self.close()

    def read_mac_and_ont_inventory(self, vlan: int, pon_ports: int = 8):
        """Una sesión: FDB de la VLAN + inventario con modelo (`show ont version`).

        Devuelve `(mac_table, inventory)` con `mac_table = {mac12: pon_port}` e
        `inventory` = lista de dicts {pon_port, onu_id, serial_number, model, online}.
        """
        if not self._connect():
            return {}, []
        try:
            self._enable()
            mac_table: dict = {}
            for line in (self._send(f"show mac address-table vlan {vlan}") or "").splitlines():
                m = _TP_MAC_ROW_RE.match(line)
                if m and m.group(2):
                    mac_table[m.group(1).replace(":", "").lower()] = int(m.group(2))
            inventory = _parse_ont_version(self._send(f"show ont version 1/0/1-{pon_ports}"))
            if not inventory:
                inventory = []
                for p in range(1, pon_ports + 1):
                    parsed = _parse_ont_version(self._send(f"show ont version 1/0/{p}"))
                    if parsed:
                        inventory.extend(parsed)
            return mac_table, inventory
        finally:
            self.close()

    def resolve_bridge_onts(self, macs: set[str], vlan: int = 300, pon_ports: int = 8) -> dict:
        """Resuelve las ONTs BRIDGE de varios clientes por su MAC con UNA sola sesión CLI.

        TP-Link no expone MAC→ONU (la MAC table solo da puerto PON). Heurística:
        1) `show mac address-table vlan <vlan>` (1 llamada) → {mac12: puerto PON}.
        2) `show ont info` (online) + running-config (modo) → ONTs BRIDGE online por PON.
        3) Por MAC, si en su PON hay exactamente UNA BRIDGE online, es la ONT del cliente.
        Devuelve `{mac12: {serial_number, ont_model, pon_port, onu_id}}`.
        """
        mac12_set = {re.sub(r"[^0-9a-fA-F]", "", m or "").lower() for m in macs}
        mac12_set = {m for m in mac12_set if len(m) == 12}
        if not mac12_set or not self._connect():
            return {}
        try:
            self._enable()
            pon_by_mac: dict = {}
            for line in (self._send(f"show mac address-table vlan {vlan}") or "").splitlines():
                m = _TP_MAC_ROW_RE.match(line)
                if not m or not m.group(2):
                    continue
                mac12 = m.group(1).replace(":", "").lower()
                if mac12 in mac12_set and mac12 not in pon_by_mac:
                    pon_by_mac[mac12] = int(m.group(2))
            if not pon_by_mac:
                return {}
            inventory = _parse_ont_info(self._send(f"show ont info gpon 1/0/1-{pon_ports}"))
            mapa = _parse_running_config(self._send("show running-config"))
            online_by_pon: dict = {}
            for r in inventory:
                if r.get("online") != "online":
                    continue
                online_by_pon.setdefault(r["pon_port"], []).append(r)
            result: dict = {}
            for mac12, pon in pon_by_mac.items():
                # Preferimos la ÚNICA BRIDGE online del puerto; si no hay una única
                # online (o el flag online del firmware está desactualizado), caemos a
                # la ÚNICA BRIDGE del puerto. La MAC en la FDB ya prueba actividad
                # reciente del cliente por esa ONT.
                bridges = [
                    r for r in inventory
                    if r.get("pon_port") == pon
                    and (mapa.get((pon, r["onu_id"]), {}).get("ont_mode") or "").upper() == "BRIDGE"
                ]
                online_bridges = [r for r in bridges if r.get("online") == "online"]
                candidates = online_bridges if len(online_bridges) == 1 else bridges
                if len(candidates) != 1:
                    continue
                r = candidates[0]
                info = mapa.get((pon, r["onu_id"]), {})
                result[mac12] = {
                    "serial_number": r["serial_number"],
                    "ont_model": info.get("ont_model") or "",
                    "pon_port": pon,
                    "onu_id": r["onu_id"],
                }
            return result
        finally:
            self.close()

    def resolve_bridge_ont(self, mac: str, vlan: int = 300, pon_ports: int = 8) -> Optional[dict]:
        """Resuelve UNA ONT BRIDGE por su MAC (on-demand). Delega en el batch."""
        hits = self.resolve_bridge_onts({mac}, vlan=vlan, pon_ports=pon_ports)
        mac12 = re.sub(r"[^0-9a-fA-F]", "", mac or "").lower()
        return hits.get(mac12)

    def close(self) -> None:
        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:
                pass
            self._transport = None
