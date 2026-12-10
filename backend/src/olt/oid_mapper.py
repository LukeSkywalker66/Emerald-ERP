"""Mapeo de OIDs SNMP → perfil data-driven (`olt_snmp_profiles`).

Combina:
- una base conocida por vendor (Huawei relevado en campo: rx power, estado, serial);
- heurísticas sobre la salida de `snmpwalk` para vendors/modelos nuevos.

El perfil resultante usa claves semánticas + `unit`/`scale`/`enum`, y queda
marcado `unconfirmed` hasta que un operador lo valide.
"""
import re
import subprocess
from typing import Optional


# Base Huawei relevada en campo: columnas relativas a la raíz GPON-ONU.
HUAWEI_BASE = "1.3.6.1.4.1.2011.6.128.1.1.2"
HUAWEI_KNOWN = {
    "onu_serial": {"suffix": "43.1.3", "kind": "serial"},
    "onu_model": {"suffix": "43.1.8", "kind": "string"},
    "onu_description": {"suffix": "43.1.9", "kind": "string"},
    "onu_status": {"suffix": "46.1.15", "kind": "status", "enum": {"1": "online", "2": "offline"}},
    "onu_last_up_time": {"suffix": "46.1.22", "kind": "hw_timestamp"},
    "onu_last_down_time": {"suffix": "46.1.23", "kind": "hw_timestamp"},
    "onu_rx_power_dbm": {"suffix": "51.1.4", "kind": "rx_power"},
    "onu_tx_power_dbm": {"suffix": "51.1.5", "kind": "tx_power"},
    "onu_optical_temp_c": {"suffix": "51.1.1", "kind": "int"},
}

# Columnas a relevar en el discovery fraccionado (Huawei). Cada una se camina
# por separado para no saturar la OLT y para dar salida en vivo al UI.
HUAWEI_DISCOVERY_COLUMNS = [
    ("onu_serial", f"{HUAWEI_BASE}.43.1.3"),
    ("onu_status", f"{HUAWEI_BASE}.46.1.15"),
    ("onu_rx_power_dbm", f"{HUAWEI_BASE}.51.1.4"),
    ("onu_tx_power_dbm", f"{HUAWEI_BASE}.51.1.5"),
]

# Base ZTE ZXAN C600/C620 (ZXROS V2, rama zxAccessNode `3902.1082`). La MIB GPON
# NO está en la rama heredada `3902.3.3` ni en `3902.1015` (legacy V1).
ZTE_SERIAL_OID = "1.3.6.1.4.1.3902.1082.500.10.2.3.3.1.6"
ZTE_STATUS_OID = "1.3.6.1.4.1.3902.1082.500.10.2.3.8.1.4"
ZTE_RX_OID = "1.3.6.1.4.1.3902.1082.500.20.2.2.2.1.10"
ZTE_TX_OID = "1.3.6.1.4.1.3902.1082.500.20.2.2.2.1.14"

ZTE_STATUS_ENUM = {
    "1": "logging",
    "2": "los",
    "3": "sync_mib",
    "4": "online",
    "5": "dying_gasp",
    "6": "auth_failed",
    "7": "offline",
}


def build_zte_profile(model: Optional[str]) -> dict:
    """Perfil ZTE C600/C620 (serial, estado, Rx/Tx en dBm)."""
    oids = {
        "onu_serial": {"oid": ZTE_SERIAL_OID, "kind": "serial", "format": "hex8"},
        "onu_status": {"oid": ZTE_STATUS_OID, "kind": "status", "enum": ZTE_STATUS_ENUM},
        # Potencia: INTEGER en unidades de 0.002 dBuW → dBm = raw*0.002 - 30.
        # El índice de Rx/Tx lleva un `.1` extra (interfaz ANI); 65535 = sin lectura.
        "onu_rx_power_dbm": {
            "oid": ZTE_RX_OID, "kind": "zte_power", "unit": "dBm",
            "scale": 0.002, "offset": -30.0, "sentinel": 65535, "index_suffix": ".1",
        },
        "onu_tx_power_dbm": {
            "oid": ZTE_TX_OID, "kind": "zte_power", "unit": "dBm",
            "scale": 0.002, "offset": -30.0, "sentinel": 65535, "index_suffix": ".1",
        },
    }
    return {"vendor": "zte", "model": model, "oids": oids}


def run_snmpwalk(
    host: str,
    community: str,
    base_oid: str,
    version: str = "2c",
    port: int = 161,
    timeout: int = 90,
) -> str:
    """Ejecuta `snmpbulkwalk` (net-snmp) y devuelve stdout+stderr.

    `snmpbulkwalk` usa GetBulk (varios OIDs por round-trip); con tablas grandes
    (miles de ONUs) el `snmpwalk` clásico (un GetNext por fila) excede el timeout
    y devuelve vacío → se reportaban "0 filas" aunque la columna existía. Si el
    binario bulk no está, cae a `snmpwalk`.
    """
    for binary in ("snmpbulkwalk", "snmpwalk"):
        cmd = [binary, "-On", "-v", version, "-c", community, f"{host}:{port}", base_oid]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return (proc.stdout or "") + "\n" + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            return ""
        except FileNotFoundError:
            continue
    return "binario snmpwalk no disponible"


