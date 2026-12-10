import csv
import logging
import os
import re
import socket
from datetime import datetime
from typing import Dict, List

from netmiko import ConnectHandler
from config import ACS, OLT_MAP, get_zte_injection_params


TRADUCTOR_MODELOS = {
    "F670LV9.0": "F670LV9.0",
    "EG8021V5": "EG8021V5",
    "EG8141A5": "EG8141A5",
    "IC405WSG": "IC405WSG",
    "IC425ETB": "IC425ETB",
}


REQUIRED_COLUMNS = ["PON_DESTINO", "ZTE_ONU_ID", "SN", "PPPoE_USER", "ONT_MODEL", "ONT_MODE"]
ZTE_INJECTION_PARAMS = get_zte_injection_params()


def _without_dss_hostkey(logger):
    try:
        import paramiko
    except Exception as exc:
        logger(f"[WARN] Paramiko no disponible para ajustar ssh-dss: {exc}")
        return None

    old_pubkeys = getattr(paramiko.Transport, "_preferred_pubkeys", None)
    old_keys = getattr(paramiko.Transport, "_preferred_keys", None)
    changed = False

    def _remove_dss(pref):
        if pref and "ssh-dss" in pref:
            return tuple(key for key in pref if key != "ssh-dss"), True
        return pref, False

    if old_pubkeys is not None:
        new_pubkeys, changed_pub = _remove_dss(old_pubkeys)
        if changed_pub:
            paramiko.Transport._preferred_pubkeys = new_pubkeys
            changed = True

    if old_keys is not None:
        new_keys, changed_keys = _remove_dss(old_keys)
        if changed_keys:
            paramiko.Transport._preferred_keys = new_keys
            changed = True

    if changed:
        logger("[INFO] Forzando host key sin ssh-dss para esta conexion")

    return (old_pubkeys, old_keys)


def _restore_dss_hostkey(state):
    if not state:
        return
    old_pubkeys, old_keys = state
    try:
        import paramiko
    except Exception:
        return

    if old_pubkeys is not None:
        paramiko.Transport._preferred_pubkeys = old_pubkeys
    if old_keys is not None:
        paramiko.Transport._preferred_keys = old_keys


def load_migration_csv(file_path: str) -> List[Dict[str, str]]:
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV sin cabeceras")

        missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
        if missing:
            raise ValueError(f"CSV inválido: faltan columnas {missing}")

        rows = []
        for row in reader:
            cleaned = {k: (row.get(k) or "").strip() for k in REQUIRED_COLUMNS}
            if not cleaned["PON_DESTINO"] or not cleaned["ZTE_ONU_ID"] or not cleaned["SN"] or not cleaned["PPPoE_USER"]:
                continue
            rows.append(cleaned)
        return rows


def _pon_base(pon_destino: str) -> str:
    value = (pon_destino or "").strip()
    return value.replace("gpon_olt-", "", 1)


def _resolve_zte_profiles(olt_name: str):
    cfg = OLT_MAP.get(olt_name) or {}

    tcont_profile = (
        (cfg.get("zte_tcont_profile") or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("tcont_profile", "SMARTOLT-300Mbps-UP")).strip()
        or "SMARTOLT-300Mbps-UP"
    )
    down_profile = (
        (cfg.get("zte_down_profile") or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("down_profile", "SMARTOLT-300Mbps-DOWN")).strip()
        or "SMARTOLT-300Mbps-DOWN"
    )
    tr069_profile_id = (
        (cfg.get("zte_tr069_profile_id") or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("tr069_profile_id", "1")).strip()
        or "1"
    )
    return tcont_profile, down_profile, tr069_profile_id


