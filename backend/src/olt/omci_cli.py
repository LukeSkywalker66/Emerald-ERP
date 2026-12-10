"""Ejecución OMCI por CLI interactivo (pexpect) para OLTs Huawei/ZTE.

Reemplaza a `ssh_cli.run_ssh_commands`, que unía comandos con `;` y no manejaba
modo de configuración ni paging. Aquí:

- se conecta con `SshTransport` (fallback `TelnetTransport`),
- entra en modo de configuración (secuencia propia de cada vendor),
- envía cada comando de la plantilla y resuelve paging,
- detecta errores CLI por vendor,
- sale del modo config y cierra la sesión.

El renderizado de placeholders es **seguro**: si una plantilla deja un
placeholder sin resolver (`{clave}`), el comando NO se envía. Así nunca llega a
la OLT un comando a medias.
"""
import re
from typing import Optional

from src import config
from src.olt.transport import BaseTransport, SshTransport, TelnetTransport

# Marcadores de error comunes en CLI de Huawei y ZTE.
ERROR_MARKERS = (
    "%Error",
    "Error 140303",
    "Invalid input",
    "Failure:",
    "Command is not exist",
    "Unknown command",
    "Unrecognized command",
    "%% Unrecognized",
    "not allowed",
    "access denied",
    "Parameter error",
    "Incomplete command",
)

PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def render_commands(
    commands: list,
    params: Optional[dict] = None,
    skip_unresolved: bool = True,
) -> tuple[list[str], list[dict]]:
    """Renderiza plantillas OMCI con sus params + params de runtime.

    Un comando puede ser `str` o `{"cmd": str, "params": {...}}`.
    Precedencia de sustitución: `item.params` < `params` (runtime gana, p. ej.
    `data_vlan` real de la OLT).

    Devuelve `(rendered, warnings)`; `warnings` lista comandos omitidos por
    placeholders sin resolver.
    """
    runtime = dict(params or {})
    rendered: list[str] = []
    warnings: list[dict] = []

    for item in commands or []:
        cmd: Optional[str] = None
        item_params: dict = {}
        if isinstance(item, str):
            cmd = item
        elif isinstance(item, dict):
            cmd = item.get("cmd") or ""
            item_params = dict(item.get("params") or {})
        if not cmd:
            continue

        merged = {**item_params, **runtime}
        out = cmd
        for key, value in merged.items():
            out = out.replace("{" + key + "}", str(value))

        leftover = sorted(set(PLACEHOLDER_RE.findall(out)))
        if leftover and skip_unresolved:
            warnings.append(
                {
                    "command": cmd,
                    "missing": leftover,
                    "error": "placeholder sin resolver; comando omitido",
                }
            )
            continue
        rendered.append(out)

    return rendered, warnings


def _error_in(output: str) -> Optional[str]:
    if not output:
        return None
    for marker in ERROR_MARKERS:
        if marker in output:
            return marker
    return None


def _connect_any(
    host: str,
    username: Optional[str],
    password: Optional[str],
    port: int,
    timeout: int,
    command_delay: float,
    telnet: Optional[dict],
    method: str,
    command_terminator: str = "\n",
) -> Optional[BaseTransport]:
    """Crea y conecta el transporte según `method` (auto | ssh | telnet)."""
    attempts: list[BaseTransport] = []
    if method in ("auto", "ssh"):
        attempts.append(
            SshTransport(
                host=host,
                username=username,
                password=password,
                port=port,
                timeout=timeout,
                command_delay=command_delay,
                command_terminator=command_terminator,
            )
        )
    if method in ("auto", "telnet"):
        telnet_port = int((telnet or {}).get("port") or port)
        telnet_user = (telnet or {}).get("username") or username
        telnet_pass = (telnet or {}).get("password") or password
        if telnet_user:
            attempts.append(
                TelnetTransport(
                    host=host,
                    username=telnet_user,
                    password=telnet_pass,
                    port=telnet_port,
                    timeout=timeout,
                    command_delay=command_delay,
                    command_terminator=command_terminator,
                )
            )

    for transport in attempts:
        if transport.connect():
            return transport
        transport.close()
    return None


def run_omci_commands(
    host: str,
    commands: list[str],
    username: Optional[str] = None,
    password: Optional[str] = None,
    port: int = 22,
    transport: Optional[BaseTransport] = None,
    telnet: Optional[dict] = None,
    method: str = "auto",
    enter_config: Optional[list[str]] = None,
    exit_config: Optional[list[str]] = None,
    timeout: int = 30,
    command_delay: float = 0.5,
    command_terminator: str = "\n",
    close: bool = True,
) -> dict:
    """Envía una secuencia de comandos por CLI interactivo.

    - `transport`: transporte ya conectado (para reusar sesión); si es None se
      crea uno y se cierra al final (según `close`).
    - `telnet`: dict `{port, username, password}` para el transporte Telnet.
    - `method`: `auto` (SSH → Telnet), `ssh` o `telnet`.
    - `enter_config` / `exit_config`: secuencias de modo config; sus errores se
      registran como warning y no abortan la corrida.
    """
    if not host or not commands:
        return {
            "status": False,
            "error": "host o comandos vacíos",
            "stdout": "",
            "stderr": "",
            "outputs": [],
        }

    owns_transport = False
    if transport is None:
        transport = _connect_any(
            host=host,
            username=username,
            password=password,
            port=port,
            timeout=timeout,
            command_delay=command_delay,
            telnet=telnet,
            method=method,
            command_terminator=command_terminator,
        )
        if transport is None:
            return {
                "status": False,
                "error": "No se pudo conectar por SSH ni Telnet",
                "stdout": "",
                "stderr": "",
                "outputs": [],
            }
        owns_transport = True

    outputs: list[dict] = []
    all_stdout: list[str] = []
    ok = True
    first_error: Optional[str] = None
    warnings: list[dict] = []

    sequence: list[tuple[str, bool]] = []
    for cmd in enter_config or []:
        sequence.append((cmd, False))
    for cmd in commands:
        sequence.append((cmd, True))
    for cmd in exit_config or []:
        sequence.append((cmd, False))

    try:
        for cmd, critical in sequence:
            if not cmd or not cmd.strip():
                continue
            out = transport.send_command(cmd, timeout=timeout)
            all_stdout.append(out)
            err = _error_in(out)
            outputs.append({"cmd": cmd, "output": out, "ok": err is None})
            if err:
                if critical:
                    ok = False
                    if first_error is None:
                        first_error = err
                else:
                    warnings.append({"cmd": cmd, "marker": err, "output": out})
    except Exception as exc:  # pragma: no cover
        ok = False
        first_error = str(exc)
        config.logger.warning("[OMCI] error en sesión %s: %s", host, exc)
    finally:
        if owns_transport:
            transport.close()

    return {
        "status": ok,
        "stdout": "\n".join(all_stdout),
        "stderr": "",
        "error": first_error,
        "outputs": outputs,
        "warnings": warnings,
    }
