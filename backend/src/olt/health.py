"""Tests de conectividad de una OLT (SNMP sysDescr + alcance del puerto SSH).

Fase 1: validación de alcance y comunidad SNMP. El login SSH con credenciales
queda para cuando se configuren claves/sshpass en el entorno.
"""
import socket
import subprocess

from src.utils.crypto import decrypt_secret

SYS_DESCR_OID = ".1.3.6.1.2.1.1.1.0"  # sysDescr


def test_snmp(host: str, community: str, version: str = "2c", port: int = 161, timeout: int = 6) -> dict:
    """SNMP GET de sysDescr con `snmpget` (requiere net-snmp en el contenedor)."""
    if not host or not community:
        return {"ok": False, "detail": "host o community SNMP no configurados"}

    cmd = ["snmpget", "-v", version, "-c", community, f"{host}:{port}", SYS_DESCR_OID]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        ok = proc.returncode == 0 and "=" in (proc.stdout or "")
        detail = (proc.stdout or proc.stderr or "").strip()
        return {"ok": ok, "detail": detail[:300]}
    except FileNotFoundError:
        return {"ok": False, "detail": "binario snmpget no disponible"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "timeout SNMP"}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "detail": str(exc)[:300]}


def test_ssh_port(host: str, port: int = 22, timeout: int = 4) -> dict:
    """Alcance TCP del puerto SSH (no valida credenciales)."""
    if not host:
        return {"ok": False, "detail": "host SSH no configurado"}
    try:
        with socket.create_connection((host, int(port or 22)), timeout=timeout):
            return {"ok": True, "detail": f"puerto {port} alcanzable"}
    except socket.timeout:
        return {"ok": False, "detail": f"timeout conectando a {host}:{port}"}
    except OSError as exc:
        return {"ok": False, "detail": str(exc)[:300]}


def test_olt_connectivity(olt) -> dict:
    """Prueba SNMP y alcance SSH. `ok` = alguno de los dos respondió."""
    community = decrypt_secret(olt.snmp_community_enc)
    snmp = test_snmp(olt.host, community, olt.snmp_version, olt.snmp_port)
    ssh = test_ssh_port(olt.host, olt.ssh_port)

    ok = bool(snmp["ok"] or ssh["ok"])
    details = []
    if not snmp["ok"]:
        details.append(f"SNMP: {snmp['detail']}")
    if not ssh["ok"]:
        details.append(f"SSH: {ssh['detail']}")

    return {
        "ok": ok,
        "snmp": snmp,
        "ssh": ssh,
        "detail": ("; ".join(details) if details else "Conectividad OK"),
    }
