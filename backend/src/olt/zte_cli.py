"""Lector CLI (telnet/SSH) para OLTs ZTE ZXAN (C600/C620) — estado de ONUs por serial.

Las OLTs ZTE de la flota no exponen la MIB GPON estándar (`3902.3.3`) de forma
accesible y un `snmpwalk` del árbol raíz es riesgoso (pico de CPU / DoS), así que
el estado por ONU se lee por CLI (solo lectura):

- `show gpon onu by sn <SERIAL>`  → localiza `gpon_onu-1/{slot}/{port}:{onu}`
- `show gpon onu detail-info gpon_onu-1/{slot}/{port}:{onu}` → estado, modelo,
  distancia, uptime e historial de caídas.

Potencia óptica (Rx/Tx dBm): el comando exacto de esta versión de firmware no se
ubica de forma fiable por CLI (queda como `None`); el camino pendiente es mapear
la MIB `ZXGPON-ONU-MIB` vía SNMP con el patrón "Index Mapping".
"""
from __future__ import annotations

import re
from typing import Optional

from src.olt.transport import SshTransport, TelnetTransport
from src.utils.crypto import decrypt_secret

_RE_LOC = re.compile(r"gpon_onu-\d+/\d+/\d+:\d+")
_RE_FIELD = re.compile(r"^\s*([^:]+?)\s*:\s*(.*?)\s*$")


def _field(out: str, key: str) -> Optional[str]:
    for raw in out.splitlines():
        m = _RE_FIELD.match(raw)
        if not m:
            continue
        if m.group(1).strip().lower() == key.lower():
            return m.group(2).strip()
    return None


def _parse_history(out: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Devuelve (last_up, last_down, cause) del historial de caídas de detail-info."""
    rows = []
    for raw in out.splitlines():
        m = re.match(
            r"^\s*\d+\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+"
            r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s*(.*)$",
            raw,
        )
        if m:
            up, down, cause = m.group(1), m.group(2), (m.group(3) or "").strip()
            rows.append((up, down, cause))
    if not rows:
        return None, None, None
    up, down, cause = rows[-1]
    return up, (None if down.startswith("0000-00-00") else down), (cause or None)


def _normalize_state(phase: Optional[str]) -> Optional[str]:
    p = (phase or "").strip().lower()
    if p in ("working", "ready", "enable"):
        return "online"
    if p in ("dyinggasp", "dying gasp"):
        return "dying_gasp"
    if p in ("disable", "disabled", "offline"):
        return "offline"
    return phase or None


class ZteCliReader:
    """Consulta una ONT ZTE por CLI (read-only)."""

    def __init__(self, olt):
        self.olt = olt
        self._transport = None

    def _connect(self) -> bool:
        if self._transport is not None and self._transport.connected:
            return True
        olt = self.olt
        telnet_pass = decrypt_secret(olt.telnet_password_enc)
        ssh_pass = decrypt_secret(olt.ssh_password_enc)
        for name, t in (
            ("telnet", TelnetTransport(olt.host, olt.telnet_username, telnet_pass, olt.telnet_port)),
            ("ssh", SshTransport(olt.host, olt.ssh_username, ssh_pass, olt.ssh_port)),
        ):
            if t.connect():
                self._transport = t
                return True
            t.close()
        return False

    def _send(self, command: str) -> str:
        if self._transport is None:
            return ""
        return (self._transport.send_command(command) or "").strip()

    def _locate(self, serial: str) -> Optional[str]:
        out = self._send(f"show gpon onu by sn {serial}")
        m = _RE_LOC.search(out)
        return m.group(0) if m else None

    def read_ont(self, serial: str) -> dict:
        if not self._connect():
            return {"found": False, "detail": "Sin conexión CLI a la OLT (telnet/SSH)"}
        try:
            self._send("terminal length 0")
            loc = self._locate(serial)
            if not loc:
                return {"found": False, "detail": f"Serial {serial} no encontrado en la OLT"}

            out = self._send(f"show gpon onu detail-info {loc}")
            model = _field(out, "Type")
            phase = _field(out, "Phase state")
            distance_raw = _field(out, "ONU Distance")
            uptime = _field(out, "Online Duration")
            last_up, last_down, cause = _parse_history(out)

            distance_m = None
            if distance_raw:
                m = re.search(r"(\d+(?:\.\d+)?)", distance_raw)
                if m:
                    distance_m = float(m.group(1))

            return {
                "found": True,
                "location": loc,
                "serial": _field(out, "Serial number") or serial,
                "onu_model": model or "",
                "onu_state": _normalize_state(phase),
                "distance_m": distance_m,
                "uptime": uptime,
                "last_up_time": last_up,
                "last_down_time": last_down,
                "last_down_cause": cause,
                "detail_raw": out[:2000],
            }
        finally:
            self.close()

    def close(self) -> None:
        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:
                pass
            self._transport = None
