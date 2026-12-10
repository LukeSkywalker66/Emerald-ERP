"""seed perfiles OMCI (olt_provisioning_profiles) desde recetas validadas en SmartOLT

Revision ID: 2026_11_13_001
Revises: 2026_11_11_002
Create Date: 2026-11-13 00:00:00.000000

Puebla `olt_provisioning_profiles` con los templates OMCI probados en producción
(recetas ZTE §3 y Huawei §4 de `reference/olt-omci/EXTRACCION_PERFILES_OMCI.md`).

Los placeholders dinámicos por instalación son: {slot} {port} {id} {sn} {type}
{pppoe} {acs_url} {acs_user} {acs_pass}. Los valores estáticos de línea/perfil
(line/srv/traffic-table) quedan horneados por combinación OLT×ONT.

Nota: los perfiles TP-Link se marcan `tr069_supported=false` (requieren visita).
"""
import json
from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2026_11_13_001'
down_revision: Union[str, Sequence[str], None] = '2026_11_11_002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# --- Receta ZTE canónica (C600/C620), data VLAN 700 / mgmt 150 ---------------
ZTE_TEMPLATE = [
    {"cmd": "interface gpon_olt-{slot}/{port}"},
    {"cmd": "onu {id} type {type} sn {sn}"},
    {"cmd": "exit"},
    {"cmd": "interface gpon_onu-{slot}/{port}:{id}"},
    {"cmd": "vport-mode manual"},
    {"cmd": "tcont 1 profile SMARTOLT_DEFAULT_TCONT_GPON"},
    {"cmd": "tcont 2 profile SMARTOLT-VOIPMNG-10M"},
    {"cmd": "gemport 1 name internet tcont 1"},
    {"cmd": "gemport 2 name mgmtvoip tcont 2"},
    {"cmd": "vport 1 map-type vlan"},
    {"cmd": "vport-map 1 1 vlan 700"},
    {"cmd": "vport-map 1 2 vlan 150"},
    {"cmd": "exit"},
    {"cmd": "pon-onu-mng gpon_onu-{slot}/{port}:{id}"},
    {"cmd": "service vlan700 gemport 1 vlan 700"},
    {"cmd": "service vlan150 gemport 2 vlan 150"},
    {"cmd": "veip 1 port 1232 ipv4 host 2"},
    {"cmd": "wan-ip 2 ipv4 mode dhcp vlan-profile SMARTOLT_VLAN_150 host 2"},
    {"cmd": "wan 2 service tr069"},
    {"cmd": "tr069-mgmt 1 state unlock acs {acs_url} validate basic username {acs_user} password {acs_pass} tag pri 2 vlan 150"},
    {"cmd": "exit"},
    {"cmd": "interface vport-{slot}/{port}.{id}:1"},
    {"cmd": "service-port 1 user-vlan 700 vlan 700 ingress 300Mbps egress 300Mbps"},
    {"cmd": "service-port 2 user-vlan 150 vlan 150 ingress SMARTOLT-VOIPMNG-10M egress SMARTOLT-VOIPMNG-10M"},
    {"cmd": "exit"},
]


# --- Receta Huawei canónica ---------------------------------------------------
def _hw(data_vlan: int, line: str, srv: str, data_in: str = "300", data_out: str = "300") -> list:
    """§4.1 (MA5608T, data 200, line 7) y §4.2 (MA5800-X2, data 120, line 8/10)."""
    return [
        {"cmd": "interface gpon 0/{slot}"},
        {
            "cmd": 'ont add {port} {id} sn-auth "{sn}" omci ont-lineprofile-id {line} ont-srvprofile-id {srv} desc "{pppoe}"',
            "params": {"line": line, "srv": srv},
        },
        {"cmd": "ont ipconfig {port} {id} dhcp vlan 150 priority 2"},
        {"cmd": "ont tr069-server-config {port} {id} profile-id 3"},
        {"cmd": "quit"},
        {
            "cmd": f"service-port {{sp}} vlan {data_vlan} gpon 0/{{slot}}/{{port}} ont {{id}} gemport 1 multi-service user-vlan {data_vlan} tag-transform translate inbound traffic-table index {data_in} outbound traffic-table index {data_out}",
        },
        {
            "cmd": "service-port {sp2} vlan 150 gpon 0/{slot}/{port} ont {id} gemport 2 multi-service user-vlan 150 tag-transform translate inbound traffic-table index 7 outbound traffic-table index 7",
        },
    ]


# Wildcard Huawei×Huawei: placeholders dinámicos (line/srv/sp/in/out) → fail-safe
# hasta que se resuelvan en runtime (discovery). Nunca se envía un comando a medias.
_HW_WILDCARD = [
    {"cmd": "interface gpon 0/{slot}"},
    {"cmd": 'ont add {port} {id} sn-auth "{sn}" omci ont-lineprofile-id {line} ont-srvprofile-id {srv} desc "{pppoe}"'},
    {"cmd": "ont ipconfig {port} {id} dhcp vlan 150 priority 2"},
    {"cmd": "ont tr069-server-config {port} {id} profile-id {tr069_profile}"},
    {"cmd": "quit"},
    {"cmd": "service-port {sp} vlan {data_vlan} gpon 0/{slot}/{port} ont {id} gemport 1 multi-service user-vlan {data_vlan} tag-transform translate inbound traffic-table index {in} outbound traffic-table index {out}"},
    {"cmd": "service-port {sp2} vlan {mgmt_vlan} gpon 0/{slot}/{port} ont {id} gemport 2 multi-service user-vlan {mgmt_vlan} tag-transform translate inbound traffic-table index {in} outbound traffic-table index {out}"},
]


