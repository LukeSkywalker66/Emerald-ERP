# Plan — Plataforma Cliente → Conexión → Servicios (CPE/OLT/TV)

> Documento de proyecto completo y autosuficiente para desarrollo por fases.
> Fusiona: cuentas de TV, panel por conexión (absorbe Beholder), módulo CPE/TR-069, acceso directo a OLT, probe OMCI y jobs nocturnos.

## 1. Objetivo

Un solo paquete de features sobre la jerarquía **Cliente → Conexiones → Servicios**:

- Todo cambio sobre cliente/conexión queda **atravesado por un ticket** (bitácora).
- La **cuenta de TV** es un recurso administrativo reutilizable por conexión.
- El **panel por conexión** sirve para consulta/diagnóstico y edición; **absorbe y reemplaza Beholder sin perder funciones**.
- El módulo **CPE/TR-069** normaliza qué ONTs son administrables y recolecta datos.
- El acceso a **OLT** es directo (SNMP lectura, SSH/CLI OMCI), con deprecación gradual de SmartOLT.
- Los **jobs nocturnos** usan Celery + [`scheduled_tasks`](backend/src/models/scheduled_task.py:26), configurables y trazables en la UI.
- Un **probe OMCI** standalone para probar/depurar combinaciones OLT×ONT antes de pasarlas a producción.

## 2. Principios de diseño

1. **Ticket como unidad de trabajo y bitácora**: cambios sin campo = ticket administrativo sin OT; cada mutación queda en el timeline con `old → new`.
2. **Modularidad**: paquetes autocontenidos `backend/src/olt/` y `backend/src/cpe/`; routers dependen de servicios/interfaces, no de drivers.
3. **Data-driven**: perfiles OMCI por matriz OLT×ONT en tabla, con estados `draft | tested | deprecated`.
4. **Jobs integrados**: tareas Celery registradas en [`scheduled_tasks`](backend/src/models/scheduled_task.py:26), categoría `cpe`.
5. **Panel absorbe Beholder**: preserva y expande todas sus funciones.

## 3. Inventario Beholder y mapeo al panel (nada se pierde)

| Funcionalidad Beholder | Hoy | Destino en el panel |
|---|---|---|
| Búsqueda inteligente (nombre/DNI/PPPoE, min 3 chars) | [`search_clients`](backend/src/services/diagnosis.py:63) → `GET /search` | Buscador del panel (reutiliza endpoint) |
| Diagnóstico completo (cliente, nodo, plan, PPPoE, puerto) | [`consultar_diagnostico`](backend/src/services/diagnosis.py:6) → `GET /diagnosis/{pppoe}` | Bloque "Diagnóstico" |
| Estado ONU + señal óptica + VLAN | SmartOLT dentro de `consultar_diagnostico` | Bloque "ONT" (y luego directo a OLT) |
| Estado PPPoE en vivo | Mikrotik dentro de `consultar_diagnostico` | Bloque "Diagnóstico" |
| Tráfico en vivo | `get_live_traffic` → `GET /live/{pppoe}` | Bloque "Tráfico" |
| Sesiones + tráfico histórico PPPoE | Oráculo `GET /api/v1/oraculo/trafico-pppoe/{u}` y `/sesiones/{u}` | Tab "Sesiones/Tráfico" |
| Historial de búsquedas | [`BeholderHistory.tsx`](beholder_frontend/src/components/BeholderHistory.tsx:1) | Historial del panel |
| — (expansión) tickets abiertos del cliente | no existe | Bloque "Tickets abiertos" |
| — (expansión) historial de tickets | `getConnectionHistory` ya existe en tickets | Bloque "Historial de tickets" |
| — (expansión) lista de conexiones del cliente + ONT + TV | no existe | Bloque "Conexiones del cliente" |

## 4. Jerarquía de datos

```mermaid
flowchart LR
  CL[Cliente] --> C1[Conexion A]
  CL --> C2[Conexion B]
  C1 --> ONT1[ONT SN y modelo]
  C1 --> TV1[Servicio de TV]
  C2 --> ONT2[ONT SN y modelo]
  C2 --> TV2[Sin servicio de TV]
```

