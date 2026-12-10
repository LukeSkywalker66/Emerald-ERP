"""Driver SNMP para monitoreo/lectura de OLT.

Esqueleto funcional: la implementación real requiere las MIBs por vendor.
Se estructura para que el job nocturno pueda consumirlo sin romper el flujo
mientras se completan los OIDs de cada vendor.
"""
from src.olt.base import OltDriver


class SnmpDriver(OltDriver):
    name = "snmp"

    def __init__(self, host: str, community: str = "public", version: str = "2c"):
        self.host = host
        self.community = community
        self.version = version

    def list_onus(self) -> list[dict]:
        # TODO: consultar MIBs del vendor de OLT.
        return []

    def get_onu_status(self, onu_id: str) -> dict:
        return {"status": False, "error": "SNMP driver sin MIBs configuradas"}

    def get_onu_signal(self, onu_id: str) -> dict:
        return {"status": False, "error": "SNMP driver sin MIBs configuradas"}

    def discover(self) -> dict:
        return {
            "vendor": "snmp",
            "omci_mode": self.omci_mode,
            "ok": False,
            "error": "Discovery por SNMP no implementado; usar SSH/CLI",
        }

    def send_omci(self, serial_number: str, commands: list[dict]) -> dict:
        # OMCI por SNMP no es viable; usar SSH/CLI.
        return {"status": False, "error": "OMCI no soportado vía SNMP"}
