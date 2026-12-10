"""Deploy del `telegraf.conf` al servidor de telemetría vía SSH.

Flujo seguro:
1. Backup del config actual (`.bak.emerald`).
2. Escritura atómica: copiar a `.tmp` remoto y `mv` sobre el destino.
3. Validación con `telegraf --test --config <main>`.
4. Si la validación pasa, `systemctl restart telegraf`.

NOTA: Telegraf NO recarga el config con SIGHUP (`systemctl reload`); hay que
hacer `restart` para que tome inputs/processors/outputs nuevos.

Credenciales desde `.env`: LOG_SERVER_HOST/PORT/USER + SSH_KEY_PATH (preferida)
o SSH_PASSWORD (fallback con sshpass). El binario sshpass/openssh-client ya están
instalados en la imagen del backend.
"""
from __future__ import annotations

import subprocess

from src import config


def _target() -> str:
    return f"{config.LOG_SERVER_USER}@{config.LOG_SERVER_HOST}"


def _ssh_base_args() -> list[str]:
    args = [
        "-p", str(config.LOG_SERVER_PORT),
        "-o", "StrictHostKeyChecking=accept-new",
        # known_hosts en /tmp: el ~/.ssh se monta read-only y accept-new no
        # puede escribir en /root/.ssh/known_hosts (genera warning).
        "-o", "UserKnownHostsFile=/tmp/emerald_known_hosts",
        "-o", "ConnectTimeout=" + str(config.LOG_SERVER_SSH_TIMEOUT_SEC),
        "-o", "BatchMode=yes",
    ]
    if config.LOG_SERVER_SSH_KEY_PATH:
        args += ["-i", config.LOG_SERVER_SSH_KEY_PATH]
        return ["ssh", *args]

    if config.LOG_SERVER_SSH_PASSWORD:
        # Fallback con sshpass (menos seguro; preferir SSH_KEY_PATH).
        return ["sshpass", "-p", config.LOG_SERVER_SSH_PASSWORD, "ssh", *args]

    return ["ssh", *args]


def _run_ssh(remote_cmd: str, timeout: int = 60) -> tuple[int, str]:
    cmd = _ssh_base_args() + [_target(), remote_cmd]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout + "\n" + proc.stderr).strip()


def deploy_config(content: str) -> dict:
    """Publica `content` como `telegraf.conf` y recarga el servicio si valida."""
    if not config.LOG_SERVER_HOST:
        return {"ok": False, "detail": "LOG_SERVER_HOST no configurado en .env"}

    main = config.TELEGRAF_CONFIG_MAIN
    tmp = main + ".emerald.tmp"

    # 1. Backup + escritura atómica (cat a tmp remoto y mv).
    write_cmd = (
        f"cp {main} {main}.bak.emerald 2>/dev/null; "
        f"cat > {tmp} && mv {tmp} {main}"
    )
    try:
        proc = subprocess.run(
            _ssh_base_args() + [_target(), write_cmd],
            input=content,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "detail": "timeout SSH al escribir el config"}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "detail": f"SSH falló: {exc}"}

    if proc.returncode != 0:
        return {"ok": False, "detail": (proc.stdout + proc.stderr)[:500]}

    # 2. Validar con telegraf --test.
    rc, out = _run_ssh(f"{config.TELEGRAF_BIN} --test --config {main}", timeout=180)
    if rc != 0:
        return {"ok": False, "detail": f"telegraf --test falló:\n{out[:1200]}"}

    # 3. Reiniciar (sudo si el usuario SSH no es root). Telegraf no recarga con HUP.
    sudo = "" if config.LOG_SERVER_USER == "root" else "sudo "
    rc2, out2 = _run_ssh(f"{sudo}systemctl restart {config.TELEGRAF_SYSTEMD_SERVICE}", timeout=60)
    if rc2 != 0:
        return {"ok": False, "detail": f"systemctl restart falló:\n{out2[:500]}"}

    return {
        "ok": True,
        "detail": "Telegraf validado y recargado",
        "test_output": out[:1200],
    }