Fuentes existentes: [`Cliente`](backend/src/models/beholder.py:83), [`Connection`](backend/src/models/beholder.py:50), [`Subscriber`](backend/src/models/beholder.py:12), [`ConnectionAsset`](backend/src/models/inventory.py:886), [`TvAccount`](backend/src/models/installation.py:28).

## 5. Componentes

### 5.1 Paquetes backend

```
backend/src/olt/
  base.py              # OltDriver (interfaz)
  smartolt_driver.py   # driver actual (fallback)
  huawei_ssh_driver.py # CLI OMCI
  zte_ssh_driver.py    # CLI OMCI
  snmp_driver.py       # monitoreo/lectura
  profiles.py          # lookup perfiles OLT x ONT
  probe.py             # CLI discovery (standalone, no runtime)

backend/src/cpe/
  genieacs.py          # cliente REST NBI GenieACS
  service.py           # resolución, orquestación, RBAC, auditoría
  schemas.py / models.py / router.py

backend/src/jobs/
  cpe_inventory.py     # inventario + normalización (lectura)
  cpe_collection.py    # recolección de datos
```

### 5.2 Tablas (detalle)

**`tickets.tv_account_id`** — columna FK nullable a `tv_accounts.id` (`ondelete=SET NULL`): registra la cuenta asignada por el ticket de instalación TV.

**`olt_provisioning_profiles`**:
`id`, `olt_vendor`, `olt_model` (nullable = wildcard), `ont_vendor`, `ont_model` (nullable = wildcard), `omci_template` (JSONB: comandos con placeholders `acs_url/user/pass`), `tr069_supported` (bool), `status` (`draft|tested|deprecated`), `version`, `tested_at`, `tested_by`, `evidence`.

**`ont_inventory`**:
`id`, `connection_id`, `serial_number`, `olt_vendor`, `olt_model`, `ont_vendor`, `ont_model`, `tr069_manageable` (bool), `tr069_enabled` (bool), `normalization_status` (`pending|profile_missing|enabled|unsupported|failed`), `last_check_at`, `last_check_ok`, `last_error`.

**`cpe_devices`**: `serial_number` (unique), `device_id`, `oui/vendor`, `model_name`, `product_class`, `software_version`, `last_inform`, `online`, `connection_id` (FK), `synced_at`.

**`cpe_hosts`**: `id`, `device_id/connection_id`, `mac`, `ip`, `kind` (`lan|wifi`), `band`, `rssi`, `lease_time`, `rx_bytes`, `tx_bytes`, `last_seen`, `synced_at`.

**`cpe_wifi_status`**: `connection_id`, `ssid_2g`, `ssid_5g`, `channel_2g`, `channel_5g`, `enabled_2g`, `enabled_5g`, `psk_masked`, `synced_at`.

**`cpe_lan_ports`**: `connection_id`, `port_index`, `admin_status`, `link_status`, `speed`, `duplex`, `synced_at`.

**`cpe_operations`**: `id`, `connection_id`, `serial_number`, `operation_type` (`SET_SSID|SET_PSK|REBOOT|ASSIGN_TV|RELEASE_TV`), `payload_before` (enmascarado), `payload_after` (enmascarado), `status` (`PENDING|SUCCESS|FAILED`), `genieacs_task_id`, `ticket_id`, `user_id`, `error`, timestamps.

### 5.3 Jobs (registrados en `scheduled_tasks`)

| Task | Ruta Celery | Categoría | Función |
|---|---|---|---|
| `cpe.inventory` | `src.jobs.cpe_inventory.inventory_task` | `cpe` | mapea conexión→ONT, clasifica administrabilidad |
| `cpe.normalize` | `src.jobs.cpe_inventory.normalize_task` | `cpe` | aplica perfiles `tested` para habilitar TR-069 |
| `cpe.collect` | `src.jobs.cpe_collection.collect_task` | `cpe` | recolecta hosts/WiFi/LAN/device con throttling |

## 6. El probe OMCI (entregable standalone)