def build_row_commands(
    row: Dict[str, str],
    tcont_profile: str | None = None,
    down_profile: str | None = None,
    tr069_profile_id: str | None = None,
    vlan_id: str | None = None,
) -> List[str]:
    pon_destino = row["PON_DESTINO"]
    zte_onu_id = row["ZTE_ONU_ID"]
    sn = row["SN"].replace(":", "")
    pppoe_user = row["PPPoE_USER"]
    ont_model = row["ONT_MODEL"]
    ont_mode = (row["ONT_MODE"] or "BRIDGE").upper()
    vlan_id = (
        (vlan_id or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("vlan_id", "700")).strip()
        or "700"
    )
    tcont_profile = (
        (tcont_profile or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("tcont_profile", "SMARTOLT-300Mbps-UP")).strip()
        or "SMARTOLT-300Mbps-UP"
    )
    down_profile = (
        (down_profile or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("down_profile", "SMARTOLT-300Mbps-DOWN")).strip()
        or "SMARTOLT-300Mbps-DOWN"
    )
    tr069_profile_id = (
        (tr069_profile_id or "").strip()
        or str(ZTE_INJECTION_PARAMS.get("tr069_profile_id", "1")).strip()
        or "1"
    )

    modelo_seguro = TRADUCTOR_MODELOS.get(ont_model)
    if not modelo_seguro:
        # ONT_MODEL sin traducción explícita (p. ej. TPLINK): el type ZTE
        # se elige según el modo de la ONU.
        if ont_mode == "BRIDGE":
            modelo_seguro = ZTE_INJECTION_PARAMS.get("onu_type_bridge", "TX-6610")
        else:
            modelo_seguro = ZTE_INJECTION_PARAMS.get("onu_type_router", "XC220-G3")
    pon_base = _pon_base(pon_destino)

    common = [
        f"interface {pon_destino}",
        f"onu {zte_onu_id} type {modelo_seguro} sn {sn}",
        "exit",
        f"interface gpon_onu-{pon_base}:{zte_onu_id}",
        f"name {pppoe_user}",
        f"description {pppoe_user}",
        f"tcont 1 profile {tcont_profile}",
        "gemport 1 name internet tcont 1",
        "exit",
    ]

    if ont_mode == "ROUTER":
        tail = [
            f"pon-onu-mng gpon_onu-{pon_base}:{zte_onu_id}",
            f"service vlan{vlan_id} gemport 1 vlan {vlan_id}",
            "veip 1",
            "exit",
            f"interface vport-{pon_base}.{zte_onu_id}:1",
            f"service-port 1 user-vlan {vlan_id} vlan {vlan_id}",
            f"qos traffic-policy {down_profile} direction egress",
            "exit",
        ]
    else:
        tail = [
            f"pon-onu-mng gpon_onu-{pon_base}:{zte_onu_id}",
            "dhcp-ip ethuni eth_0/1 from-internet",
            "dhcp-ip ethuni eth_0/2 from-internet",
            "dhcp-ip ethuni eth_0/3 from-internet",
            "dhcp-ip ethuni eth_0/4 from-internet",
            f"service vlan{vlan_id} gemport 1 vlan {vlan_id}",
            f"vlan port eth_0/1 mode tag vlan {vlan_id}",
            f"vlan port eth_0/2 mode tag vlan {vlan_id}",
            f"vlan port eth_0/3 mode tag vlan {vlan_id}",
            f"vlan port eth_0/4 mode tag vlan {vlan_id}",
            "exit",
            f"interface vport-{pon_base}.{zte_onu_id}:1",
            f"service-port 1 user-vlan {vlan_id} vlan {vlan_id}",
            f"qos traffic-policy {down_profile} direction egress",
            "exit",
        ]

    return common + tail


def _has_error(output: str) -> bool:
    text = (output or "").lower()
    return any(token in text for token in ["error", "invalid", "failed", "failure"])


