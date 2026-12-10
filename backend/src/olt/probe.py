"""Probe OMCI standalone para discovery de combinaciones OLT × ONT.

Uso:
    python -m src.olt.probe --olt-vendor huawei --host 10.0.0.1 \
        --username root --password **** \
        --command "display version" --dry-run

No corre en runtime de la app; es herramienta de operación para probar comandos
antes de promoverlos a perfiles `tested`.
"""
import argparse
import json
import sys


def _build_driver(args):
    vendor = (args.olt_vendor or "").lower()
    omci_mode = args.omci_mode or "vendor"
    telnet = {
        "port": args.telnet_port,
        "username": args.telnet_username,
        "password": args.telnet_password,
    }
    if vendor == "huawei":
        from src.olt.huawei_ssh_driver import HuaweiSshDriver
        return HuaweiSshDriver(
            args.host, username=args.username, port=args.port,
            omci_mode=omci_mode, password=args.password, telnet=telnet,
        )
    if vendor == "zte":
        from src.olt.zte_ssh_driver import ZteSshDriver
        return ZteSshDriver(
            args.host, username=args.username, port=args.port,
            omci_mode=omci_mode, password=args.password, telnet=telnet,
        )
    raise SystemExit(f"vendor de OLT no soportado: {args.olt_vendor}")


def _load_profile_commands(profile_id: int):
    from src.database import SessionLocal
    from src.models.cpe import OltProvisioningProfile

    db = SessionLocal()
    try:
        profile = db.get(OltProvisioningProfile, profile_id)
        if not profile:
            raise SystemExit(f"perfil {profile_id} no encontrado")
        return profile.omci_template or []
    finally:
        db.close()


def _parse_params(raw: list[str]) -> dict:
    params = {}
    for item in raw or []:
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        params[key.strip()] = value.strip()
    return params


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe OMCI (discovery OLT x ONT)")
    parser.add_argument("--olt-vendor", required=True, help="Huawei | ZTE")
    parser.add_argument("--olt-model", default=None)
    parser.add_argument("--ont-vendor", default=None)
    parser.add_argument("--ont-model", default=None)
    parser.add_argument("--host", required=True, help="IP/hostname de la OLT")
    parser.add_argument("--port", type=int, default=22)
    parser.add_argument("--username", default=None)
    parser.add_argument("--password", default=None)
    parser.add_argument("--telnet-port", type=int, default=23)
    parser.add_argument("--telnet-username", default=None)
    parser.add_argument("--telnet-password", default=None)
    parser.add_argument("--profile-id", type=int, default=None, help="cargar comandos de un perfil")
    parser.add_argument("--command", action="append", default=[], help="comando CLI (repetible)")
    parser.add_argument("--param", action="append", default=[], help="param=value para renderizar plantillas (repetible)")
    parser.add_argument("--discover", action="store_true", help="sondeo de perfiles/estructura de la OLT")
    parser.add_argument("--omci-mode", choices=["vendor", "multivendor"], default=None,
                        help="modo OMCI de la OLT (default env OLT_OMCI_MODE)")
    parser.add_argument("--dry-run", action="store_true", help="no ejecutar, solo mostrar")
    parser.add_argument("--out", default=None, help="guardar salida JSON en archivo")
    args = parser.parse_args(argv)

    driver = _build_driver(args)

    if args.discover:
        result = driver.discover()
        print(json.dumps(result, indent=2))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(result, fh, indent=2)
        return 0 if result.get("ok") else 1

    commands = []
    if args.profile_id:
        commands = _load_profile_commands(args.profile_id)
    elif args.command:
        commands = [{"cmd": c} for c in args.command]

    if args.dry_run:
        from src.olt.omci_cli import render_commands
        rendered, warnings = render_commands(commands, params=_parse_params(args.param))
        print(json.dumps({
            "dry_run": True,
            "host": args.host,
            "omci_mode": driver.omci_mode,
            "commands": rendered,
            "warnings": warnings,
        }, indent=2))
        return 0 if not warnings else 1

    result = driver.send_omci(serial_number="PROBE", commands=commands)
    print(json.dumps(result, indent=2))

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)

    return 0 if result.get("status") else 1


if __name__ == "__main__":
    sys.exit(main())
