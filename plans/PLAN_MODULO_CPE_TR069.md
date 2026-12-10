# Plan — Módulo de Gestión de CPE por TR-069 (GenieACS)

## 1. Contexto y hallazgos

- El ACS TR-069 es **GenieACS**, ya configurado en [`backend/src/config.py`](backend/src/config.py:162) como `GENIEACS_URL` (REST NBI `/devices` y `/tasks`, con token).
- Hoy **no existe cliente GenieACS** en el backend. Sí existen:
  - [`backend/src/clients/smartolt.py`](backend/src/clients/smartolt.py:1) — lado OLT (estado/serial/vlans de ONU).
  - [`backend/src/services/diagnosis.py`](backend/src/services/diagnosis.py:1) — orquestación de diagnóstico (SmartOLT + ISPCube).
- **Mapeo ONT ↔ conexión** (dos fuentes, en este orden):
  1. [`Subscriber.sn`](backend/src/routers/tickets.py:135) — serial ONT sincronizado de SmartOLT (fuente primaria para TR-069).
  2. [`ConnectionAsset.serial_number`](backend/src/models/inventory.py:917) — equipo serializado instalado (historial de inventario).
- `Connection` ([`beholder.py`](backend/src/models/beholder.py:50)): `connection_id`, `pppoe_username`, `customer_id`.
- RBAC por capabilities (`role_capabilities`) y auditoría universal ([`audit.py`](backend/src/utils/audit.py:1)) ya disponibles.

## 2. Cómo lo hacen los carriers

- **ACS como backbone**: GenieACS es el motor; la app es una capa de producto encima.
- **Abstracción del data model TR-181**: cada vendor/modelo tiene rutas de parámetros propias. Se centraliza en un **mapa de perfiles por modelo** (datos, no código) para SSID/clave/puertos LAN/hosts.
- **Lectura ≠ escritura**: telemetría (hosts, RSSI) on-demand/cache; configuración vía **tareas asíncronas** con confirmación y auditoría.
- **RBAC + auditoría**: leer todos, escribir solo roles autorizados; claves WiFi enmascaradas y nunca logueadas en claro.
- **Mapeo CPE↔cliente**: sync que vincula serial del CPE con la conexión.

## 3. Arquitectura

```mermaid
flowchart TD
    A[Operador en UI] --> B[Panel CPE por conexion]
    B --> C[GET telemetria]
    C --> D[GenieACS NBI REST]
    D --> E[CPE via TR-069 CWMP]
    B --> F[Operacion de escritura]
    F --> G[POST tasks GenieACS]
    G --> H[Poll GET tasks status]
    H --> I[Aplicado o Error]
    F --> J[Auditoria enmascarada]
    E --> C
```

## 4. Componentes backend

| Archivo | Responsabilidad |
|---|---|
| `backend/src/clients/genieacs.py` | Cliente REST NBI: `get_devices`, `get_device`, `get_parameters`, `set_parameters` (crea task), `get_task` |
| `backend/src/services/cpe_service.py` | Resolución CPE por conexión, mapa de parámetros por vendor/modelo, orquestación de tareas, RBAC, auditoría |
| `backend/src/routers/cpe.py` | Endpoints HTTP del módulo |
| `backend/src/schemas/cpe.py` | Schemas Pydantic (respuestas y payloads) |
| `backend/src/models/cpe.py` | Modelos SQLAlchemy + migración Alembic |

Nueva config en `.env`: `GENIEACS_URL` (ya existe) + `GENIEACS_TOKEN`.

## 5. Modelo de datos (tablas nuevas)

**`cpe_devices`** — caché/índice de dispositivos TR-069:
- `serial_number` (unique), `device_id`, `oui`/vendor, `model_name`, `product_class`, `software_version`, `last_inform`, `online`, `connection_id` (nullable FK), `synced_at`.

**`cpe_parameter_profiles`** — mapa TR-181 por vendor/modelo:
- `vendor`, `model_pattern`, `params` (JSONB): `ssid_2g`, `ssid_5g`, `psk_2g`, `psk_5g`, `lan_ports` (lista de paths), `hosts_path`, `rssi_path`.

**`cpe_operations`** — auditoría de operaciones:
- `connection_id`, `serial_number`, `operation_type` (SET_SSID, SET_PSK, SET_LAN, REBOOT), `payload_before` (enmascarado), `payload_after` (enmascarado), `status` (PENDING/SUCCESS/FAILED), `genieacs_task_id`, `user_id`, `error`, timestamps.

## 6. Endpoints (`/v2/cpe`)

- `GET /v2/cpe/connections/{id}` → resumen del dispositivo (modelo, serial, online, firmware).
- `GET /v2/cpe/connections/{id}/wifi` → SSID/PSK (PSK enmascarado).
- `PATCH /v2/cpe/connections/{id}/wifi` → set SSID y/o PSK (tarea async).
- `GET /v2/cpe/connections/{id}/lan` → puertos y estado.
- `PATCH /v2/cpe/connections/{id}/lan` → habilitar/deshabilitar puertos.
- `GET /v2/cpe/connections/{id}/hosts` → dispositivos conectados + RSSI.
- `POST /v2/cpe/connections/{id}/reboot` → reinicio.
- `GET /v2/cpe/connections/{id}/operations` → historial.

## 7. Flujo asíncrono (GenieACS)

1. Resolver `serial_number` de la conexión (Subscriber.sn → ConnectionAsset).
2. `GET /devices?query={"serialNumber":"..."}` para ubicar el device.
3. Lectura: `GET /devices/{id}` + parámetros del perfil.
4. Escritura: `POST /devices/{id}/tasks?connection_request=true` con los parámetros a setear → `task_id`.
5. Poll `GET /tasks/{task_id}` hasta `done`/`error`; actualizar `cpe_operations` y auditoría.

## 8. RBAC y auditoría

- Capabilities nuevas: `cpe.read`, `cpe.write`, `cpe.credentials` (solo ver/editar PSK).
- La PSK nunca se persiste en claro: se guarda enmascarada (ej. `••••1234`) y el log de auditoría referencia la operación, no el valor.

## 9. Fases de implementación

1. **Fase 1 — Cliente y conectividad**: `genieacs.py` + config `GENIEACS_TOKEN` + prueba `GET /devices`.
2. **Fase 2 — Modelos**: `cpe_devices`, `cpe_parameter_profiles`, `cpe_operations` + migración.
3. **Fase 3 — Resolución y telemetría**: mapeo conexión→serial + endpoints read (device, wifi, hosts/RSSI).
4. **Fase 4 — Escritura**: tareas async para SSID/PSK/LAN + polling + auditoría.
5. **Fase 5 — Router/schemas/RBAC**: endpoints públicos, permisos y validaciones.
6. **Fase 6 — Frontend**: [`frontend/src/pages/cpe/CpeDevicePanel.jsx`](frontend/src/pages/cpe/CpeDevicePanel.jsx:1) con tabs WiFi/LAN/Dispositivos/Historial.
7. **Fase 7 — Tests y docs**: E2E + documentación del módulo.

## 10. Riesgos

- **Vendors/modelos**: rutas TR-181 varían → resolver con perfiles data-driven (empezar Huawei/ZTE/TP-Link).
- **Asincronía**: la UI debe mostrar "aplicando" y confirmar/errar; no asumir éxito inmediato.
- **Seguridad de PSK**: enmascarar y restringir por capability.
- **CPEs fuera de GenieACS**: responder "dispositivo no disponible" sin romper el flujo.
