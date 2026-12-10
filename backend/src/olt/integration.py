"""Orquestador de integración/onboarding de una OLT.

Pipeline (cada paso se persiste en `olt_integration_steps` para el log en pantalla):
1. conectar (SSH legacy → Telnet fallback)
2. detectar vendor/modelo/firmware
3. provisionar SNMP (opt-in, idempotente, solo lectura)
4. discovery de OIDs (snmpwalk)
5. mapear OIDs → perfil data-driven
6. persistir (`olts` + `olt_snmp_profiles`)
"""
import json
from datetime import datetime, timezone
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from src import config
from src.models.olt import Olt
from src.models.olt_integration import OltIntegrationRun, OltIntegrationStep, OltSnmpProfile
from src.olt import oid_mapper
from src.olt.transport import BaseTransport, SshTransport, TelnetTransport
from src.olt.vendors import BaseVendorAdapter, get_adapter
from src.utils.crypto import decrypt_secret

DEFAULT_COMMUNITY = "emerald_ro"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _truncate(text: str, limit: int = 4000) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[:limit] + "\n...[truncado]"


class StepRecorder:
    """Persiste los pasos del run para el log en pantalla (polling)."""

    def __init__(self, db: Session, run_id: int):
        self.db = db
        self.run_id = run_id
        self.sequence = 0

    def start(self, name: str) -> OltIntegrationStep:
        self.sequence += 1
        step = OltIntegrationStep(
            run_id=self.run_id,
            sequence=self.sequence,
            name=name,
            status="running",
            started_at=_now(),
        )
        self.db.add(step)
        self.db.commit()
        return step

    def finish(self, step: OltIntegrationStep, status: str, output: str = "") -> OltIntegrationStep:
        step.status = status
        step.output = _truncate(output)
        step.finished_at = _now()
        self.db.commit()
        return step


def _connect_transport(olt: Olt, adapter: Optional[BaseVendorAdapter] = None) -> Tuple[Optional[BaseTransport], str]:
    """Crea un transporte conectado: SSH legacy → Telnet fallback (según method)."""
    method = (olt.access_method or "auto").lower()
    ssh_pass = decrypt_secret(olt.ssh_password_enc)
    telnet_pass = decrypt_secret(olt.telnet_password_enc)
    terminator = getattr(adapter, "command_terminator", "\n") if adapter else "\n"
    login_terminator = getattr(adapter, "login_terminator", "\n") if adapter else "\n"

    if method in ("auto", "ssh"):
        t = SshTransport(
            host=olt.host, username=olt.ssh_username, password=ssh_pass, port=olt.ssh_port,
            command_terminator=terminator, login_terminator=login_terminator,
        )
        if t.connect():
            return t, "ssh"
        t.close()
        if method == "ssh":
            return None, "ssh"

    if method in ("auto", "telnet") and olt.telnet_username:
        t = TelnetTransport(
            host=olt.host, username=olt.telnet_username, password=telnet_pass, port=olt.telnet_port,
            command_terminator=terminator, login_terminator=login_terminator,
        )
        if t.connect():
            return t, "telnet"
        t.close()

    return None, "none"


def _upsert_profile(db: Session, profile: dict) -> OltSnmpProfile:
    existing = (
        db.query(OltSnmpProfile)
        .filter(
            OltSnmpProfile.vendor == profile.get("vendor"),
            OltSnmpProfile.model == profile.get("model"),
        )
        .first()
    )
    if existing:
        existing.oids = profile.get("oids") or {}
        existing.source = "auto"
        existing.updated_at = _now()
        db.commit()
        return existing

    row = OltSnmpProfile(
        vendor=profile.get("vendor") or "unknown",
        model=profile.get("model"),
        oids=profile.get("oids") or {},
        source="auto",
        status="unconfirmed",
    )
    db.add(row)
    db.commit()
    return row


