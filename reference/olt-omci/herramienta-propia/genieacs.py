import requests, json, logging, os, time
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv()

GENIEACS_URL = os.getenv("GENIEACS_URL", "http://138.59.172.24:7557/devices")
GENIEACS_MAX_RETRIES = 2  # Reintentos adicionales (3 intentos total)
GENIEACS_RETRY_DELAYS = [3, 5]  # Segundos de espera entre reintentos
# GenieACS NO tiene límite de timeout - dejamos que complete sus operaciones TR-069
GENIEACS_TIMEOUT = None  # Sin timeout - GenieACS puede tardar bastante en respuestas TR-069

def _request_with_retry(method, url, **kwargs):
    """Wrapper para requests HTTP con retry automático en errores transitorios.
    
    Reintenta en:
    - Timeout
    - ConnectionError  
    - HTTP 500, 502, 503, 504
    
    NO reintenta en:
    - HTTP 400, 401, 403, 404 (errores de cliente)
    """
    last_exception = None
    
    for intento in range(GENIEACS_MAX_RETRIES + 1):
        try:
            if intento > 0:
                delay = GENIEACS_RETRY_DELAYS[intento - 1]
                logging.warning(f"  [Reintento {intento}/{GENIEACS_MAX_RETRIES}] Esperando {delay}s antes de reintentar GenieACS...")
                time.sleep(delay)
            
            resp = requests.request(method, url, **kwargs)
            
            # Éxito (posiblemente después de reintentos)
            if intento > 0:
                logging.info(f"  ✅ GenieACS respondió correctamente en intento {intento + 1}")
            return resp
            
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_exception = e
            logging.warning(f"GenieACS timeout/conexión: {method} {url}")
            # Continuar al siguiente reintento
            
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code
            
            # Errores de servidor (500+) son transitorios → retry
            if status >= 500:
                last_exception = e
                logging.warning(f"GenieACS HTTP {status} (error servidor): {method} {url}")
                # Continuar al siguiente reintento
            else:
                # Errores 4xx son de cliente/configuración → NO retry
                raise  # Propagar inmediatamente
                
        except requests.exceptions.RequestException as e:
            last_exception = e
            logging.error(f"GenieACS error inesperado: {method} {url} - {e}")
            raise  # Errores desconocidos no se reintentan
    
    # Si llegamos acá, agotamos los reintentos
    logging.error(f"❌ GenieACS falló después de {GENIEACS_MAX_RETRIES + 1} intentos: {method} {url}")
    raise last_exception

def get_device_by_pppoe(pppoe: str):
    """Busca un dispositivo en GenieACS por PPPoE (con retry automático).
    
    Raises:
        RuntimeError: Si hay error de conexión o respuesta GenieACS
    """
    try:
        pppoe = str(pppoe).lower()  # NORMALIZAR A MINÚSCULAS
        query = {"VirtualParameters.pppoe": pppoe}
        r = _request_with_retry("GET", GENIEACS_URL, params={"query": json.dumps(query)}, timeout=GENIEACS_TIMEOUT)
        
        if r.status_code == 200:
            devices = r.json()
            return devices[0] if devices else None
        
        logging.error(f"GenieACS error {r.status_code}: {r.text}")
        raise RuntimeError(
            f"GenieACS respondió con HTTP {r.status_code}. "
            f"🔍 ACCIÓN: Verificar API GenieACS. Detalles: {r.text[:200]}"
        )
    except requests.exceptions.RequestException as e:
        raise RuntimeError(
            f"Error de conexión a GenieACS buscando {pppoe}. "
            f"🔍 ACCIÓN: Verificar conectividad con servidor GenieACS. Error: {e}"
        ) from e

