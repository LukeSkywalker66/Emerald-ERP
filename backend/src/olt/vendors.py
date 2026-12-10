"""Adapters por vendor (OOP) para el onboarding de OLTs.

Cada adapter sabe:
- cómo detectar vendor/modelo/firmware (comando + parseo);
- cómo deshabilitar paging;
- cómo provisionar SNMP de forma idempotente (solo lectura, sin tocar versión);
- cuál es el OID enterprise para el discovery SNMP.
"""
import re
from abc import ABC, abstractmethod
from typing import Optional


class BaseVendorAdapter(ABC):
    name: str = "base"
    snmp_supported: bool = True  # False en vendors que solo se gestionan por CLI (TP-Link)
    # Terminator de línea para submitir comandos en el CLI interactivo.
    # Huawei (VRP) requiere CRLF; el resto usa LF.
    command_terminator: str = "\n"
    # Terminator para el login (username/password). Algunos firmwares (TP-Link
    # BDCOM) no procesan la línea con solo LF y nunca llegan a pedir password.
    login_terminator: str = "\n"

    @property
    @abstractmethod
    def version_command(self) -> str: ...

    @property
    @abstractmethod
    def no_paging_command(self) -> str: ...

    # Comandos a enviar ANTES del version_command (algunos CLI, como el de
    # TP-Link, solo exponen `show` en modo privilege → hay que `enable`).
    version_enter_commands: list[str] = []

    @property
    @abstractmethod
    def snmp_enterprise_oid(self) -> str: ...

    @property
    @abstractmethod
    def snmp_community_check_command(self) -> str: ...

    @abstractmethod
    def snmp_provision_commands(self, community: str) -> list[str]: ...

    def snmp_provision_fallback_commands(self, community: str) -> list[list[str]]:
        """Secuencias alternativas si la primaria no deja la community creada."""
        return []

    @abstractmethod
    def parse_version(self, output: str) -> dict: ...


class HuaweiAdapter(BaseVendorAdapter):
    name = "huawei"
    version_command = "display version"
    no_paging_command = "screen-length 0 temporary"
    command_terminator = "\r\n"
    snmp_enterprise_oid = "1.3.6.1.4.1.2011.6"
    # `display snmp-agent community` a secas está incompleto en MA5608T/MA5800
    # (pide `read` o `write`); el chequeo idempotente usa la variante `read`.
    snmp_community_check_command = "display snmp-agent community read"

    def snmp_provision_commands(self, community: str) -> list[str]:
        # CLI Huawei (MA5608T / MA5800): user view > `enable` (privilege) >
        # `config` (global). `snmp-agent ...` es comando de modo config; en user
        # view devuelve "Unknown command". La community debe tener 8-32 chars
        # (STRING<8-32>). `return` sale del modo config.
        return [
            "enable",
            "config",
            f"snmp-agent community read {community}",
            "return",
        ]

    def snmp_provision_fallback_commands(self, community: str) -> list[list[str]]:
        # Alternativas por firmware:
        # 1) MA5800 R018/019 también acepta `cipher` (almacenamiento cifrado);
        # 2) VRP clásico (algunos MA5608T R013) entra en config con `system-view`.
        return [
            ["enable", "config", f"snmp-agent community read cipher {community}", "return"],
            ["system-view", f"snmp-agent community read {community}", "return"],
        ]

    def parse_version(self, output: str) -> dict:
        model = None
        firmware = None
        m = re.search(r"\b(MA5608T|MA5800[-X0-9]*|MA5600T|MA5680T)\b", output, re.IGNORECASE)
        if m:
            model = m.group(1).upper()
        # `MA5800V100R019C11`: el prefijo de modelo va pegado al código de versión,
        # por eso no se exige `\b` inicial (no hay frontera de palabra antes de `V`).
        f = re.search(r"V\d+R\d+[A-Z0-9]*", output, re.IGNORECASE)
        if f:
            firmware = f.group(0).upper()
        return {"vendor": "huawei", "model": model, "firmware": firmware}