**Propósito**: probar y depurar comandos OMCI para todas las combinaciones OLT×ONT **sin recrear el entorno completo**, antes de pasarlos a perfiles `tested`.

**Ubicación**: `backend/src/olt/probe.py`, ejecutable `python -m src.olt.probe`.

**Parámetros mínimos**: `--olt-vendor`, `--olt-model`, `--ont-vendor`, `--ont-model`, `--host`, `--port`, `--command` (o `--profile-id` para leer una fila `draft`), `--dry-run`, `--out` (guardar salida/evidencia).

**Comportamiento**:
1. Abre SSH a la OLT (reusa el driver del vendor).
2. Ejecuta los comandos OMCI del perfil candidato.
3. Captura salida cruda y la normaliza.
4. Valida (opcional) que la ONT aparece en GenieACS.
5. Guarda evidencia en `reference/olt-omci/` o actualiza el perfil a `tested`.

**Regla**: el probe **no corre en runtime** de la app; es una herramienta de operación/discovery.

## 7. Fases detalladas

### Fase 1 — Cuentas de TV administrativas

**Objetivo**: cerrar el gap actual de reutilización y trazabilidad.

Backend:
- Migración: `tickets.tv_account_id` (FK nullable `tv_accounts.id`).
- Modelo [`Ticket`](backend/src/models/tickets.py:193): agregar columna y relación.
- Schema [`TicketCreate`](backend/src/schemas/tickets.py): aceptar `tv_account_id` opcional.
- [`tv_accounts.py`](backend/src/routers/tv_accounts.py:31): `list_tv_accounts` con join a `connections`+`clientes` (client_name, pppoe_username, address).
- [`tickets.py`](backend/src/routers/tickets.py:800) (creación): si `ticket_type=TV` y `tv_account_id`, validar cuenta `available` y `connection_id` coincidente, y asignarla **en la misma transacción**.
- [`tv_accounts.py`](backend/src/routers/tv_accounts.py:57) `assign`: validar conexión existente, cuenta libre y conexión sin otra cuenta activa; registrar `cpe_operations`/auditoría.
- `release` con `ticket_id` obligatorio: desvincula cuenta, escribe evento de timeline en el ticket y auditoría.

Frontend:
- [`TvWizard.jsx`](frontend/src/components/tickets/wizards/TvWizard.jsx:77): pasar `tv_account_id` en el payload de creación (un solo request atómico); eliminar la segunda llamada.
- [`TicketDetailPage.jsx`](frontend/src/pages/TicketDetailPage.jsx:1530) y [`WorkOrderExecutionPage.jsx`](frontend/src/pages/WorkOrderExecutionPage.jsx:727): mostrar cuenta TV asignada.

Criterios de aceptación: crear ticket TV asigna cuenta atómicamente; liberar bajo ticket desasigna y deja timeline; el listado muestra a quién está asignada.

### Fase 2 — Panel por conexión (absorbe Beholder)

**Objetivo**: una sola vista por conexión con consulta/diagnóstico y base para editar.

Backend:
- Nuevo endpoint `GET /v2/connections/{id}/panel`: cliente, conexión, `onu_sn`/`onu_model` (Subscriber + ConnectionAsset), `tv_account`, diagnóstico (reusa `consultar_diagnostico`), `tickets_abiertos`, `tickets_historial`.
- Reusar `GET /search`, `GET /live`, Oráculo para sesiones/tráfico.

Frontend:
- Nuevo `ConnectionPanelPage` / `ConnectionServicesPanel` con: buscador, bloques Cliente/Conexiones/ONT/Diagnóstico/Tráfico, tabs Sesiones/Tickets/Historial.
- Dos vías de apertura: botón "Abrir panel de conexión" desde ticket, y acceso desde el módulo de clientes. Lectura sin ticket; **mutación exige ticket**.
- Enriquecer detalle de ticket y OT con bloque "Conexiones del cliente" (ONT + TV).

Criterios: ninguna función Beholder se pierde; el panel muestra tickets abiertos e historial.

### Fase 3 — CPE/TR-069: inventario y normalización (lectura)

