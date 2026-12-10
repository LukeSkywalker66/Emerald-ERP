"""Cliente REST NBI de GenieACS (TR-069).

Convención (docs oficiales + herramienta provision_onus):
- Base: http://host:7557  →  recurso `/devices`.
- `GENIEACS_URL` apunta a `/devices` (ej. http://host:7557/devices).
- Sin API key por defecto; auth opcional vía Basic (`GENIEACS_NBI_USER/PASSWORD`)
  o header de API key (`GENIEACS_NBI_APIKEY`, default `X-API-Key`).
- Timeout opcional (`GENIEACS_TIMEOUT`); None = sin timeout (respeta TR-069).
- Retry en timeout/connection/5xx.

Referencias:
- docs oficiales: reference/olt-omci/genieACS-api-docs.md
- implementación previa: reference/olt-omci/herramienta-propia/genieacs.py
"""
import json
import time
from typing import Any, Optional

import requests

from src import config
from src.config import logger

GENIEACS_URL = (config.GENIEACS_URL or "").rstrip("/")
GENIEACS_MAX_RETRIES = 2
GENIEACS_RETRY_DELAYS = [3, 5]
GENIEACS_TIMEOUT = config.GENIEACS_TIMEOUT  # None = sin timeout (respeta TR-069)

# Basic Auth opcional del NBI (defensa en profundidad). None = sin auth.
NBI_AUTH = (
    (config.GENIEACS_NBI_USER, config.GENIEACS_NBI_PASSWORD)
    if config.GENIEACS_NBI_USER
    else None
)

# API Key opcional del NBI (si GenieACS/Nginx valida un header de API key).
# El nombre del header es configurable vía GENIEACS_NBI_APIKEY_HEADER.
NBI_HEADERS: dict[str, str] = {}
if config.GENIEACS_NBI_APIKEY:
    NBI_HEADERS[config.GENIEACS_NBI_APIKEY_HEADER or "X-API-Key"] = config.GENIEACS_NBI_APIKEY


def _request_with_retry(method: str, url: str, **kwargs) -> Optional[requests.Response]:
    """requests con retry en timeout/connection/5xx; sin retry en 4xx."""
    if not GENIEACS_URL:
        logger.warning("GENIEACS_URL no configurado")
        return None

    last_exception: Optional[Exception] = None
    for intento in range(GENIEACS_MAX_RETRIES + 1):
        if intento > 0:
            delay = GENIEACS_RETRY_DELAYS[intento - 1]
            logger.warning(f"Reintento {intento}/{GENIEACS_MAX_RETRIES} GenieACS en {delay}s")
            time.sleep(delay)
        try:
            if NBI_AUTH is not None:
                kwargs.setdefault("auth", NBI_AUTH)
            if NBI_HEADERS:
                headers = dict(kwargs.get("headers") or {})
                headers.update(NBI_HEADERS)
                kwargs["headers"] = headers
            resp = requests.request(method, url, timeout=GENIEACS_TIMEOUT, **kwargs)
            if resp.status_code >= 500:
                last_exception = requests.exceptions.HTTPError(
                    f"HTTP {resp.status_code}: {resp.text[:200]}",
                    response=resp,
                )
                continue
            return resp
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            last_exception = exc
        except requests.exceptions.HTTPError:
            raise
        except requests.exceptions.RequestException:
            raise

    logger.error(f"GenieACS falló tras {GENIEACS_MAX_RETRIES + 1} intentos: {method} {url}")
    raise last_exception  # type: ignore[misc]


def _json_body(resp: Optional[requests.Response]) -> Any:
    if resp is None or not resp.content:
        return None
    try:
        return resp.json()
    except Exception:
        return None


# ───────────────────────── Dispositivos ─────────────────────────

def get_devices(query: Optional[dict] = None, projection: Optional[dict] = None, limit: int = 10000) -> list[dict]:
    """Lista dispositivos. `query` es un filtro MongoDB (JSON), `projection` opcional."""
    params: dict = {}
    if query:
        params["query"] = json.dumps(query)
    else:
        params["limit"] = limit
    if projection:
        params["projection"] = json.dumps(projection)
    resp = _request_with_retry("GET", GENIEACS_URL, params=params)
    return (_json_body(resp) or []) if resp is not None else []


