"""Driver OLT basado en SmartOLT (fallback durante la migración)."""
from src.clients import smartolt
from src.olt.base import OltDriver


class SmartOltDriver(OltDriver):
    name = "smartolt"

    def list_onus(self) -> list[dict]:
        return smartolt.get_all_onus()

    def get_onu_status(self, onu_id: str) -> dict:
        return smartolt.get_onu_status(onu_id)

    def get_onu_signal(self, onu_id: str) -> dict:
        return smartolt.get_onu_signals(onu_id)

    def discover(self) -> dict:
        return {
            "vendor": "smartolt",
            "omci_mode": "multivendor",
            "ok": False,
            "error": "Discovery de perfiles no soportado vía SmartOLT; usar driver SSH/CLI",
        }

    def send_omci(self, serial_number: str, commands: list[dict]) -> dict:
        # SmartOLT no expone OMCI directo en la API actual.
        return {
            "status": False,
            "error": "SmartOLT driver no soporta envío OMCI directo; usar driver SSH/CLI",
        }
