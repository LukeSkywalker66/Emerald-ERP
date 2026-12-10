# Plan — Resolución canónica de conexiones (Fase 1)

## Objetivo

Que Emerald resuelva cualquier conexión (facturada o no) desde el **PPPoE vivo del
Mikrotik**, sin depender de ISPCube ni SmartOLT como base. ISPCube/SmartOLT pasan a
ser enriquecedores, y se deprecan de a poco.

Caso que hoy falla y debe quedar cubierto: cliente con PPPoE creado a mano en el
Mikrotik, logueado en una ONT, sin facturación en ISPCube. Hoy Emerald no lo ve.

## Principios (acordados)

1. **No tocar el `nightly_sync_task` actual** (es el eje actual). Lo nuevo corre en
   paralelo, en un job aparte, y se acopla gradualmente.
2. **Tablas nuevas en paralelo**: no alterar `connections`, `subscribers`,
   `ont_inventory`, `ppp_secrets` ni sus consumidores.
3. **ISPCube intocable**: `connections` sigue siendo la fuente de cliente/facturación.
4. **Identidad base = PPPoE** (`ppp_secrets.name` + `router_ip`). Es la llave
   independiente que une todo.
5. **Materializar de noche, resolver on-demand el delta**: las consultas del día leen
   la tabla canónica; solo lo que falta/quedó viejo se resuelve en vivo, y siempre hay
   un botón "Actualizar info".

## Tabla canónica nueva: `pppoe_resolutions`

Espeja la PK de `ppp_secrets` (pppoe + router_ip) y agrega la resolución de red.

| Columna | Tipo | Notas |
|---|---|---|
| id | int PK | |
| pppoe_username | str(100) | de `ppp_secrets.name` |
| router_ip | str(64) | de `ppp_secrets.router_ip` |
| router_node_id | int FK→router_nodes.id | nulo si no mapea |
| mac_address | str(17) | `ppp_secrets.last_caller_id` normalizada |
| olt_id | int FK→olts.id | nulo si no resuelve |
| vlan | int | VLAN de datos del cliente |
| serial_number | str(100) | resuelto de la OLT (Fase 1b) |
| ont_location | JSONB | {frame, slot, port, onu_id} (Fase 1b) |
| ont_model | str(100) | |
| connection_id | int FK→connections | enriquecedor ISPCube (no exclusivo) |
| in_ispcube | bool | conveniencia |
| tr069_enabled | bool | Fase 2 |
| resolution_source | str(30) | uplink_vlan / mac_fdb / smartolt / manual / unresolved |
| resolution_error | text | |
| resolved_at | tz datetime | |
| last_seen_at | tz datetime | |
| created_at / updated_at | tz datetime | |

- Unique: `(pppoe_username, router_ip)`.
- Índices: `router_node_id`, `olt_id`, `serial_number`, `resolved_at`.

## Resolución en vivo (módulo `src/services/connection_resolver.py`)

Pipeline por (pppoe, router_ip):

1. **Router**: `router_ip` → `router_nodes` (por `router_pub`/`management_ip`).
2. **MAC**: `ppp_secrets.last_caller_id`.
3. **OLT**:
   - Con mapa manual [`olt_uplinks`](backend/src/models/olt.py:85):
     - si el router tiene UNA OLT → directa (ya funciona hoy).
     - si tiene VARIAS → determinar VLAN del cliente.
   - VLAN por MAC→ARP (si el ARP está completo) o, como fallback robusto,
     **MAC→FDB dirigida** solo sobre las OLTs candidatas de ese router.
4. **Serial/ubicación** (Fase 1b): dado el OLT, buscar la MAC en su FDB y leer el
   serial/estado de esa ONT por CLI/SNMP.
5. **ISPCube** (enriquecedor): `connections.pppoe_username` → `connection_id`.
6. Persistir en `pppoe_resolutions`.

### MAC→FDB dirigida (nuevo `src/olt/mac_fdb.py`)

Solo consulta las OLTs candidatas (nunca todas):

- **Huawei**: `display mac-address | include <mac>` → `gpon <mac> ... <f/s/p>`; luego
  `display ont info by-port <f/s/p>` → serial.
- **ZTE**: `show mac | include <mac>` → `gpon_onu-<f/s/p>:<id>`; luego
  `show gpon onu detail-info ...` → serial.
- **TP-Link**: tabla MAC del running-config → ubicación; `show ont ...` → serial.

## Job nocturno `src/jobs/connection_resolution.py`

- Celery `resolve_connections_task`, schedule **3:45 AM** (posterior a sync 3:00,
  node-sync 3:15 y cpe-inventory 3:30). Corre en paralelo, no llama ni altera el sync.
- Itera `ppp_secrets`, resuelve cada fila (best-effort), upsert en `pppoe_resolutions`,
  registra en log de ejecuciones (mismo patrón que `cpe_inventory`).
- Recopila y loguea errores por fila sin frenar el resto.

## Consultas de día + botón "Actualizar info"

- `connection_panel_by_pppoe` / `connection_diagnosis_by_pppoe`: leen
  `pppoe_resolutions` primero. Si la fila es reciente (`resolved_at` < N horas), usan
  el caché; si falta o está vieja, resuelven on-demand y actualizan la tabla.
- Nuevo endpoint `POST /v2/connections/by-pppoe/{pppoe}/resolve` (forzado) → botón
  "Actualizar info" en el panel.

## Fases

- **Fase 1a**: migración de `pppoe_resolutions` + `connection_resolver` (router/OLT/VLAN
  con mapa manual + fallback MAC→FDB) + `mac_fdb` por vendor.
- **Fase 1b**: serial/ubicación desde la OLT + job nocturno + schedule + log de ejecución.
- **Fase 1c**: wire de consultas (lectura de caché + endpoint de resolución forzada +
  botón en el frontend).
- **Fase 2**: TR-069/GenieACS y serial desde OLT directo (deprecar SmartOLT para
  inventario).
- **Fase 3**: desacople de ISPCube (facturación aparte de resolución de red).

## Diagrama

```mermaid
flowchart TD
    A[ppp_secrets Mikrotik] --> B[router_ip -> router_nodes]
    A --> C[last_caller_id MAC]
    B --> D{olt_uplinks del router}
    D -->|una OLT| E[OLT directa]
    D -->|varias OLTs| F[VLAN por ARP o MAC->FDB dirigida]
    F --> E
    E --> G[serial/ubicacion por FDB CLI Fase 1b]
    A --> H[connections ISPCube enriquecedor]
    B --> I[pppoe_resolutions tabla canonica]
    C --> I
    E --> I
    G --> I
    H --> I
    I --> J[Panel conexion: cache de dia + boton actualizar]
```
