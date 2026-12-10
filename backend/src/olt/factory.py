"""Fábrica de drivers OLT (deprecación gradual de SmartOLT).

Selecciona el driver directo (SSH/SNMP) cuando hay host configurado para el
vendor; en caso contrario cae a SmartOLT como fallback. Permite flipear OLTs
por vendor sin big-bang.
"""
import os
from typing import Any, Optional

from src.olt.base import OltDriver
from src.olt.smartolt_driver import SmartOltDriver


def get_driver(
    vendor: Optional[str] = None,
    host: Optional[str] = None,
    username: Optional[str] = None,
    port: Optional[int] = None,
    omci_mode: Optional[str] = None,
    olt: Optional[Any] = None,
) -> OltDriver:
    """Devuelve el driver apropiado para una OLT.

    Prioridad de configuración: argumentos explícitos > registro `olt` (BD) >
    variables de entorno (fallback de migración).
    """
    password: Optional[str] = None
    telnet: Optional[dict] = None
    method: str = "auto"
    if olt is not None:
        vendor = (vendor or getattr(olt, "vendor", "") or "").lower()
        host = host or getattr(olt, "host", None)
        username = username or getattr(olt, "ssh_username", None)
        port = port or int(getattr(olt, "ssh_port", None) or 22)
        omci_mode = omci_mode or getattr(olt, "omci_mode", None) or "vendor"
        method = getattr(olt, "access_method", None) or "auto"
        from src.utils.crypto import decrypt_secret
        password = decrypt_secret(getattr(olt, "ssh_password_enc", None))
        telnet = {
            "port": int(getattr(olt, "telnet_port", None) or 23),
            "username": getattr(olt, "telnet_username", None),
            "password": decrypt_secret(getattr(olt, "telnet_password_enc", None)),
        }
    else:
        vendor = (vendor or "").lower()
        host = host or os.getenv("OLT_SSH_HOST")
        username = username or os.getenv("OLT_SSH_USERNAME")
        port = port or int(os.getenv("OLT_SSH_PORT", "22"))
        omci_mode = omci_mode or os.getenv("OLT_OMCI_MODE", "vendor")

    if vendor == "huawei" and host:
        from src.olt.huawei_ssh_driver import HuaweiSshDriver
        return HuaweiSshDriver(
            host, username=username, port=port, omci_mode=omci_mode,
            password=password, telnet=telnet, method=method,
        )

    if vendor == "zte" and host:
        from src.olt.zte_ssh_driver import ZteSshDriver
        return ZteSshDriver(
            host, username=username, port=port, omci_mode=omci_mode,
            password=password, telnet=telnet, method=method,
        )

    # Fallback: SmartOLT (solo lectura hoy).
    return SmartOltDriver()


def get_snmp_driver(host: str, community: str = "public"):
    """Driver SNMP para monitoreo/lectura."""
    from src.olt.snmp_driver import SnmpDriver
    return SnmpDriver(host, community=community)