def run_integration(
    db: Session,
    olt_id: int,
    run_id: int,
    provision_snmp: bool = False,
    community: str = DEFAULT_COMMUNITY,
) -> dict:
    """Ejecuta el pipeline completo de integración y loguea cada paso."""
    olt = db.get(Olt, olt_id)
    if not olt:
        raise ValueError("OLT no encontrada")

    run = db.get(OltIntegrationRun, run_id)
    rec = StepRecorder(db, run_id)
    transport: Optional[BaseTransport] = None
    adapter = get_adapter(olt.vendor)

    try:
        # 1. Conectar
        s1 = rec.start("Conectar a la OLT")
        transport, method = _connect_transport(olt, adapter)
        if transport is None:
            rec.finish(s1, "failed", "No se pudo conectar por SSH ni Telnet")
            raise RuntimeError("conexión fallida")
        olt.access_method = method
        rec.finish(s1, "ok", f"Conectado vía {method}")

        # 2. Detectar vendor/modelo
        s2 = rec.start("Detectar vendor/modelo/firmware")
        for enter_cmd in getattr(adapter, "version_enter_commands", []) or []:
            transport.send_command(enter_cmd)
        version_out = transport.send_command(adapter.version_command)
        info = adapter.parse_version(version_out)
        if info.get("vendor"):
            olt.vendor = info["vendor"]
        if info.get("model"):
            olt.model = info["model"]
        db.commit()
        adapter = get_adapter(olt.vendor)
        rec.finish(
            s2,
            "ok",
            f"{info.get('vendor')} / {info.get('model')} / fw {info.get('firmware')}\n{version_out}",
        )

        # deshabilitar paging por las dudas
        transport.send_command(adapter.no_paging_command)

        # 3. Provisionar SNMP (opt-in)
        s3 = rec.start("Provisionar SNMP")
        if not getattr(adapter, "snmp_supported", True):
            rec.finish(s3, "skipped", "Vendor sin SNMP estándar (TP-Link): acceso por CLI")
        elif provision_snmp:
            transport.settle()
            check = transport.send_command(adapter.snmp_community_check_command)
            if community in check:
                rec.finish(s3, "ok", f"Community '{community}' ya existe")
            else:
                out = ""
                created = False
                attempts = [adapter.snmp_provision_commands(community)]
                attempts += list(
                    getattr(adapter, "snmp_provision_fallback_commands", lambda _c: [])(community)
                )
                for cmds in attempts:
                    for cmd in cmds:
                        out += f"> {cmd}\n{transport.send_command(cmd)}\n"
                    # Verificación real vía SNMP (sysDescr): inmune al eco retardado
                    # del CLI y a diferencias de sintaxis de `display` por firmware.
                    sysdescr = oid_mapper.run_snmpget(
                        olt.host, community, "1.3.6.1.2.1.1.1.0",
                        version=olt.snmp_version, port=olt.snmp_port, timeout=20,
                    )
                    out += f"> snmpget sysDescr\n{sysdescr}\n"
                    if " = " in sysdescr and "Timeout" not in sysdescr and "No Such" not in sysdescr:
                        created = True
                        break
                if created:
                    rec.finish(s3, "ok", f"Community '{community}' creada (read-only)\n{out}")
                else:
                    rec.finish(s3, "failed", f"No se pudo crear la community '{community}'\n{out}")
                    raise RuntimeError("no se pudo crear la community SNMP")
        else:
            rec.finish(s3, "skipped", "Provision SNMP desactivado (se usa la community existente)")

        # 4. Discovery de OIDs (fraccionado, con salida en vivo al UI)
        s4 = rec.start("Discovery de ONUs")
        community_used = decrypt_secret(olt.snmp_community_enc) or community

        if not getattr(adapter, "snmp_supported", True):
            # TP-Link: discovery por CLI (running-config), sin SNMP.
            try:
                transport.send_command("enable")
                transport.send_command(adapter.no_paging_command)
                cfg = transport.send_command("show running-config")
                from src.olt.tplink_cli import _parse_running_config
                mapa = _parse_running_config(cfg)
                n = len(mapa)
                rec.finish(s4, "ok" if n else "failed", f"{n} ONUs detectadas vía CLI (running-config)")
            except Exception as exc:
                rec.finish(s4, "failed", f"Discovery CLI falló: {exc}")
        elif olt.vendor == "huawei":
            # Index Mapping: la columna de seriales (tabla de config, rápida) se
            # camina completa para el conteo y para obtener un índice de muestra.
            # Las columnas ópticas (.51) se leen en vivo por ONU (muy lento para
            # un walk completo), así que se validan con un snmpget puntual.
            log_lines = []
            ok = False
            sample_index = None

            serial_oid = f"{oid_mapper.HUAWEI_BASE}.43.1.3"
            serial_out = oid_mapper.run_snmpwalk(
                olt.host, community_used, serial_oid,
                version=olt.snmp_version, port=olt.snmp_port, timeout=60,
            )
            serial_lines = [ln for ln in serial_out.splitlines() if " = " in ln]
            n_serial = len(serial_lines)
            log_lines.append(f"onu_serial: {serial_oid} -> {n_serial} filas")
            ok = ok or n_serial > 0
            if serial_lines:
                # OID numérico con punto inicial (`.1.3.6...`): se normaliza antes
                # de recortar la columna, sino el índice queda corrido en 1.
                oid_part = serial_lines[0].split(" = ")[0].lstrip(".")
                sample_index = oid_part[len(serial_oid):].lstrip(".")
            s4.status = "running"
            s4.output = "\n".join(log_lines)
            s4.finished_at = _now()
            db.commit()

            for key, oid in [
                ("onu_status", f"{oid_mapper.HUAWEI_BASE}.46.1.15"),
                ("onu_rx_power_dbm", f"{oid_mapper.HUAWEI_BASE}.51.1.4"),
                ("onu_tx_power_dbm", f"{oid_mapper.HUAWEI_BASE}.51.1.5"),
            ]:
                target = f"{oid}.{sample_index}" if sample_index else oid
                get_out = oid_mapper.run_snmpget(
                    olt.host, community_used, target,
                    version=olt.snmp_version, port=olt.snmp_port, timeout=20,
                )
                present = (
                    " = " in get_out
                    and "No Such" not in get_out
                    and "Timeout" not in get_out
                    and "snmpget no disponible" not in get_out
                )
                log_lines.append(f"{key}: {oid} -> {'ok' if present else 'sin dato'}")
                ok = ok or present
                s4.status = "running"
                s4.output = "\n".join(log_lines)
                s4.finished_at = _now()
                db.commit()
            rec.finish(s4, "ok" if ok else "failed", "\n".join(log_lines))
        elif olt.vendor == "zte":
            # ZTE ZXROS V2: walk acotado SOLO de la columna de seriales (Index Mapping).
            out = oid_mapper.run_snmpwalk(
                olt.host, community_used, oid_mapper.ZTE_SERIAL_OID,
                version=olt.snmp_version, port=olt.snmp_port, timeout=60,
            )
            n = len([ln for ln in out.splitlines() if " = " in ln])
            rec.finish(s4, "ok" if n else "failed", f"{n} ONUs detectadas (columna serial ZTE)")
        else:
            walk = oid_mapper.run_snmpwalk(
                olt.host, community_used, adapter.snmp_enterprise_oid,
                version=olt.snmp_version, port=olt.snmp_port,
            )
            instances = [ln for ln in walk.splitlines() if " = " in ln]
            rec.finish(s4, "ok" if instances else "failed", f"{len(instances)} instancias relevadas")

        # 5. Mapear OIDs → perfil
        s5 = rec.start("Mapear OIDs → perfil")
        if not getattr(adapter, "snmp_supported", True):
            # TP-Link: sin perfil SNMP; el estado se lee por CLI en vivo.
            profile = {"vendor": olt.vendor, "model": olt.model, "oids": {}, "access": "cli"}
        elif olt.vendor == "huawei":
            profile = oid_mapper.build_huawei_profile(
                olt.host, community_used, olt.model, olt.snmp_version, olt.snmp_port
            )
        elif olt.vendor == "zte":
            profile = oid_mapper.build_zte_profile(olt.model)
        else:
            profile = oid_mapper.discover_profile(
                olt.host, community_used, olt.vendor, olt.model,
                adapter.snmp_enterprise_oid, olt.snmp_version, olt.snmp_port,
            )
        _upsert_profile(db, profile)
        rec.finish(s5, "ok", json.dumps(profile, indent=2, default=str))

        # 6. Persistir estado
        olt.last_integrated_at = _now()
        olt.integration_status = "ok"
        db.commit()

        if run is not None:
            run.status = "ok"
            run.finished_at = _now()
            db.commit()

        return {"status": "ok", "run_id": run_id}
    except Exception as exc:
        config.logger.exception("[OLT] integración falló olt=%s", olt_id)
        olt.integration_status = "failed"
        db.commit()
        if run is not None:
            run.status = "failed"
            run.error = str(exc)[:1000]
            run.finished_at = _now()
            db.commit()
        raise
    finally:
        if transport is not None:
            transport.close()
