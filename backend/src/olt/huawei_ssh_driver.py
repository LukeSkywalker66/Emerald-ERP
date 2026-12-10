"""Driver Huawei OLT (CLI OMCI vía SSH/Telnet interactivo)."""
from typing import Optional

from src.olt.base import OltDriver
from src.olt.omci_cli import render_commands, run_omci_commands


class HuaweiSshDriver(OltDriver):
    name = "huawei_ssh"

    # El CLI de Huawei (VRP) requiere CRLF para submitir la línea; con solo LF
    # muestra el menú de autocompletado y desincroniza los comandos siguientes.
    COMMAND_TERMINATOR = "\r\n"

    # Config base para ONTs de terceros (research Gemini): forzar OMCI Base.
    MULTIVENDOR_BASE_COMMANDS = [
        "gpon ont home-gateway config-method omci",
    ]

    # Comandos reales del firmware MA5608T R013 (validados con `?` en modo
    # privilege). Los perfiles de línea/servicio usan `ont-lineprofile` /
    # `ont-srvprofile` (no `gpon onu-lineprofile`, que es de otro firmware).
    DISCOVERY_COMMANDS = [
        "display ont-lineprofile gpon all",
        "display ont-srvprofile gpon all",
        "display ont tr069-server-profile all",
        "display vlan all",
        "display service-port all",
        # `display version` va al final: su salida es larga y pagina; si queda
        # antes, el manejo de paging puede "comerse" el primer carácter del
        # comando siguiente (quirk del line editor Huawei por telnet).
        "display version",
    ]

    # MA5608T / MA5800: user view > `enable` (privilege) > `config` (global).
    # `return` devuelve a user view desde cualquier nivel.
    ENTER_CONFIG = ["enable", "config"]
    EXIT_CONFIG = ["return"]

    # Los comandos `display ont-*` / `display service-port` requieren modo
    # privilege (`enable`); en user view devuelven "Unknown command".
    DISCOVERY_ENTER = ["enable"]

    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        port: int = 22,
        omci_mode: str = "vendor",
        password: Optional[str] = None,
        telnet: Optional[dict] = None,
        method: str = "auto",
        command_terminator: Optional[str] = None,
    ):
        self.host = host
        self.username = username
        self.port = port
        self.password = password
        self.telnet = telnet or {}
        self.method = method if method in ("auto", "ssh", "telnet") else "auto"
        self.command_terminator = command_terminator or self.COMMAND_TERMINATOR
        self.omci_mode = omci_mode if omci_mode in ("vendor", "multivendor") else "vendor"

    def list_onus(self) -> list[dict]:
        return []

    def get_onu_status(self, onu_id: str) -> dict:
        return {"status": False, "error": "Lectura vía SSH no implementada; usar SNMP/SmartOLT"}

    def get_onu_signal(self, onu_id: str) -> dict:
        return {"status": False, "error": "Lectura vía SSH no implementada; usar SNMP/SmartOLT"}

    def _run(self, commands: list[str], enter: Optional[list[str]] = None, exit_: Optional[list[str]] = None) -> dict:
        return run_omci_commands(
            self.host,
            commands,
            username=self.username,
            password=self.password,
            port=self.port,
            telnet=self.telnet,
            method=self.method,
            command_terminator=self.command_terminator,
            enter_config=enter,
            exit_config=exit_,
        )

    def discover(self) -> dict:
        result = self._run(self.DISCOVERY_COMMANDS, enter=self.DISCOVERY_ENTER)
        return {
            "vendor": "huawei",
            "omci_mode": self.omci_mode,
            "commands": self.DISCOVERY_COMMANDS,
            "multivendor_base_commands": self.MULTIVENDOR_BASE_COMMANDS,
            "stdout": result.get("stdout", ""),
            "stderr": result.get("stderr", ""),
            "ok": bool(result.get("status")),
            "outputs": result.get("outputs", []),
        }

    def send_omci(self, serial_number: str, commands: list[dict]) -> dict:
        rendered, warnings = render_commands(commands)
        if warnings:
            return {
                "status": False,
                "error": "plantilla con placeholders sin resolver",
                "warnings": warnings,
                "commands_rendered": rendered,
                "serial_number": serial_number,
            }
        result = self._run(rendered, enter=self.ENTER_CONFIG, exit_=self.EXIT_CONFIG)
        result["serial_number"] = serial_number
        result["commands_rendered"] = rendered
        return result