class ZteAdapter(BaseVendorAdapter):
    name = "zte"
    # ZXROS V2 (C600/C620): `show version` NO existe (error 140303). El comando
    # de versión es `show software` → "ZXA10 C620" + "Version: V2.0.0".
    version_command = "show software"
    no_paging_command = "terminal length 0"
    snmp_enterprise_oid = "1.3.6.1.4.1.3902"
    # En ZTE ZXAN (C300/C320/C600) `show snmp-server` NO existe (error 140303).
    # La forma canónica en running-config es:
    #   snmp-server community <COMMUNITY> view allview ro
    # Se chequea la existencia vía running-config (read-only).
    snmp_community_check_command = "show running-config | include snmp-server community"

    def snmp_provision_commands(self, community: str) -> list[str]:
        # ZTE exige la cláusula `view <VIEW>` (ej. `allview`); sin ella el CLI
        # devuelve "%Error 140303: Invalid input detected at '^' marker".
        # Además, `snmp-server ...` es comando de modo config: hay que entrar
        # con `configure terminal` y salir con `end` (el prompt tras login es
        # `ZXAN#`, modo enable, no config).
        return [
            "configure terminal",
            f"snmp-server community {community} view allview ro",
            "end",
        ]

    def parse_version(self, output: str) -> dict:
        model = None
        firmware = None
        # `show software` → "ZXA10 C620" / "ZTE ZXA10 Software, Version: V2.0.0".
        m = re.search(r"\bC\d{3}\b", output, re.IGNORECASE)
        if m:
            model = m.group(0).upper()
        else:
            m2 = re.search(r"\bZTE[-A-Z0-9]*\b", output, re.IGNORECASE)
            if m2:
                model = m2.group(0).upper()
        f = re.search(r"\bV\d+(?:\.\d+)+[A-Z0-9]*\b", output, re.IGNORECASE)
        if f:
            firmware = f.group(0).upper()
        return {"vendor": "zte", "model": model, "firmware": firmware}


class TplinkAdapter(BaseVendorAdapter):
    """TP-Link GPON (DS-P7001-04 y similares): gestión por CLI, sin SNMP estándar."""

    name = "tplink"
    snmp_supported = False
    # El CLI de la TP-Link solo expone `show` en modo privilege (`enable`).
    version_command = "show system-info"
    version_enter_commands = ["enable"]
    no_paging_command = "terminal length 0"
    # El CLI BDCOM de la TP-Link exige CRLF tanto en el login como en comandos;
    # con LF nunca muestra el prompt de password.
    command_terminator = "\r\n"
    login_terminator = "\r\n"
    snmp_enterprise_oid = ""
    snmp_community_check_command = ""

    def snmp_provision_commands(self, community: str) -> list[str]:
        # TP-Link no expone MIB SNMP estándar de GPON → no se provisiona community.
        return []

    def parse_version(self, output: str) -> dict:
        model = None
        firmware = None
        # Modelo desde `System Name` / `Hardware Version` → `DS-P7001-08`.
        m = re.search(r"\b(DS-P7001(?:-\d+)?|P7001(?:-\d+)?)", output, re.IGNORECASE)
        if m:
            model = m.group(1).upper()
        # Firmware SOLO desde la línea `Software Version` (evita confundir con
        # `Hardware Version - ... 1.0` o `Bootloader Version (v1.0.0)`).
        f = re.search(r"Software\s+Version\s*-\s*(\S+)", output, re.IGNORECASE)
        if f:
            firmware = f.group(1).strip().upper()
        return {"vendor": "tplink", "model": model, "firmware": firmware}


def get_adapter(vendor: Optional[str]) -> BaseVendorAdapter:
    """Devuelve el adapter para un vendor (default: huawei)."""
    vendor = (vendor or "huawei").strip().lower()
    if vendor in ("zte",):
        return ZteAdapter()
    if vendor in ("tplink", "tp-link", "tp_link", "ds-p7001"):
        return TplinkAdapter()
    return HuaweiAdapter()