def _find_onu_by_sn(baseinfo_output: str, sn: str):
    """
    Busca un SN en la salida de 'show gpon onu baseinfo <pon>'.
    Devuelve el OnuIndex (int) si lo encuentra; None si no aparece.
    """
    sn_upper = (sn or "").strip().upper()
    if not sn_upper:
        return None
    for line in (baseinfo_output or "").splitlines():
        if sn_upper not in line.upper():
            continue
        match = re.search(r"\b(\d{1,4})\b", line)
        if match:
            return int(match.group(1))
        return None
    return None


def _onu_phase_is_online(state_output: str, onu_id: int):
    """
    Determina si una ONU está online según 'show gpon onu state <pon>'.
    Devuelve True (online), False (offline) o None (desconocido).
    """
    if onu_id is None:
        return None
    for line in (state_output or "").splitlines():
        match = re.match(r"^\s*(\d{1,4})\b", line)
        if not match:
            continue
        if int(match.group(1)) != int(onu_id):
            continue
        low = line.lower()
        if re.search(r"\b(working|online|active)\b", low):
            return True
        if re.search(r"\b(offline|los|lofi|initial|dormant|down)\b", low):
            return False
        return None
    return None


def _query_pon_info(conn, pon_destino: str, logger):
    """
    Ejecuta una sola vez por PON los comandos de consulta y devuelve
    (baseinfo_output, state_output). El resultado se cachea en el llamador.
    """
    baseinfo = ""
    state = ""
    for kind, cmd in (
        ("baseinfo", f"show gpon onu baseinfo {pon_destino}"),
        ("state", f"show gpon onu state {pon_destino}"),
    ):
        try:
            out = conn.send_command_timing(cmd, read_timeout=20) or ""
        except Exception as exc:
            logger(f"[WARN] No se pudo ejecutar '{cmd}': {exc}")
            out = ""
        if kind == "baseinfo":
            baseinfo = out
        else:
            state = out
    return baseinfo, state


