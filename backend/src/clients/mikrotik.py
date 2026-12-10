import time
from src.config import logger
from src.utils.safe_call import safe_call
from routeros_api import RouterOsApiPool
from src import config

# Credenciales comunes para todos los Mikrotik
MIKROTIK_USER = config.MK_USER
MIKROTIK_PASS = config.MK_PASS
MIKROTIK_PORT = config.MK_PORT   # 👈 tu puerto personalizado
MIKROTIK_IP   = config.MK_HOST  

#Nota para producción: borrar =MIKROTIK_IP y pasar IP como parámetro en cada función

def _connect(router_ip, port, username=MIKROTIK_USER, password=MIKROTIK_PASS):
    try:
        pool = RouterOsApiPool(
            router_ip,
            username=username, # type: ignore
            password=password, # type: ignore
            port=port,
            plaintext_login=True
        )
        return pool, pool.get_api()
    except Exception as e:
        logger.error(f"Error de conexión al router {router_ip}: {type(e).__name__}: {e}")
        # (None, None) → los callers detectan pool None y devuelven error claro.
        return None, None

def obtener_secret(router_ip, pppoe_user, puerto): #MIKROTIK_IP, router_ip
    try:
        pool, api = _connect(router_ip, puerto)
        secrets = api.get_resource('/ppp/secret')
        result = secrets.get(name=pppoe_user)
        pool.disconnect()
        if not result:
            logger.error(f"Secret {pppoe_user} no encontrado en {router_ip}")
        return result[0]
    except Exception as e:
        logger.error(f"Error al obtener secret {pppoe_user} en {router_ip}: {e}")
        return {"error": str(e)}

# Obtener todos los secrets del router
def get_all_secrets(router_ip, port):
    """Descarga la lista completa de secrets del router.

    Devuelve una lista (posiblemente vacía) si hay conexión, o None si falló
    la conexión/login (para que el sync distinga "sin respuesta" de "0 secrets").
    """
    try:
        pool, api = _connect(router_ip, port)
        if api is None:
            return None
        # Pedimos todos los secrets
        secrets = api.get_resource('/ppp/secret').get()
        pool.disconnect()
        return secrets
    except Exception as e:
        logger.error(f"Error al obtener todos los secrets de {router_ip}: {type(e).__name__}: {e}")
        return None

# def crear_secret(router_ip, datos_secret):
#     pool, api = _connect(router_ip)
#     secrets = api.get_resource('/ppp/secret')
#     secrets.add(
#         name=datos_secret['name'] + "R", # Borrar la "R" para producción
#         password=datos_secret['password'],
#         profile=datos_secret.get('profile', 'default'),
#         service=datos_secret.get('service', 'pppoe')
#     )
#     pool.disconnect()
#     logger.info(f"Secret {datos_secret['name']} creado en {router_ip}")

# def borrar_secret(router_ip, pppoe_user):
#     pool, api = _connect(router_ip)
#     secrets = api.get_resource('/ppp/secret')
#     result = secrets.get(name=pppoe_user)
#     if result:
#         secret = result[0]
#         secret_id = secret.get('.id') or secret.get('id')

#         #id=result[0]['.id']
#         secrets.remove(id=secret_id)
#         logger.info(f"Secret {pppoe_user} eliminado de {router_ip}")
#     pool.disconnect()

# def migrar_secret(origen_ip, destino_ip, pppoe_user):
   
#     datos = obtener_secret(origen_ip, pppoe_user)


#     crear_secret(destino_ip, datos)
#     # Validación inicial
#     if not validar_pppoe(destino_ip, pppoe_user):
#         logger.info(f"Esperando 60s para revalidar {pppoe_user} en {destino_ip}...")
#         time.sleep(60)

#         # Segundo intento
#         if not validar_pppoe(destino_ip, pppoe_user):
#             logger.error(f"❌ {pppoe_user} no levantó en {destino_ip}, rollback.")
#             #borrar_secret(destino_ip, pppoe_user)
#             return False

#     # Si llegó acá, está online → borrar en origen
#     borrar_secret(origen_ip, pppoe_user)
#     logger.info(f"✅ {pppoe_user} migrado de {origen_ip} a {destino_ip}")
#     return True


# def rollback_secret(origen_ip, destino_ip, pppoe_user):
    
#     origen_ip = MIKROTIK_IP #borrar para producción
#     destino_ip = MIKROTIK_IP #borrar para producción

#     datos = obtener_secret(destino_ip, pppoe_user)
#     crear_secret(origen_ip, datos)
#     borrar_secret(destino_ip, pppoe_user)
#     return True

