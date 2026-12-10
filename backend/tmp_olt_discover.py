"""Probe READ-ONLY de discovery contra una OLT registrada en `olts`.

Uso (dentro del contenedor backend, cwd=/app):
    python tmp_olt_discover.py --olt-id 2

No escribe nada en la OLT: `discover()` solo envía comandos show/display.
Valida:
- login interactivo (SSH o Telnet según `olts.access_method`),
- manejo de paging y prompt,
- lectura de version / line-profile / srv-profile / tr069-profile (los datos
  necesarios para resolver los placeholders dinámicos de Huawei: line/srv/sp/in/out).
"""
import argparse
import json
import sys

from src.database import SessionLocal
from src.models.olt import Olt
from src.olt.factory import get_driver


def main(argv=None):
    parser = argparse.ArgumentParser(description="Discovery READ-ONLY de una OLT registrada")
    parser.add_argument("--olt-id", type=int, required=True)
    parser.add_argument("--out", default=None, help="guardar JSON en archivo")
    args = parser.parse_args(argv)

    db = SessionLocal()
    try:
        olt = db.get(Olt, args.olt_id)
        if not olt:
            print(f"OLT {args.olt_id} no encontrada", file=sys.stderr)
            return 1

        print(
            f"OLT #{olt.id} {olt.name} | vendor={olt.vendor} | host={olt.host} | "
            f"method={olt.access_method} | ssh={olt.ssh_port} | telnet={olt.telnet_port}",
            flush=True,
        )

        driver = get_driver(olt=olt)
        print(f"Driver: {type(driver).__name__}", flush=True)

        result = driver.discover()
        print(json.dumps(result, indent=2, ensure_ascii=False))

        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(result, fh, indent=2, ensure_ascii=False)

        return 0 if result.get("ok") else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
