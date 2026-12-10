"""Lectura SNMP data-driven de ONTs usando perfiles de `olt_snmp_profiles`.

Correlaciona una ONT por su serial dentro de la tabla SNMP del vendor y lee
potencia óptica (rx/tx) y estado, usando los OIDs + unit/scale/enum del perfil.
"""
import re
import subprocess
from typing import Optional

SENTINEL = 2147483647  # valor "sin lectura" que devuelven las OLTs Huawei


def _snmpwalk(host: str, community: str, oid: str, version: str, port: int, timeout: int = 60) -> str:
    # `-On` fuerza OIDs numéricos (evita el prefijo MIB "iso." que corrompe el
    # cálculo del índice de columna). `snmpbulkwalk` (GetBulk) evita el timeout
    # con tablas de miles de ONUs; cae a `snmpwalk` si el binario no existe.
    for binary in ("snmpbulkwalk", "snmpwalk"):
        cmd = [binary, "-On", "-v", version, "-c", community, f"{host}:{port}", oid]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return proc.stdout or ""
        except subprocess.TimeoutExpired:
            return ""
        except FileNotFoundError:
            continue
    return ""


def _snmpget(host: str, community: str, oid: str, version: str, port: int, timeout: int = 20) -> str:
    cmd = ["snmpget", "-On", "-v", version, "-c", community, f"{host}:{port}", oid]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.stdout or ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def _normalize_oid(oid_part: str) -> str:
    """Devuelve el OID numérico (dotted) desde cualquier prefijo MIB.

    net-snmp imprime `iso.3.6.1...` (iso == 1) cuando no resuelve MIBs; si no
    normalizamos, el índice de columna queda corrido y el snmpget falla.
    Con `-On` la salida ya es numérica (`.1.3.6...`), pero conservamos el
    mapeo `iso.` → `1.` como red de seguridad.
    """
    oid_part = oid_part.strip()
    if oid_part.startswith("iso."):
        oid_part = "1." + oid_part[4:]
    oid_part = oid_part.lstrip(".")
    return oid_part


def _parse_row(line: str) -> Optional[tuple[str, str, str]]:
    """Devuelve (oid_completo, tipo, valor) de una línea snmpwalk/snmpget.

    Los valores STRING vienen entre comillas en net-snmp (`"HG8010H"`); se
    recortan para no arrastrarlas al detalle.
    """
    line = line.strip()
    if " = " not in line:
        return None
    oid_part, value_part = line.split(" = ", 1)
    oid_part = _normalize_oid(oid_part)
    if ": " in value_part:
        vtype, vval = value_part.split(": ", 1)
        vtype = vtype.strip()
        vval = vval.strip()
        if vtype.upper() == "STRING" and len(vval) >= 2 and vval[0] == '"' and vval[-1] == '"':
            vval = vval[1:-1]
        return oid_part, vtype, vval
    return oid_part, "STRING", value_part.strip()


def _hex_serial_forms(hex_value: str) -> list[str]:
    """Formas normalizadas del serial (hex8 completo y `HWTC` + hex4)."""
    clean = hex_value.replace(" ", "").replace(":", "").upper()
    forms = [clean]
    if len(clean) >= 8:
        try:
            ascii_prefix = bytes.fromhex(clean[:8]).decode("latin-1", "ignore")[:4]
            forms.append((ascii_prefix + clean[8:]).upper())
        except ValueError:
            pass
    return forms