def validar_pppoe(router_ip: str, pppoe_user: str, puerto: str) -> dict:
    try:
        pool, api = _connect(router_ip, puerto)
        if pool is None:
            return {"active": False, "error": "credenciales Mikrotik inválidas"}
        #pool, api = _connect(MIKROTIK_IP) #borrar para producción
        activos = api.get_resource('/ppp/active')
        result = activos.get(name=pppoe_user)
        pool.disconnect()

        if result:
            logger.info(f"PPP user {pppoe_user} activo en {router_ip}")
            return {"active": True, **result[0]}
        else:
            logger.warning(f"PPP user {pppoe_user} NO activo en {router_ip}")
            try:
                #modificar aca
                secret = obtener_secret(router_ip, pppoe_user, puerto)
                return {"active": False, "secret": secret}
            except Exception:
                return {"active": False}
    except Exception as e:
        logger.error(f"Error al validar PPPoE en {router_ip}: {e}")
        return {"active": False, "error": str(e)}
        # Si no está activo y no se encuentra el secret, no se puede obtener más info
# def validar_pppoe(router_ip: str, pppoe_user: str) -> dict:
#     try:
#         pool, api = _connect(router_ip)
#         activos = api.get_resource('/ppp/active')
#         result = activos.get(name=pppoe_user)
#         pool.disconnect()

#         if result:
#             # Tomamos el primer dict y lo expandimos directamente
#             return {"active": True, **result[0]}
#         else:
#             return {"active": False}
#     except Exception as e:
#         logger.error(f"Error al validar PPPoE en {router_ip}: {e}")
#         return {"active": False, "error": str(e)}
def obtener_trafico_en_vivo(router_ip, pppoe_user, port):
    """
    Consulta la velocidad actual (Live Traffic) de la interfaz del usuario.
    Usa el comando '/interface monitor-traffic' en modo 'once'.
    """
    try:
        pool, api = _connect(router_ip, port)
        
        # El nombre de la interfaz dinámica suele ser <pppoe-usuario>
        interface_name = f"<pppoe-{pppoe_user}>"
        
        # Ejecutamos el monitor una sola vez (snapshot)
        # Esto devuelve una lista con un diccionario
        stats = api.get_resource('/interface').call('monitor-traffic', {
            'interface': interface_name,
            'once': 'true'
        })
        
        pool.disconnect()
        
        if stats and len(stats) > 0:
            return {
                "rx": stats[0].get("rx-bits-per-second", "0"), # Bajada (Download)
                "tx": stats[0].get("tx-bits-per-second", "0")  # Subida (Upload)
            }
        else:
            return {"error": "Interfaz no activa o no encontrada"}
            
    except Exception as e:
        logger.error(f"Error tráfico en vivo {pppoe_user} ({router_ip}): {e}")
        return {"error": str(e)}


def get_session_stats(router_ip: str, pppoe_user: str, port, node=None) -> dict:
    """Snapshot de la sesión PPPoE: activo, uptime, IP, profile, rx/tx totales.

    Combina /ppp/active (sesión), /ppp/secret (profile, SIEMPRE — no solo offline)
    y /interface (rx-byte/tx-byte del pppoe-<user>), tal como se ve en
    ppp > interfaces del Mikrotik.

    Si se pasa `node` (RouterNode), la conexión usa las credenciales propias del
    nodo y prueba `management_ip` → `router_pub`, en vez de las credenciales
    globales del .env sobre la IP pública del secret PPPoE.
    """
    pool = None
    api = None
    if node is not None:
        try:
            from src.services.node_sync import _connect as _node_connect
            pool, api = _node_connect(node)
        except Exception as exc:
            logger.error(f"Error conectando al nodo para {pppoe_user}: {exc}")
            return {"active": False, "error": f"no se pudo conectar al router: {exc}"}
    else:
        pool, api = _connect(router_ip, port)

    if pool is None or api is None:
        return {"active": False, "error": "credenciales Mikrotik inválidas"}

    try:
        active_rows = api.get_resource('/ppp/active').get(name=pppoe_user)
        active = active_rows[0] if active_rows else None

        # El profile del plan vive en /ppp/secret, y debe leerse SIEMPRE:
        # cuando la sesión está activa el secret sigue existiendo y es la
        # única fuente confiable del plan (profile) del cliente.
        secret_rows = api.get_resource('/ppp/secret').get(name=pppoe_user)
        secret = secret_rows[0] if secret_rows else None

        iface = None
        for candidate in (f"<pppoe-{pppoe_user}>", f"pppoe-{pppoe_user}"):
            rows = api.get_resource('/interface').get(name=candidate)
            if rows:
                iface = rows[0]
                break

        # Identity del router (/system identity), útil para el operador.
        identity_rows = api.get_resource('/system/identity').get()
        identity = identity_rows[0].get("name") if identity_rows else None

        return {
            "active": bool(active),
            "uptime": (active or {}).get("uptime"),
            "local_address": (active or {}).get("address") or (active or {}).get("local-address"),
            "remote_address": (active or {}).get("caller-id") or (active or {}).get("remote-address"),
            "profile": (secret or {}).get("profile"),
            "rx_bytes": (iface or {}).get("rx-byte"),
            "tx_bytes": (iface or {}).get("tx-byte"),
            "identity": identity,
        }
    except Exception as e:
        logger.error(f"Error session stats {pppoe_user} ({router_ip}): {e}")
        return {"active": False, "error": str(e)}
    finally:
        try:
            pool.disconnect()
        except Exception:
            pass