def _upsert(
    bind,
    olt_vendor: str,
    olt_model: Optional[str],
    ont_vendor: str,
    ont_model: Optional[str],
    template: Optional[list],
    tr069_supported: bool = True,
    evidence: str = "",
) -> None:
    model_eq = "olt_model = :olt_model" if olt_model else "olt_model IS NULL"
    ont_eq = "ont_model = :ont_model" if ont_model else "ont_model IS NULL"
    params = {
        "olt_vendor": olt_vendor,
        "olt_model": olt_model,
        "ont_vendor": ont_vendor,
        "ont_model": ont_model,
    }
    exists = bind.execute(
        sa.text(
            f"SELECT 1 FROM olt_provisioning_profiles "
            f"WHERE olt_vendor = :olt_vendor AND {model_eq} "
            f"AND ont_vendor = :ont_vendor AND {ont_eq} AND version = 1"
        ),
        params,
    ).first()
    if exists:
        return

    bind.execute(
        sa.text(
            "INSERT INTO olt_provisioning_profiles "
            "(olt_vendor, olt_model, ont_vendor, ont_model, omci_template, tr069_supported, status, version, tested_at, tested_by, evidence) "
            "VALUES (:olt_vendor, :olt_model, :ont_vendor, :ont_model, CAST(:template AS jsonb), :tr069_supported, 'tested', 1, CURRENT_TIMESTAMP, 'SmartOLT', :evidence)"
        ),
        {
            **params,
            "template": json.dumps(template) if template is not None else None,
            "tr069_supported": tr069_supported,
            "evidence": evidence,
        },
    )


def upgrade() -> None:
    bind = op.get_bind()
    evidence_zte = "receta ZTE §3 (SmartOLT) - reference/olt-omci/EXTRACCION_PERFILES_OMCI.md"
    evidence_hw = "receta Huawei §4 (SmartOLT) - reference/olt-omci/EXTRACCION_PERFILES_OMCI.md"

    # ZTE C600/C620 (data VLAN 700, mgmt 150)
    for model in ("C600", "C620"):
        _upsert(bind, "zte", model, "zte", "F670L", ZTE_TEMPLATE, evidence=evidence_zte)
        _upsert(bind, "zte", model, "huawei", "EG8141A5", ZTE_TEMPLATE, evidence=evidence_zte)
        _upsert(bind, "zte", model, "huawei", "EG8041X6-10", ZTE_TEMPLATE, evidence=evidence_zte)
        _upsert(bind, "zte", model, "zte", None, ZTE_TEMPLATE, evidence=evidence_zte)
        _upsert(bind, "zte", model, "huawei", None, ZTE_TEMPLATE, evidence=evidence_zte)
    # Fallback ZTE cualquier OLT × ZTE/Huawei
    _upsert(bind, "zte", None, "zte", None, ZTE_TEMPLATE, evidence=evidence_zte)
    _upsert(bind, "zte", None, "huawei", None, ZTE_TEMPLATE, evidence=evidence_zte)

    # Huawei MA5608T (data VLAN 200, lineprofile 7 fijo)
    for ont_model, srv in (("EG8041X6-10", "25"), ("HG8546M", "1"), ("EG8141A5", "4"), ("IC405WSG", "11")):
        _upsert(bind, "huawei", "MA5608T", "huawei", ont_model, _hw(200, "7", srv), evidence=evidence_hw)

    # Huawei MA5800-X2 (data VLAN 120, line 8 / ZTE F670L line 10)
    for ont_model, line, srv in (
        ("EG8021V5", "8", "22"),
        ("HG8546M", "8", "3"),
        ("EG8041X6-10", "8", "28"),
        ("EG8141A5", "8", "1"),
    ):
        _upsert(bind, "huawei", "MA5800-X2", "huawei", ont_model, _hw(120, line, srv, data_in="{in}", data_out="{out}"), evidence=evidence_hw)
    _upsert(bind, "huawei", "MA5800-X2", "zte", "F670L", _hw(120, "10", "12", data_in="{in}", data_out="{out}"), evidence=evidence_hw)

    # Wildcard Huawei×Huawei (fail-safe con placeholders dinámicos)
    _upsert(bind, "huawei", None, "huawei", None, _HW_WILDCARD, evidence="wildcard dinámico; resolver line/srv/sp/in/out por discovery")

    # TP-Link: sin OMCI TR-069 → requiere visita
    _upsert(bind, "tplink", None, "tplink", None, None, tr069_supported=False, evidence="sin OMCI TR-069; requiere visita")


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "DELETE FROM olt_provisioning_profiles "
            "WHERE evidence LIKE '%EXTRACCION_PERFILES_OMCI.md%' "
            "OR evidence LIKE 'wildcard dinámico%' OR evidence = 'sin OMCI TR-069; requiere visita'"
        )
    )
