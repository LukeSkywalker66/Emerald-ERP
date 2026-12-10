"""Helper SSH/CLI para drivers de OLT (OMCI).

Usa el binario `ssh` del sistema. Soporta OLTs viejas (servidores SSH legacy):

- algoritmos legacy (`aes128-cbc`, `hmac-sha1`, `diffie-hellman-group1-sha1`,
  `ssh-rsa`) que OpenSSH moderno deshabilita por defecto;
- autenticación por password vía `sshpass` (si se provee password), sin exponer
  el password en la línea de comandos (se pasa por variable de entorno).

En producción conviene evaluar `paramiko`/`netmiko` con vault de credenciales.
"""
import os
import subprocess
from typing import Optional


# OLTs viejas (MA5608T/MA5800 con SSH antiguo): OpenSSH moderno deshabilita estos
# algoritmos por defecto. Se agregan (sintaxis `+`) para poder conectar.
SSH_LEGACY_OPTIONS = [
    "-o", "Ciphers=+aes128-cbc,aes192-cbc,aes256-cbc",
    "-o", "MACs=+hmac-sha1",
    "-o", "KexAlgorithms=+diffie-hellman-group1-sha1",
    "-o", "HostKeyAlgorithms=+ssh-rsa",
    "-o", "PubkeyAcceptedKeyTypes=+ssh-rsa",
    "-o", "RekeyLimit=0",
    "-o", "ServerAliveInterval=0",
    "-o", "TCPKeepAlive=no",
]


def run_ssh_commands(
    host: str,
    commands: list[str],
    username: Optional[str] = None,
    port: int = 22,
    timeout: int = 30,
    password: Optional[str] = None,
    legacy: bool = True,
) -> dict:
    """Ejecuta comandos CLI en la OLT vía SSH y devuelve stdout/stderr.

    - `password`: si se provee, usa `sshpass` (auth por password). Sin password,
      usa key-auth (`BatchMode`).
    - `legacy`: agrega los algoritmos legacy para OLTs viejas.
    """
    if not host or not commands:
        return {"status": False, "error": "host o comandos vacíos", "stdout": "", "stderr": ""}

    user_prefix = f"{username}@" if username else ""
    target = f"{user_prefix}{host}"

    ssh_cmd = [
        "ssh",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-p", str(port),
    ]
    if not password:
        # Sin password → solo key-auth (no colgarse en prompt de password).
        ssh_cmd += ["-o", "BatchMode=yes"]
    if legacy:
        ssh_cmd += SSH_LEGACY_OPTIONS
    ssh_cmd.append(target)
    ssh_cmd.append(" ; ".join(commands))

    env = None
    if password:
        # El password viaja por SSHPASS (no queda en el argv / lista de procesos).
        env = dict(os.environ, SSHPASS=password)
        ssh_cmd = ["sshpass", "-e", *ssh_cmd]

    try:
        proc = subprocess.run(
            ssh_cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return {
            "status": proc.returncode == 0,
            "stdout": proc.stdout or "",
            "stderr": proc.stderr or "",
            "returncode": proc.returncode,
        }
    except FileNotFoundError:
        missing = "sshpass" if password else "ssh"
        return {"status": False, "error": f"binario {missing} no disponible", "stdout": "", "stderr": ""}
    except subprocess.TimeoutExpired:
        return {"status": False, "error": "timeout en SSH", "stdout": "", "stderr": ""}
    except Exception as exc:  # pragma: no cover
        return {"status": False, "error": str(exc), "stdout": "", "stderr": ""}
