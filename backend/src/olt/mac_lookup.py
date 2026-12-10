"""Lookup de la MAC de ONT vía CLI (tabla FDB de la OLT) para Huawei y ZTE.

La MAC de una ONT GPON NO está en la MIB de inventario OMCI: es una entrada
dinámica de la FDB de capa 2 (se aprende del tráfico PPPoE y envejece ~300 s).
Se consulta puntualmente por ONT:

- Huawei: `display mac-address port <f/s/p> ont <id>` (formato c051-5ccc-ce29).
- ZTE:    `show mac gpon onu gpon_onu-<f/s/p>:<id>` (formato 6c3b.6b51.bd08).

Referencia: reference/olt-omci/Huawei And ZTE MAC Retrieval.md
"""
from __future__ import annotations

import re
from typing import Optional

from src.olt.mac_fdb import normalize_mac
from src.olt.transport import SshTransport, TelnetTransport
from src.utils.crypto import decrypt_secret

# Formatos vistos: c051-5ccc-ce29 (Huawei), 6c3b.6b51.bd08 (ZTE), c0:51:...:29.
# Parser de MAC unificado en `mac_fdb.normalize_mac`.
_FSP_RE = re.compile(r"F/S/P\s*:\s*(\d+)/(\d+)/(\d+)")
_ONTID_RE = re.compile(r"ONT-ID\s*:\s*(\d+)")
_LOC_RE = re.compile(r"gpon[_-]onu[_-][\d/]+:\d+")


def _normalize_mac(raw: str) -> Optional[str]:
    """MAC normalizada `xx:xx:xx:xx:xx:xx` (parser único en `mac_fdb.normalize_mac`)."""
    m = normalize_mac(raw)
    if not m:
        return None
    return ":".join(m[i : i + 2] for i in range(0, 12, 2))


def _huawei_mac(olt, serial: str) -> Optional[str]:
    t = SshTransport(
        host=olt.host,
        username=olt.ssh_username,
        password=decrypt_secret(olt.ssh_password_enc),
        port=olt.ssh_port,
        timeout=20,
        command_terminator="\r\n",
    )
    if not t.connect():
        return None
    try:
        t.send_command("enable")
        t.settle()
        info = t.send_command(f"display ont info by-sn {serial}")
        t.settle()
        m = _FSP_RE.search(info)
        n = _ONTID_RE.search(info)
        if not m or not n:
            return None
        f, s, p = m.group(1), m.group(2), m.group(3)
        out = t.send_command(f"display mac-address port {f}/{s}/{p} ont {n.group(1)}")
        return _normalize_mac(out)
    finally:
        t.close()


def _zte_mac(olt, serial: str) -> Optional[str]:
    attempts = [
        TelnetTransport(
            host=olt.host,
            username=olt.telnet_username,
            password=decrypt_secret(olt.telnet_password_enc),
            port=olt.telnet_port,
            timeout=20,
        ),
        SshTransport(
            host=olt.host,
            username=olt.ssh_username,
            password=decrypt_secret(olt.ssh_password_enc),
            port=olt.ssh_port,
            timeout=20,
        ),
    ]
    for t in attempts:
        if not t.connect():
            t.close()
            continue
        try:
            loc_out = t.send_command(f"show gpon onu by sn {serial}")
            m = _LOC_RE.search(loc_out)
            if not m:
                return None
            out = t.send_command(f"show mac interface {m.group(0)}")
            return _normalize_mac(out)
        finally:
            t.close()
    return None


def lookup_ont_mac(olt, serial: str) -> Optional[str]:
    """Devuelve la MAC normalizada (xx:xx:xx:xx:xx:xx) o None."""
    vendor = (olt.vendor or "").strip().lower()
    try:
        if vendor == "zte":
            return _zte_mac(olt, serial)
        if vendor == "huawei":
            return _huawei_mac(olt, serial)
    except Exception:
        return None
    return None
