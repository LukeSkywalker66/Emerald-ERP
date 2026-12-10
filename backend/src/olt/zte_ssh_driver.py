"""Driver ZTE OLT (CLI OMCI vía SSH/Telnet interactivo)."""
from typing import Optional

from src.olt.base import OltDriver
from src.olt.omci_cli import render_commands, run_omci_commands


class ZteSshDriver(OltDriver):
    name = "zte_ssh"

    DISCOVERY_COMMANDS = [
        "show gpon profile tcont",
        "show running-config",
    ]

    # ZTE ZXAN: `configure terminal` para entrar en config, `end` para salir.
    ENTER_CONFIG = ["configure terminal"]
    EXIT_CONFIG = ["end"]

    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        port: int = 22,
        omci_mode: str = "vendor",
        password: Optional[str] = None,
        telnet: Optional[dict] = None,
        method: str = "auto",
    ):
        self.host = host
        self.username = username
        self.port = port
        self.password = password
        self.telnet = telnet or {}
        self.method = method if method in ("auto", "ssh", "telnet") else "auto"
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
            enter_config=enter,
            exit_config=exit_,
        )

    def discover(self) -> dict:
        result = self._run(self.DISCOVERY_COMMANDS)
        return {
            "vendor": "zte",
            "omci_mode": self.omci_mode,
            "commands": self.DISCOVERY_COMMANDS,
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
