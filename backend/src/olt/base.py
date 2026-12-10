"""Interfaz OltDriver.

Cada vendor de OLT implementa esta interfaz. SmartOLT queda como driver
inicial/fallback durante la migración a acceso directo (SNMP lectura, SSH OMCI).

El modo OMCI (vendor vs multivendor) es un atributo por instancia que el
orquestador usa como criterio lógico para decidir si una combinación
cross-vendor es viable.
"""
from abc import ABC, abstractmethod
from typing import Any, Optional


class OltDriver(ABC):
    """Contrato de acceso a una OLT."""

    name: str = "base"
    omci_mode: str = "vendor"  # vendor | multivendor

    @abstractmethod
    def list_onus(self) -> list[dict]:
        """Devuelve ONUs con serial, estado y VLANs."""

    @abstractmethod
    def get_onu_status(self, onu_id: str) -> dict:
        """Estado de una ONU."""

    @abstractmethod
    def get_onu_signal(self, onu_id: str) -> dict:
        """Señal óptica de una ONU."""

    @abstractmethod
    def send_omci(self, serial_number: str, commands: list[dict]) -> dict:
        """Envía comandos OMCI a una ONT. Devuelve resultado/error."""

    @abstractmethod
    def discover(self) -> dict:
        """Sondeo de la estructura real de la OLT (perfiles, VLANs, etc.).

        Devuelve un dict con la salida cruda/parseada de los comandos de
        discovery; el orquestador la usa para armar comandos de forma dinámica.
        """

    def resolve_vendor(self, onu: dict) -> Optional[str]:
        """Best-effort: vendor de la ONT a partir de datos crudos."""
        return onu.get("vendor") or None