def run_preprovision_zte(
    ip: str,
    username: str,
    password: str,
    rows: List[Dict[str, str]],
    logger,
    port: int = 22,
    dry_run: bool = True,
    olt_name: str = "",
    vlan_id: str | None = None,
):
    ok_count = 0
    err_count = 0
    skipped_count = 0

    host = (ip or "").strip()
    user = (username or "").strip()
    port = int(port or 22)
    resolved = ""
    if host:
        try:
            resolved = socket.gethostbyname(host)
        except Exception as exc:
            resolved = f"<resolve_error: {exc}>"

    prefix = f"ZTE {olt_name}".strip()
    if prefix == "ZTE":
        prefix = "ZTE"
    if resolved and resolved != host:
        conn_msg = f"[INFO] Conexion SSH {prefix} -> host={host} resolved={resolved} user={user} port={port}"
    else:
        conn_msg = f"[INFO] Conexion SSH {prefix} -> host={host} user={user} port={port}"

    logger(conn_msg)
    logging.info(conn_msg)

    if dry_run:
        logger("[WARN] Modo simulación activo: no se enviarán comandos a la OLT")
        tcont_profile, down_profile, tr069_profile_id = _resolve_zte_profiles(olt_name)
        logger(f"[INFO] ACS TR-069: {ACS['ip']}:{ACS['port']} user={ACS['user']}")
        logger(f"[INFO] VLAN ZTE: {vlan_id}")
        logger(f"[INFO] Perfiles ZTE: tcont={tcont_profile} down={down_profile} tr069_profile={tr069_profile_id}")
        for row in rows:
            sn = row["SN"].replace(":", "")
            user = row["PPPoE_USER"]
            pon_destino = row["PON_DESTINO"]
            logger(f"[INFO] [SIMULACION] Provisionando SN {sn} para el usuario {user} en {pon_destino}...")
            commands = build_row_commands(
                row,
                tcont_profile=tcont_profile,
                down_profile=down_profile,
                tr069_profile_id=tr069_profile_id,
                vlan_id=vlan_id,
            )
            logger(f"[INFO] [SIMULACION] {len(commands)} comandos generados")
            for cmd in commands:
                logger(f"[INFO] [CMD] {cmd}")
            ok_count += 1
        return {"ok": ok_count, "error": err_count, "skipped": skipped_count, "total": len(rows)}

    tcont_profile, down_profile, tr069_profile_id = _resolve_zte_profiles(olt_name)
    logger(f"[INFO] ACS TR-069: {ACS['ip']}:{ACS['port']} user={ACS['user']}")
    logger(f"[INFO] VLAN ZTE: {vlan_id}")
    logger(f"[INFO] Perfiles ZTE: tcont={tcont_profile} down={down_profile} tr069_profile={tr069_profile_id}")

    os.makedirs("logs", exist_ok=True)
    session_log_path = os.path.join(
        "logs",
        f"zte_injection_session_{datetime.now().strftime('%Y%m%d-%H%M%S')}.log",
    )
    logger(f"[INFO] Session log Netmiko: {session_log_path}")

    restore_state = _without_dss_hostkey(logger)
    try:
        conn = ConnectHandler(
            device_type="zte_zxros",
            host=host,
            username=user,
            password=password,
            port=port,
            fast_cli=False,
            session_log=session_log_path,
        )
    finally:
        _restore_dss_hostkey(restore_state)

    pon_cache: Dict[str, tuple] = {}

    try:
        conn.send_command_timing("configure terminal")

        for row in rows:
            sn = row["SN"].replace(":", "")
            user = row["PPPoE_USER"]
            pon_destino = row["PON_DESTINO"]
            logger(f"[INFO] Provisionando SN {sn} para el usuario {user} en {pon_destino}...")

            # Detección de ONU ya existente (una consulta por PON, cacheada).
            if pon_destino not in pon_cache:
                pon_cache[pon_destino] = _query_pon_info(conn, pon_destino, logger)
            baseinfo, state = pon_cache[pon_destino]
            existing_id = _find_onu_by_sn(baseinfo, sn)
            if existing_id is not None:
                auto_recreate = ZTE_INJECTION_PARAMS.get("auto_recreate", False)
                online = _onu_phase_is_online(state, existing_id)
                if not auto_recreate:
                    logger(f"[SKIP] SN {sn} ya existe en {pon_destino} (ONU {existing_id}); auto_recreate=off, no se reingresa.")
                    skipped_count += 1
                    continue
                if online is not False:
                    reason = "online" if online is True else "estado no confirmado offline"
                    logger(f"[SKIP] SN {sn} ya existe (ONU {existing_id}) y está {reason}; se protege y no se borra.")
                    skipped_count += 1
                    continue
                logger(f"[DELETE] SN {sn} existente offline (ONU {existing_id}); se elimina para reingresar.")
                conn.send_command_timing(f"interface {pon_destino}")
                out_del = conn.send_command_timing(f"no onu {existing_id}")
                conn.send_command_timing("exit")
                if _has_error(out_del):
                    logger(f"[ERROR] No se pudo eliminar la ONU {existing_id} para el SN {sn}; se omite.")
                    err_count += 1
                    continue

            commands = build_row_commands(
                row,
                tcont_profile=tcont_profile,
                down_profile=down_profile,
                tr069_profile_id=tr069_profile_id,
                vlan_id=vlan_id,
            )
            row_error = False

            for cmd in commands:
                logger(f"[INFO] [CMD] {cmd}")
                out = conn.send_command_timing(cmd)
                if _has_error(out):
                    logger(f"[ERROR] Fallo en la inyección de {sn}. Omitiendo y continuando con el siguiente")
                    row_error = True
                    err_count += 1
                    # Reset de contexto para siguiente fila
                    conn.send_command_timing("end")
                    conn.send_command_timing("configure terminal")
                    break

            if not row_error:
                ok_count += 1

        conn.send_command_timing("exit")
        return {"ok": ok_count, "error": err_count, "skipped": skipped_count, "total": len(rows)}
    finally:
        conn.disconnect()
