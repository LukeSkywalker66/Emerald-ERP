"""Utilidades de cifrado reversible (Fernet) para secretos de infraestructura.

Las credenciales de OLTs (SNMP community, SSH password) se guardan cifradas en
la base de datos. La clave maestra se toma de `CREDENTIALS_MASTER_KEY` (Fernet
key urlsafe-base64) o, como fallback de desarrollo, se deriva de `SECRET_KEY`.

IMPORTANTE: rotar la master key invalida los secretos ya cifrados; en ese caso
hay que re-cifrarlos (o regenerarlos) antes de reiniciar el servicio.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from src import config


def _fernet() -> Fernet:
    """Devuelve la instancia Fernet con la clave maestra configurada."""
    master = config.CREDENTIALS_MASTER_KEY
    if master:
        return Fernet(master.encode("ascii") if isinstance(master, str) else master)

    # Fallback de desarrollo: derivar una Fernet key (32 bytes → urlsafe base64)
    # a partir de SECRET_KEY. En producción definir CREDENTIALS_MASTER_KEY.
    digest = hashlib.sha256(config.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str | None) -> str | None:
    """Cifra un secreto; None/vacío → None (no se guarda nada)."""
    if not plaintext:
        return None
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str | None) -> str | None:
    """Descifra un secreto; None si no hay dato o no descifra (key rotada)."""
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        config.logger.warning(
            "No se pudo descifrar un secreto (¿se rotó CREDENTIALS_MASTER_KEY?)"
        )
        return None