def run_snmpget(
    host: str,
    community: str,
    oid: str,
    version: str = "2c",
    port: int = 161,
    timeout: int = 20,
) -> str:
    """Ejecuta `snmpget` (net-snmp) y devuelve stdout+stderr.

    Para validar/leer una instancia puntual sin caminar toda la tabla (las
    tablas ópticas Huawei se leen en vivo por ONU y un walk completo es muy
    lento).
    """
    cmd = ["snmpget", "-On", "-v", version, "-c", community, f"{host}:{port}", oid]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return ""
    except FileNotFoundError:
        return "binario snmpget no disponible"


def _oid_has_data(host: str, community: str, oid: str, version: str, port: int) -> bool:
    out = run_snmpwalk(host, community, oid, version=version, port=port, timeout=30)
    return bool(out) and "No Such" not in out and "Timeout" not in out and "snmpwalk" not in out


def build_huawei_profile(host: str, community: str, model: Optional[str], version: str, port: int) -> dict:
    """Perfil Huawei con las columnas confirmadas en campo (serial, modelo, estado,
    timestamps up/down, rx/tx y temperatura del módulo óptico)."""
    oids: dict = {}
    for key, spec in HUAWEI_KNOWN.items():
        entry: dict = {"oid": f"{HUAWEI_BASE}.{spec['suffix']}", "kind": spec["kind"]}
        if spec["kind"] == "rx_power":
            entry.update({"unit": "dBm", "scale": 0.01, "sentinel": 2147483647})
        elif spec["kind"] == "tx_power":
            # MA5800-X2 (R019) reporta Tx en 0.001 dBm (ej. 3280 → +3.28 dBm);
            # MA5608T usa 0.01. Validado en campo contra la MA5800-X2 (2026-11).
            scale = 0.001 if (model or "").upper().startswith("MA5800") else 0.01
            entry.update({"unit": "dBm", "scale": scale, "sentinel": 2147483647})
        elif spec["kind"] == "status":
            entry["enum"] = spec["enum"]
        elif spec["kind"] == "serial":
            entry["format"] = "hex8"
        oids[key] = entry

    return {"vendor": "huawei", "model": model, "oids": oids}


def _classify(value: str) -> Optional[str]:
    """Clasifica una línea de snmpwalk en un tipo de dato conocido."""
    v = value.strip()
    if v.startswith("Hex-STRING:"):
        hexbytes = v[len("Hex-STRING:"):].strip()
        # 8 bytes y prefijo HWTC / ZTEG → serial de ONT.
        tokens = hexbytes.replace(":", " ").split()
        if len(tokens) == 8:
            first = bytes.fromhex(tokens[0]) if tokens[0] else b""
            if tokens[0].upper() in ("48", "5A"):  # 'H' o 'Z'
                return "serial"
    if v.startswith("INTEGER:"):
        try:
            n = int(v[len("INTEGER:"):].strip())
        except ValueError:
            return None
        if n == 2147483647:
            return "sentinel"
        if 1 <= n <= 3:
            return "status"
        if n < 0:
            return "power"
    return None


def discover_profile(
    host: str,
    community: str,
    vendor: str,
    model: Optional[str],
    enterprise_oid: str,
    version: str,
    port: int,
) -> dict:
    """Discovery genérico por heurística (vendors/modelos nuevos)."""
    output = run_snmpwalk(host, community, enterprise_oid, version=version, port=port)
    columns: dict[str, list[str]] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or " = " not in line:
            continue
        oid_part, value_part = line.split(" = ", 1)
        parts = oid_part.lstrip(".").split(".")
        if len(parts) >= 3:
            column = ".".join(parts[:-2])
        elif len(parts) >= 2:
            column = ".".join(parts[:-1])
        else:
            continue
        columns.setdefault(column, []).append(_classify(value_part))

    oids: dict = {}
    rx_done = False
    for column, classes in columns.items():
        kinds = [c for c in classes if c]
        if not kinds:
            continue
        dominant = max(set(kinds), key=kinds.count)
        if dominant == "serial" and "onu_serial" not in oids:
            oids["onu_serial"] = {"oid": column, "format": "hex8"}
        elif dominant == "status" and "onu_status" not in oids:
            oids["onu_status"] = {"oid": column, "enum": {"1": "online", "2": "offline"}}
        elif dominant in ("power", "sentinel") and "onu_rx_power_dbm" not in oids:
            oids["onu_rx_power_dbm"] = {"oid": column, "unit": "dBm", "scale": 0.01, "sentinel": 2147483647}
            rx_done = True
        elif dominant in ("power", "sentinel") and rx_done and "onu_tx_power_dbm" not in oids:
            oids["onu_tx_power_dbm"] = {"oid": column, "unit": "dBm", "scale": 0.01, "sentinel": 2147483647}

    return {"vendor": vendor, "model": model, "oids": oids, "_heuristic": True}