def _normalize_target(serial: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", serial or "").upper()


def _to_int(vval: Optional[str]) -> Optional[int]:
    if vval is None:
        return None
    try:
        return int(vval)
    except (TypeError, ValueError):
        return None


def _to_scaled_float(vval: Optional[str], scale: float = 1) -> Optional[float]:
    """Convierte un INTEGER SNMP a float aplicando escala y descartando el sentinel."""
    n = _to_int(vval)
    if n is None or n == SENTINEL:
        return None
    return round(n * scale, 2)


def _to_dbm_offset(
    vval: Optional[str],
    scale: float = 0.002,
    offset: float = -30.0,
    sentinel: int = 65535,
) -> Optional[float]:
    """Potencia ZTE: `dBm = raw*scale + offset` (0.002 dBuW → dBm), 65535 = sin lectura."""
    n = _to_int(vval)
    if n is None or n == sentinel:
        return None
    return round(n * scale + offset, 2)


def _decode_hw_timestamp(hex_value: Optional[str]) -> Optional[str]:
    """Decodifica timestamps Huawei (Hex-STRING de 11 bytes).

    Formato: año(2B big-endian) mes día hora minuto segundo + 4 bytes extra.
    Ej: `07 EA 0B 02 0E 25 22 00 2D 03 00` → `2026-11-02 14:37:34`.
    """
    if not hex_value:
        return None
    clean = hex_value.replace(" ", "").replace(":", "")
    if len(clean) < 12:
        return None
    try:
        raw = bytes.fromhex(clean)
        year = int.from_bytes(raw[0:2], "big")
        month, day, hour, minute, second = raw[2], raw[3], raw[4], raw[5], raw[6]
        if not (2000 <= year <= 2100):
            return None
        return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"
    except (ValueError, IndexError):
        return None


class SnmpReader:
    """Lee ONTs vía SNMP usando el perfil data-driven de su vendor/modelo."""

    def __init__(self, host: str, community: str, version: str = "2c", port: int = 161):
        self.host = host
        self.community = community
        self.version = version
        self.port = port

    def read_ont(self, profile_oids: dict, serial_number: str) -> dict:
        result = {
            "serial": serial_number,
            "rx_power_dbm": None,
            "tx_power_dbm": None,
            "onu_state": None,
            "found": False,
            "raw": {},
            "extra": {},
        }

        serial_col = (profile_oids.get("onu_serial") or {}).get("oid")
        if not serial_col:
            return result

        target = _normalize_target(serial_number)
        walk = _snmpwalk(self.host, self.community, serial_col, self.version, self.port)

        matched_index = None
        for line in walk.splitlines():
            row = _parse_row(line)
            if not row:
                continue
            full_oid, vtype, vval = row
            if vtype.lower() not in ("hex-string", "string"):
                continue
            if target and target in _hex_serial_forms(vval):
                matched_index = full_oid[len(serial_col):].lstrip(".")
                result["raw"]["serial"] = vval
                break

        if matched_index is None:
            return result
        result["found"] = True

        def _get_col(col_key: str) -> Optional[str]:
            spec = profile_oids.get(col_key)
            if not isinstance(spec, dict):
                return None
            col = spec.get("oid")
            if not col:
                return None
            suffix = spec.get("index_suffix", "") or ""
            out = _snmpget(self.host, self.community, f"{col}.{matched_index}{suffix}", self.version, self.port)
            row = _parse_row(out.splitlines()[0]) if out.splitlines() else None
            if not row:
                return None
            _, _vtype, vval = row
            result["raw"][col_key] = vval
            return vval

        def _scale_of(col_key: str) -> float:
            spec = profile_oids.get(col_key) or {}
            return spec.get("scale", 1)

        def _power_of(col_key: str) -> Optional[float]:
            spec = profile_oids.get(col_key) or {}
            vval = _get_col(col_key)
            if spec.get("kind") == "zte_power":
                return _to_dbm_offset(
                    vval,
                    spec.get("scale", 0.002),
                    spec.get("offset", -30.0),
                    spec.get("sentinel", 65535),
                )
            return _to_scaled_float(vval, spec.get("scale", 1))

        result["rx_power_dbm"] = _power_of("onu_rx_power_dbm")
        result["tx_power_dbm"] = _power_of("onu_tx_power_dbm")

        state_val = _get_col("onu_status")
        if state_val is not None:
            enum = (profile_oids.get("onu_status") or {}).get("enum") or {}
            result["onu_state"] = enum.get(str(state_val), state_val)

        # Columnas extra data-driven: modelo, descripción, timestamps, temperatura...
        STANDARD_KEYS = {"onu_serial", "onu_status", "onu_rx_power_dbm", "onu_tx_power_dbm"}
        for key, spec in profile_oids.items():
            if key in STANDARD_KEYS or not isinstance(spec, dict):
                continue
            if not spec.get("oid"):
                continue
            vval = _get_col(key)
            kind = spec.get("kind")
            if kind == "hw_timestamp":
                parsed = _decode_hw_timestamp(vval)
            elif kind == "int":
                parsed = _to_int(vval)
            elif kind == "float":
                parsed = _to_scaled_float(vval, spec.get("scale", 1))
            else:
                parsed = vval if vval else None
            result["extra"][key] = parsed

        return result