Backend:
- [`genieacs.py`](backend/src/clients/genieacs.py:1): `get_devices`, `get_device`, `get_parameters`.
- Config `GENIEACS_TOKEN`; tablas `cpe_devices`, `ont_inventory`, `olt_provisioning_profiles`; migración.
- `OltDriver` + `SmartOltDriver`; job `cpe.inventory` (Celery + `scheduled_tasks`).
- Job: lista ONUs → upsert `ont_inventory` → resolver perfil → clasificar.

Frontend:
- Bloque ONT con badge `remoto ✓ / visita ✗ / pendiente discovery` + last check.

Criterios: el inventario nocturno clasifica todas las ONTs sin tocar nada.

### Fase 4 — Recolección de datos CPE + reconsulta online

Backend:
- Job `cpe.collect`: solo ONTs `enabled`; lee TR-181 básico vía GenieACS; upsert `cpe_hosts`, `cpe_wifi_status`, `cpe_lan_ports`, `cpe_devices`; throttling.
- Endpoint `POST /v2/cpe/connections/{id}/refresh` para reconsulta on-demand.

Frontend:
- Tabs WiFi / LAN / Dispositivos / Historial en el panel.

Criterios: datos visibles con `synced_at`; reconsulta manual disponible.

### Fase 5 — OMCI provisioning (normalización de escritura)

Backend:
- Drivers SSH/CLI (`huawei_ssh_driver`, `zte_ssh_driver`); `profiles.py` con resolución wildcard.
- `probe.py` standalone.
- Job `cpe.normalize`: aplica solo perfiles `tested` → habilita TR-069 → verifica en GenieACS → `enabled`.

Frontend:
- Sin cambios mayores; se refleja en badge y estado `ont_inventory`.

Criterios: las combinaciones probadas quedan `tested` con evidencia; el job solo aplica `tested`.

### Fase 6 — Escritura remota y decisión remoto/visita

Backend:
- `cpe_operations` + `PATCH /v2/cpe/connections/{id}/wifi` (tarea async GenieACS + polling).
- Endpoint `GET /v2/cpe/connections/{id}/reachability` (check de llegada pre-ticket).
- Regla remoto/visita según `ont_inventory.tr069_manageable` + reachability.

Frontend:
- Wizard de cambio de clave resuelve remoto vs visita; el ticket administrativo registra el cambio en su bitácora.

Criterios: cambio de clave remoto solo si `manageable` y reachability OK; sino deriva a visita.

### Fase 7 — RBAC, auditoría final y deprecación gradual de SmartOLT

- Capacities: `cpe.read`, `cpe.write`, `cpe.credentials`, `tv_accounts.manage`.
- Auditoría universal para todas las mutaciones (asignar/liberar TV, escrituras CPE).
- Flipear OLTs a drivers directos; desactivar SmartOLT por OLT/vendor.
- Documentación final + ADRs.

## 8. Decisiones tomadas

1. Baja de TV = ticket administrativo sin OT; desasignación manual en el panel, registrada en timeline.
2. Contexto de ticket: **ambas vías**; mutación exige ticket; lectura/diagnóstico no.
3. Jobs: Celery + `scheduled_tasks`, categoría `cpe`.
4. OLT directo: SNMP lectura, SSH/CLI OMCI, driver pattern, SmartOLT fallback y deprecación gradual.
5. Matriz OLT×ONT data-driven + probe + fuentes de referencia.
6. Panel absorbe y expande Beholder.

## 9. Referencias

- Diagnóstico y diseño: [`docs/ANALISIS_CUENTAS_TV.md`](docs/ANALISIS_CUENTAS_TV.md:1).
- Plan CPE original: [`plans/PLAN_MODULO_CPE_TR069.md`](plans/PLAN_MODULO_CPE_TR069.md:1).
- Fuentes OMCI: [`reference/olt-omci/README.md`](reference/olt-omci/README.md:1).
- Jobs: [`backend/src/jobs/`](backend/src/jobs/) y [`scheduled_task.py`](backend/src/models/scheduled_task.py:26).
- Beholder: [`diagnosis.py`](backend/src/services/diagnosis.py:1) y [`beholder_frontend/`](beholder_frontend/).
