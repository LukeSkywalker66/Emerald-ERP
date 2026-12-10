# Guía de testeo — Módulo CPE/OLT/TV

> Estado al 2026-10-29: migraciones aplicadas (head `2026_10_28_003`), backend y
> worker reiniciados, rutas registradas (196 paths). Esta guía cubre el probe
> OMCI, cuentas TV, panel por conexión y jobs nocturnos.

## 1. Prerrequisitos (`.env`)

Completar en el `.env` del entorno:

```bash
# GenieACS
GENIEACS_URL=http://138.59.172.24:7547
GENIEACS_TOKEN=<token del ACS>
GENIEACS_ACS_USER=<usuario ACS real>
GENIEACS_ACS_PASSWORD=<password ACS real>

# Acceso directo a OLT (SSH CLI). SmartOLT queda como fallback.
OLT_SSH_HOST=
OLT_SSH_USERNAME=
OLT_SSH_PORT=22
OLT_OMCI_MODE=multivendor   # vendor | multivendor
```

Aplicar con `docker compose restart backend celery_worker` si se cambian.

## 2. El probe OMCI ([`probe.py`](backend/src/olt/probe.py:1))

El probe se ejecuta **dentro del contenedor backend** (donde está montado el código):

```bash
docker compose exec backend python -m src.olt.probe --help
```

### 2.1 Sondeo (discovery) — SIEMPRE primero

Antes de tocar nada, sondear la estructura real de la OLT:

```bash
# Huawei
docker compose exec backend python -m src.olt.probe \
  --olt-vendor huawei --host 10.11.104.5 --username smartoltusr \
  --omci-mode multivendor --discover --out /tmp/discover_huawei.json

# ZTE
docker compose exec backend python -m src.olt.probe \
  --olt-vendor zte --host <ip_zte> --username <user> \
  --omci-mode multivendor --discover --out /tmp/discover_zte.json
```

Esto ejecuta `display version`, `display gpon onu-lineprofile all`,
`display gpon onu-srvprofile all`, `display ont tr069-server-profile all`,
`display traffic table ip`, `display vlan`, `display service-port all`
(Huawei) o `show version` / `show gpon profile tcont` / `show gpon onu profile`
/ `show running-config` (ZTE).

**Criterio:** con esa salida se resuelven los `line_profile_id`/`srv_profile_id`,
`tr069_profile_id`, VLANs y traffic-tables reales antes de armar comandos.

### 2.2 Dry-run de una provisión

```bash
docker compose exec backend python -m src.olt.probe \
  --olt-vendor huawei --host 10.11.104.5 --username smartoltusr \
  --omci-mode multivendor --dry-run \
  --command "interface gpon 0/0" \
  --command "ont add 5 26 sn-auth 48575443AC7C0EB6 omci ont-lineprofile-id 7 ont-srvprofile-id 25 desc test"
```

Solo muestra los comandos, **no ejecuta nada**.

### 2.3 Ejecución real (ONT de laboratorio)

```bash
docker compose exec backend python -m src.olt.probe \
  --olt-vendor huawei --host 10.11.104.5 --username smartoltusr \
  --omci-mode multivendor \
  --command "interface gpon 0/0" \
  --command "ont add 5 26 sn-auth 48575443AC7C0EB6 omci ont-lineprofile-id 7 ont-srvprofile-id 25 desc test"
```

Devuelve JSON con `status`, `stdout` y `stderr`.

### 2.4 Usando un perfil de la base

```bash
docker compose exec backend python -m src.olt.probe \
  --olt-vendor huawei --host 10.11.104.5 --username smartoltusr \
  --profile-id 1 --dry-run
```

## 3. Workflow de pruebas recomendado

1. **Sondeo** de cada OLT (§2.1) y guardar la salida.
2. **Poblar** [`olt_provisioning_profiles`](reference/olt-omci/EXTRACCION_PERFILES_OMCI.md:1) con las combinaciones probadas (`tested`) y las dudosas (`draft`). Las recetas canónicas están en [`EXTRACCION_PERFILES_OMCI.md`](reference/olt-omci/EXTRACCION_PERFILES_OMCI.md:1).
3. **Dry-run** del comando (§2.2).
4. **Ejecución real** contra una ONT de laboratorio (§2.3).
5. **Verificar** que la ONT aparece en GenieACS (`GET /devices` con serial).

## 4. Cuentas de TV (Fase 1)

Endpoints bajo `/api/v2/tv-accounts` (requieren JWT):

```bash
TOKEN=<jwt>
# Listar disponibles
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8502/api/v2/tv-accounts?status=available"

# Próxima disponible
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8502/api/v2/tv-accounts/next-available"

# Asignar
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"connection_id": 123}' \
  "http://127.0.0.1:8502/api/v2/tv-accounts/1/assign"

# Liberar bajo un ticket
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"ticket_id": 456}' \
  "http://127.0.0.1:8502/api/v2/tv-accounts/1/release"
```

**Verificaciones:**
- Crear un ticket `tv` con `tv_account_id` asigna la cuenta **atómica** y deja evento en timeline.
- `release` con `ticket_id` desasigna y escribe la bitácora.
- `GET /tv-accounts` muestra `client_name`, `pppoe_username`, `address` de las asignadas.

## 5. Panel por conexión (Fase 2)

```bash
curl -s "http://127.0.0.1:8502/api/v2/connections/{connection_id}/panel"
```

Devuelve `connection`, `client`, `node`, `plan`, `ont`, `tv_account`, `open_tickets`.

## 6. Jobs nocturnos (Fases 3-5)

Registrados en `scheduled_tasks` (Settings → Tareas programadas):
- `cpe.inventory` (3:30) — clasifica ONTs.
- `cpe.normalize` (3:45) — aplica perfiles `tested`.
- `cpe.collect` (4:00) — recolecta datos CPE.

Ejecución manual para pruebas:

```bash
docker compose exec celery_worker celery -A src.celery_app call src.jobs.cpe_inventory.inventory_task
docker compose exec celery_worker celery -A src.celery_app call src.jobs.cpe_inventory.normalize_task
docker compose exec celery_worker celery -A src.celery_app call src.jobs.cpe_collection.collect_task
```

Verificar estado en `GET /api/v2/cpe/inventory` (requiere JWT según corresponda).

## 7. Checklist final de testeo

- [ ] Sondeo Huawei y ZTE sin errores.
- [ ] Perfiles de la matriz cargados como `tested`/`draft`.
- [ ] Probe dry-run muestra comandos correctos.
- [ ] Probe real contra ONT de laboratorio → `status: true`.
- [ ] ONT provisionada aparece en GenieACS.
- [ ] Cuenta TV se asigna/libera con bitácora y auditoría.
- [ ] Panel por conexión devuelve ONT + TV + tickets abiertos.
- [ ] Jobs `cpe.inventory` / `cpe.normalize` / `cpe.collect` ejecutan y registran en `scheduled_tasks`.
