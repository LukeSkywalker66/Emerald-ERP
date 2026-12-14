"""Seeder de activos de red: `router_nodes`, `olts` y `olt_uplinks`.

Sirve para replicar nodos/OLTs desde dev hacia staging/prod sin re-tipear todo
en la UI y, a la vez, sin copiar ciphertext que no descifraría en otro entorno
(cada entorno tiene su propia `CREDENTIALS_MASTER_KEY`).

Modos
-----
export
    Vuelca la BD a la que está conectado a un JSON, con los secretos en CLARO
    (los descifra con la `CREDENTIALS_MASTER_KEY` local).
import
    Lee el JSON y hace upsert idempotente en la BD a la que está conectado,
    re-cifrando cada secreto con la `CREDENTIALS_MASTER_KEY` del entorno destino.

Uso (dentro del contenedor backend, WORKDIR=/app)
-------------------------------------------------
  # 1) En DEV: volcar (el JSON queda con secretos en claro)
  docker compose -f docker-compose.dev.yml exec backend python scripts/seed_network_assets.py export seed_data/network_assets.json

  # 2) Copiar el JSON a prod (scp/rsync) y borrarlo de dev al terminar.

  # 3) En PROD: importar (re-cifra con la key de prod)
  docker compose exec backend python scripts/seed_network_assets.py import seed_data/network_assets.json

Seguridad
---------
- El JSON exportado contiene secretos en claro: está ignorado por git
  (`backend/.gitignore` → `seed_data/`). Borrarlo después del import.
- Idempotente: los nodos/OLTs se matchean por `name`; los uplinks por
  (olt, node, vlan, role). Se puede re-ejecutar sin duplicar.
- No se seedea `olts.node_id` (FK legacy a `nodes` de ISPCube): se reconstruye
  solo con la sincronización de SmartOLT vía `smartolt_olt_id`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

# Garantiza que `src` sea importable aunque el script se ejecute desde scripts/.
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.database import SessionLocal
from src.models.node import RouterNode
from src.models.olt import Olt, OltUplink
from src.utils.crypto import decrypt_secret, encrypt_secret


def export_data(db) -> dict:
    node_id_to_name = {n.id: n.name for n in db.query(RouterNode).all()}

    nodes = []
    for n in db.query(RouterNode).order_by(RouterNode.id).all():
        nodes.append(
            {
                "name": n.name,
                "ispcube_node_id": n.ispcube_node_id,
                "ispcube_name": n.ispcube_name,
                "management_ip": n.management_ip,
                "api_port": n.api_port,
                "api_user": n.api_user,
                "api_password": decrypt_secret(n.api_password_enc),
                "router_pub": n.router_pub,
                "identities": n.identities,
                "enabled": n.enabled,
            }
        )

    olts = []
    for o in db.query(Olt).order_by(Olt.id).all():
        uplinks = []
        for u in (
            db.query(OltUplink)
            .filter(OltUplink.olt_id == o.id)
            .order_by(OltUplink.id)
            .all()
        ):
            uplinks.append(
                {
                    "node": node_id_to_name.get(u.node_id),
                    "vlan": u.vlan,
                    "role": u.role,
                    "source": u.source,
                    "confidence": u.confidence,
                    "evidence": u.evidence,
                }
            )
        olts.append(
            {
                "name": o.name,
                "vendor": o.vendor,
                "model": o.model,
                "smartolt_olt_id": o.smartolt_olt_id,
                "host": o.host,
                "ssh_port": o.ssh_port,
                "ssh_username": o.ssh_username,
                "ssh_password": decrypt_secret(o.ssh_password_enc),
                "snmp_version": o.snmp_version,
                "snmp_port": o.snmp_port,
                "snmp_community": decrypt_secret(o.snmp_community_enc),
                "omci_mode": o.omci_mode,
                "data_vlan": o.data_vlan,
                "enabled": o.enabled,
                "access_method": o.access_method,
                "telnet_port": o.telnet_port,
                "telnet_username": o.telnet_username,
                "telnet_password": decrypt_secret(o.telnet_password_enc),
                "uplinks": uplinks,
            }
        )

    return {"nodes": nodes, "olts": olts}


def upsert_node(db, n: dict) -> RouterNode:
    node = db.query(RouterNode).filter(RouterNode.name == n["name"]).first()
    if node is None:
        node = RouterNode(name=n["name"])
        db.add(node)

    node.ispcube_node_id = n.get("ispcube_node_id")
    node.ispcube_name = n.get("ispcube_name")
    node.management_ip = n.get("management_ip") or ""
    node.api_port = int(n.get("api_port") or 8728)
    node.api_user = n.get("api_user")
    if n.get("api_password"):
        node.api_password_enc = encrypt_secret(n["api_password"])
    node.router_pub = n.get("router_pub")
    node.identities = n.get("identities")
    node.enabled = bool(n.get("enabled", True))
    return node


def upsert_olt(db, o: dict) -> Olt:
    olt = db.query(Olt).filter(Olt.name == o["name"]).first()
    if olt is None:
        olt = Olt(name=o["name"])
        db.add(olt)

    olt.vendor = o.get("vendor") or "huawei"
    olt.model = o.get("model")
    olt.smartolt_olt_id = o.get("smartolt_olt_id")
    olt.host = o.get("host") or ""
    olt.ssh_port = int(o.get("ssh_port") or 22)
    olt.ssh_username = o.get("ssh_username")
    if o.get("ssh_password"):
        olt.ssh_password_enc = encrypt_secret(o["ssh_password"])
    olt.snmp_version = o.get("snmp_version") or "2c"
    olt.snmp_port = int(o.get("snmp_port") or 161)
    if o.get("snmp_community"):
        olt.snmp_community_enc = encrypt_secret(o["snmp_community"])
    olt.omci_mode = o.get("omci_mode") or "vendor"
    olt.data_vlan = o.get("data_vlan")
    olt.enabled = bool(o.get("enabled", True))
    olt.access_method = o.get("access_method") or "auto"
    olt.telnet_port = int(o.get("telnet_port") or 23)
    olt.telnet_username = o.get("telnet_username")
    if o.get("telnet_password"):
        olt.telnet_password_enc = encrypt_secret(o["telnet_password"])
    return olt


def upsert_uplink(db, olt: Olt, uplink: dict) -> None:
    node_name = uplink.get("node")
    if not node_name:
        print(f"  [warn] uplink de OLT '{olt.name}' sin nodo; omitido")
        return
    node = db.query(RouterNode).filter(RouterNode.name == node_name).first()
    if node is None:
        print(f"  [warn] nodo '{node_name}' no existe; uplink de OLT '{olt.name}' omitido")
        return

    role = uplink.get("role") or "uplink"
    existing = (
        db.query(OltUplink)
        .filter(
            OltUplink.olt_id == olt.id,
            OltUplink.node_id == node.id,
            OltUplink.vlan == uplink.get("vlan"),
            OltUplink.role == role,
        )
        .first()
    )
    if existing is None:
        existing = OltUplink(olt_id=olt.id, node_id=node.id)
        db.add(existing)

    existing.vlan = uplink.get("vlan")
    existing.role = role
    existing.source = uplink.get("source") or "auto"
    existing.confidence = uplink.get("confidence") or "high"
    existing.evidence = uplink.get("evidence")


def import_data(db, data: dict) -> None:
    for n in data.get("nodes", []):
        upsert_node(db, n)
    for o in data.get("olts", []):
        upsert_olt(db, o)
    db.flush()

    for o in data.get("olts", []):
        olt = db.query(Olt).filter(Olt.name == o["name"]).first()
        if olt is None:
            continue
        for uplink in o.get("uplinks", []):
            upsert_uplink(db, olt, uplink)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["export", "import"])
    parser.add_argument("path", help="ruta del JSON (relativa a /app)")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.mode == "export":
            data = export_data(db)
            with open(args.path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            print(
                f"Exportado: {len(data['nodes'])} nodos, {len(data['olts'])} OLTs -> {args.path}"
            )
        else:
            with open(args.path, encoding="utf-8") as fh:
                data = json.load(fh)
            import_data(db, data)
            db.commit()
            print(
                f"Importado: {len(data.get('nodes', []))} nodos, "
                f"{len(data.get('olts', []))} OLTs"
            )
    finally:
        db.close()


if __name__ == "__main__":
    main()