def get_device(device_id: str) -> Optional[dict]:
    resp = _request_with_retry("GET", f"{GENIEACS_URL}/{device_id}")
    return _json_body(resp)


def get_device_by_pppoe(pppoe: str) -> Optional[dict]:
    devices = get_devices({"VirtualParameters.pppoe": str(pppoe).lower()})
    return devices[0] if devices else None


def _serial_forms(serial: str) -> list[str]:
    """Formas de un serial para matchear contra `_deviceId._SerialNumber`.

    GenieACS suele guardar el prefijo ASCII "HWTC" como hex ("48575443") y el
    resto en claro (ej. "HWTC458889B2" → "48575443458889B2"). Probamos varias
    variantes para no perder dispositivos por diferencia de formato.
    """
    s = (serial or "").strip()
    forms: list[str] = []
    if not s:
        return forms
    for candidate in (s, s.upper(), s.lower()):
        if candidate not in forms:
            forms.append(candidate)
    if len(s) >= 4:
        try:
            hex_prefix = s[:4].encode("latin-1").hex().upper()
            mixed = hex_prefix + s[4:]
            if mixed not in forms:
                forms.append(mixed)
        except Exception:
            pass
    return forms


def get_device_by_serial(serial: str) -> Optional[dict]:
    for form in _serial_forms(serial):
        devices = get_devices({"_deviceId._SerialNumber": form})
        if devices:
            return devices[0]
    return None


def get_device_for_connection(pppoe: Optional[str] = None, serial: Optional[str] = None) -> Optional[dict]:
    """Resuelve el dispositivo GenieACS de una conexión: serial primero (robusto),
    luego pppoe como fallback (el pppoe no siempre responde vía GenieACS)."""
    if serial:
        dev = get_device_by_serial(serial)
        if dev:
            return dev
    if pppoe:
        return get_device_by_pppoe(pppoe)
    return None


# ───────────────────────── Tags ─────────────────────────

def set_tag(device_id: str, tag_name: str) -> bool:
    resp = _request_with_retry("POST", f"{GENIEACS_URL}/{device_id}/tags/{tag_name}")
    return resp is not None and resp.status_code in (200, 201)


def delete_tag(device_id: str, tag_name: str) -> bool:
    resp = _request_with_retry("DELETE", f"{GENIEACS_URL}/{device_id}/tags/{tag_name}")
    return resp is not None and resp.status_code in (200, 204)


# ───────────────────────── Tareas (TR-069) ─────────────────────────

def _create_task(device_id: str, payload: dict, connection_request: bool = True) -> Optional[dict]:
    url = f"{GENIEACS_URL}/{device_id}/tasks"
    if connection_request:
        url += "?connection_request"
    resp = _request_with_retry("POST", url, json=payload)
    return _json_body(resp)


def set_parameters(device_id: str, values: dict, connection_request: bool = True) -> Optional[dict]:
    """setParameterValues. `values`: {tr181_path: value}."""
    payload = {
        "name": "setParameterValues",
        # Tuplas [Nombre_Parámetro, Valor, Tipo_Dato_XML] (tipo opcional/null).
        "parameterValues": [[path, value, None] for path, value in values.items()],
        "connectionRequest": connection_request,
    }
    return _create_task(device_id, payload, connection_request)


def get_parameter_values(device_id: str, paths: list[str], connection_request: bool = True) -> Optional[dict]:
    """getParameterValues: lee parámetros en tiempo real."""
    payload = {
        "name": "getParameterValues",
        "parameterNames": paths,
        "connectionRequest": connection_request,
    }
    return _create_task(device_id, payload, connection_request)


def refresh_object(device_id: str, object_name: str = "", connection_request: bool = True) -> Optional[dict]:
    payload = {"name": "refreshObject", "objectName": object_name}
    return _create_task(device_id, payload, connection_request)


def reboot(device_id: str) -> Optional[dict]:
    return _create_task(device_id, {"name": "reboot"}, connection_request=True)


def get_task(device_id: str, task_id: str) -> Optional[dict]:
    resp = _request_with_retry("GET", f"{GENIEACS_URL}/{device_id}/tasks/{task_id}")
    return _json_body(resp)
