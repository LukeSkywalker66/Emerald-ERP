from netmiko import ConnectHandler

def _resolve_device_type(vendor):
    v = (vendor or "huawei").strip().lower()
    if v == "zte":
        return "zte_zxros"
    return "huawei"


def connect_olt(ip, user, password, port, vendor="huawei"):
    """Devuelve una sesión Netmiko ya elevada si es necesario."""
    dev = {
        "device_type": _resolve_device_type(vendor),
        "host": ip,
        "username": user,
        "password": password,
        "global_cmd_verify": False,   # <--- evita la espera del patrón
        "fast_cli": False,
        "session_log": "session.txt",  # opcional
        "port": port
    }
    conn = ConnectHandler(**dev)
    
    return conn

def close_olt(conn):
    try:
        conn.disconnect()
    except Exception:
        pass