def marcar_vlan_y_aplicar(pppoe: str, vlan_destino: str, usuario_esta_online: bool = None):
    """
    Marca la ONU con un tag de VLAN destino y dispara un connection request
    para que se ejecute el preset asociado.
    
    Args:
        pppoe: Usuario PPPoE
        vlan_destino: VLAN a aplicar
        usuario_esta_online: Si True, valida que TR-069 responda (no acepta 202)
                            Si False/None, acepta 202 (ONU offline esperada)
    
    Returns:
        dict: {"success": bool, "status_code": int, "acepto_202": bool}
    """
    pppoe = str(pppoe).lower()  # NORMALIZAR A MINÚSCULAS
    
    device = get_device_by_pppoe(pppoe)
    if not device:
        raise RuntimeError(
            f"ONU con PPPoE '{pppoe}' NO encontrada en GenieACS. "
            f"🔍 ACCIÓN REQUERIDA: Verificar que la ONU esté registrada en GenieACS, "
            f"que el parámetro VirtualParameters.pppoe esté configurado correctamente, "
            f"y que el nombre '{pppoe}' coincida exactamente (mayúsculas/minúsculas)."
        )

    device_id = device["_id"]

    # 1. Crear tag (con retry)
    tag_name = f"NVLAN{vlan_destino}"
    url_tag = f"{GENIEACS_URL}/{device_id}/tags/{tag_name}"
    r2 = _request_with_retry("POST", url_tag, timeout=GENIEACS_TIMEOUT)
    
    if r2.status_code not in (200, 201):
        raise RuntimeError(f"Error marcando VLAN {vlan_destino} en {pppoe}: {r2.status_code} {r2.text}")
    logging.info(f"ONU {pppoe} → Tag asignado: {tag_name}")

    # 2. Disparar connection request (con retry)
    url_cr = f"{GENIEACS_URL}/{device_id}/tasks?connection_request"
    payload = {"name": "refreshObject", "objectName": ""}
    r3 = _request_with_retry("POST", url_cr, json=payload, timeout=GENIEACS_TIMEOUT)
    
    # 3. Validar respuesta según si usuario está online
    if r3.status_code in (200, 201):
        # TR-069 respondió OK
        logging.info(f"Connection request enviado a {pppoe} para aplicar VLAN {vlan_destino}")
        return {"success": True, "status_code": r3.status_code, "acepto_202": False}
    
    elif r3.status_code == 202:
        # Tarea aceptada pero ONU no respondió TR-069
        if usuario_esta_online:
            # PROBLEMA: Usuario conectado pero TR-069 no responde
            raise RuntimeError(
                f"TR-069 no responde para {pppoe} (HTTP 202) pero usuario ESTÁ ONLINE. "
                f"Esto dejará inconsistencia: SmartOLT tendrá VLAN {vlan_destino} pero ONU operará con VLAN anterior. "
                f"Verificar conectividad TR-069 de la ONU."
            )
        else:
            # OK: Usuario offline, aceptable que TR-069 no responda
            logging.info(f"Connection request aceptado (202) para {pppoe} - Usuario OFFLINE, configuración se aplicará al reconectar")
            return {"success": True, "status_code": 202, "acepto_202": True}
    
    else:
        raise RuntimeError(f"Error en connection request para {pppoe}: {r3.status_code} {r3.text}")

def rollback_vlan(pppoe: str, vlan_anterior: str):
    """
    Reaplica la VLAN anterior usando el mismo mecanismo.
    """
    logging.info(f"Rollback: restaurando VLAN {vlan_anterior} en {pppoe}")
    return marcar_vlan_y_aplicar(pppoe, vlan_anterior)

def obtener_todos_los_dispositivos(limit=10000):
    """
    Obtiene TODOS los dispositivos de GenieACS de una sola llamada (bulk).
    
    Args:
        limit: Máximo número de registros a descargar
    
    Returns:
        list: [{_id, VirtualParameters.pppoe, _lastInform, _lastInformTime, ...}, ...]
        Retorna vacío si error
    """
    try:
        # SIN QUERY ni sort (algunos servidores GenieACS tienen problemas con formato)
        r = _request_with_retry(
            "GET",
            GENIEACS_URL,
            params={
                "limit": limit
            },
            timeout=GENIEACS_TIMEOUT
        )
        
        if r.status_code == 200:
            devices = r.json()
            logging.info(f"✅ Descargados {len(devices)} dispositivos de GenieACS")
            return devices
        else:
            logging.error(f"GenieACS error {r.status_code}: {r.text}")
            return []
    
    except Exception as e:
        logging.error(f"❌ Error obteniendo dispositivos de GenieACS: {e}")
        return []
