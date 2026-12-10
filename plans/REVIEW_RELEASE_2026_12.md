# Revisión profunda — Release Resolución Autónoma de Conexiones (dic-2026)

Revisión de punta a punta de lo construido, con pendientes, dudas de lógica y
material en desuso. Objetivo: detectar lo incompleto/sin testear/roto antes del
pase a producción.

---

## 1. Fases del release y qué se construyó

### Fase A — Uplinks manuales de OLT (mapa `router + vlan → OLT`)

Estrategia cambiada durante el desarrollo: **se descartó la deducción automática**
de uplinks (era ruidosa y confundía management con tráfico) y se pasó a **captura
manual** al alta/edición de cada OLT.

| Archivo | Cambio | Estado |
|---|---|---|
| [`models/olt.py`](backend/src/models/olt.py:85) | `OltUplink` con `node_id` → `router_nodes.id` (canonicalizado) | ✅ |
| [`2026_11_30_002`](backend/alembic/versions/2026_11_30_002_canonicalize_olt_uplinks_node.py:1) | migración FK legacy→canónica | ✅ aplicada |
| [`routers/olts.py`](backend/src/routers/olts.py:32) | `UplinkInput/Response`, `_sync_uplinks`, validación de nodos | ✅ |
| [`pages/OltPage.jsx`](frontend/src/pages/OltPage.jsx:525) | sección "Routers de uplink" | ✅ |
| [`jobs/olt_topology.py`](backend/src/jobs/olt_topology.py:28) | **neutralizado** (solo purga filas `auto`) | ✅ |
| [`celery_app.py`](backend/src/celery_app.py:14) | quitado `olt_topology` del include + beat | ✅ |
| [`jobs/olt_integration.py`](backend/src/jobs/olt_integration.py:8) | quitado hook de topología tras integrar | ✅ |

### Fase B — Join `PPPoE → router → VLAN → OLT`

| Archivo | Cambio | Estado |
|---|---|---|
| [`routers/connections.py`](backend/src/routers/connections.py:276) | `_resolve_olt_for_pppoe` **cache-aware** (lee `pppoe_resolutions`, si no resuelve en vivo y persiste) | ✅ |
| [`routers/connections.py`](backend/src/routers/connections.py:800) | endpoint `POST /by-pppoe/{pppoe}/resolve` (forzar) | ✅ |
| [`routers/connections.py`](backend/src/routers/connections.py:532) | panel acepta `router_ip` (desambiguación) | ✅ |
| [`services/connection_resolver.py`](backend/src/services/connection_resolver.py:126) | `resolve_connection` + `upsert_resolution` | ✅ |
| [`models/connection_resolution.py`](backend/src/models/connection_resolution.py:24) | tabla `pppoe_resolutions` (paralela) | ✅ |
| [`2026_12_01_001`](backend/alembic/versions/2026_12_01_001_create_pppoe_resolutions.py:1) | migración tabla | ✅ aplicada |
| [`olt/mac_fdb.py`](backend/src/olt/mac_fdb.py:110) | `find_mac_in_fdb` + `load_fdb_map` + `read_ont_by_location` | ✅ |
| [`jobs/connection_resolution.py`](backend/src/jobs/connection_resolution.py:216) | `resolve_connections_task` (batch, FDB por router, TR-069 bulk) | ✅ |
| [`pages/ConnectionPanelPage.jsx`](frontend/src/pages/ConnectionPanelPage.jsx:377) | bloque "Join router→VLAN→OLT" + botón "Actualizar info" | ✅ |
| [`services/connections.service.js`](frontend/src/services/connections.service.js:58) | `resolvePppoe` + panel con `routerIp` | ✅ |

### Fase C — Serial directo OLT + TR-069 + registro UI

| Archivo | Cambio | Estado |
|---|---|---|
| [`olt/mac_fdb.py`](backend/src/olt/mac_fdb.py:190) | ZTE `show gpon onu detail-info` → serial/modelo | ✅ verificado |
| [`olt/mac_fdb.py`](backend/src/olt/mac_fdb.py:209) | Huawei `display ont info <f> <s> <p> <ont-id>` vía VPI=ONT-ID | ✅ verificado |
| [`olt/vendors.py`](backend/src/olt/vendors.py:100) | ZTE `version_command=show software` + parse `C620`/`V2.0.0` | ✅ |
| [`services/connection_resolver.py`](backend/src/services/connection_resolver.py:168) | TR-069 on-demand por serial (GenieACS) | ✅ |
| [`jobs/connection_resolution.py`](backend/src/jobs/connection_resolution.py:229) | TR-069 bulk (1 request GenieACS) | ✅ |
| [`2026_12_02_001`](backend/alembic/versions/2026_12_02_001_seed_connection_resolution_task.py:1) | registra el job en `scheduled_tasks` (UI) | ✅ aplicada |

---

## 2. Código muerto / material en desuso (limpiar antes de confundir)

1. **`routers/connections.py`** — helpers del viejo `_resolve_olt_for_pppoe` (ARP + fallback único), ahora **sin uso**:
   - [`_normalize_mac`](backend/src/routers/connections.py:153)
   - [`_vlan_for_interface`](backend/src/routers/connections.py:159)
   - [`_vlan_for_mac`](backend/src/routers/connections.py:176)
   - [`_resolve_olt_by_uplink`](backend/src/routers/connections.py:216)
   - Al borrarlos, quitar también el import `OltUplink` de [`connections.py:31`](backend/src/routers/connections.py:31) (solo lo usaba `_resolve_olt_by_uplink`).

2. **`jobs/olt_topology.py`** — retenido como cleanup-only (63 líneas). `discover_olt_topology_task` **ya no se registra** (fuera del include). Es correcto, pero conviene decidir: mantenerlo documentado o eliminarlo. Si se elimina, borrar también su referencia en el docstring de [`2026_11_30_002`](backend/alembic/versions/2026_11_30_002_canonicalize_olt_uplinks_node.py:11) (menciona "el job `discover_olt_topology` las regenera").

3. **`olt/mac_lookup.py`** — NO está muerto: `lookup_ont_mac` se usa en [`connections.py:927`](backend/src/routers/connections.py:927) (MAC por serial para la lectura óptica en vivo). Mantener.

4. **`backend/tmp_olt_discover.py` / `backend/tmp_mac_verify.py`** — scripts temporales de prueba. Evaluar mover a `scripts/` o borrar.

5. **Duplicación de `normalize_mac`** — hay 3 implementaciones: [`mac_fdb.normalize_mac`](backend/src/olt/mac_fdb.py:40), [`mac_lookup._normalize_mac`](backend/src/olt/mac_lookup.py:30), [`connections._normalize_mac`](backend/src/routers/connections.py:153) (muerta). Unificar en una sola utilidad.

---

## 3. Dudas / riesgos de lógica (revisar)

1. **PPPoE en múltiples routers + caché**: [`_cached_resolution`](backend/src/routers/connections.py:265) sin `router_ip` devuelve la fila más reciente. Si un PPPoE existe en 2 routers (ej. `agroindustrial1` en 172.169 y 175.19), puede devolver el OLT del router equivocado cuando el operador no pasó `router_ip`. El panel ya acepta `router_ip`, pero el fallback es frágil.

2. **`_resolve_pppoe_router` (diagnosis) usa `.first()`**: [`connections.py:189`](backend/src/routers/connections.py:189) devuelve una fila arbitraria de `ppp_secrets` cuando hay varias. El diagnóstico sí recibe `router_ip` por query param, así que es mitigable, pero sin él es ambiguo.

3. **El batch no resuelve serial desde OLT directo**: en `resolve_all`, el serial solo sale de SmartOLT (207 filas). El serial directo (`read_ont_by_location`) es solo on-demand. Consecuencia: `pppoe_resolutions.serial_number` y `tr069_enabled` quedan **esparsos** (8135 NULL). Es coherente con el diseño (no abrir SSH por ONT en batch), pero limita el parque completo en `ont_inventory`.

4. **`PppoeResolution.ont_model` nunca se setea**: [`connection_resolution.py:45`](backend/src/models/connection_resolution.py:45) tiene la columna, pero `resolve_connection` no la rellena (solo lee `serial_number` de `read_ont_by_location`). Queda siempre NULL.

5. **Doble fuente de ONT en el panel**: [`connection_panel_by_pppoe`](backend/src/routers/connections.py:585) arma `ont` desde `_ont_panel_for_sub` (subscribers) y `topology` desde el resolver. Pueden discrepar (serial de SmartOLT vs serial de la OLT). Conviene decidir cuál manda en la UI.

6. **Doble camino en lectura viva**: [`_read_ont_live_by_pppoe`](backend/src/routers/connections.py:1039) usa primero `_resolve_ont_olt_by_pppoe` (subscribers) y luego `_resolve_olt_for_pppoe` (caché/resolver). Redundante pero funcional.

7. **Huawei FDB requiere vlan**: [`_huawei_fdb`](backend/src/olt/mac_fdb.py:61) necesita `vlan` para `display mac-address vlan <vlan>`. Si un uplink se cargó sin vlan, la búsqueda Huawei falla. La captura manual permite `vlan` opcional; conviene exigirla para Huawei o manejar el caso.

8. **Filas `unresolved` se re-resuelven en cada consulta**: el caché solo sirve cuando `olt_id` no es nulo. Un PPPoE no resuelto (offline) se re-intenta en vivo en cada panel/diagnóstico (con su costo de FDB/GenieACS). Podría guardarse un `resolved_at` y respetar un TTL incluso para `unresolved`.

9. **`send_char_delay`**: se agregó y se revirtió en la misma sesión (diagnóstico equivocado). Neto: sin cambio. Confirmado que el transporte quedó como antes.

---

## 4. Pendientes

- **Datos**: registrar la OLT de R019 (TP-Link San Vicente) + su uplink → cierra 244 de los 784 no resueltos. El nodo `138.59.175.13` es inalámbrico (sin OLT, correcto).
- **Fase 3 (post-release)**:
  - FDB TP-Link (cuando TP-Link comparta router con otra OLT).
  - Job de **cosecha de serial masiva** (FDB full + `display ont info`/`show gpon onu detail-info`) para poblar serial de toda la flota sin SmartOLT.
  - Sincronizar `pppoe_resolutions` → `ont_inventory` (acople gradual).
  - Provisionamiento OMCI individual + masivo multi-vendor (pruebas individuales primero).

---

## 5. Propuestas de mejora (priorizadas)

1. **Limpieza de código muerto** (§2): borrar los 4 helpers de `connections.py` + import `OltUplink`; unificar `normalize_mac`.
2. **Resolver la doble fuente de ONT** (§3.5): que el panel priorice `topology` (resolver) sobre `subscribers` cuando ambos existen, o muestre explícitamente la procedencia.
3. **Poblar serial en batch de forma eficiente** (§3.3): en lugar de SSH por ONT, volcar una sola vez por OLT la FDB + la tabla de ONTs (serial/locación) y matchear todo en memoria (mismo patrón que `load_fdb_map`).
4. **TTL para `unresolved`** (§3.8): evitar re-resolver offline en cada consulta.
5. **Exigir vlan en uplinks Huawei** (§3.7) o advertir en el form.

---

## 6. Qué quedó testeado / verificado en vivo

- MAC→FDB: ZTE (`show mac`, 626 entradas) y Huawei (`display mac-address vlan`, 520 entradas).
- Serial directo: ZTE `HWTCDCA898B1/EG8021V5`; Huawei `HWTCAF7637B1`/`HWTCAF7462B1` (VPI=ONT-ID).
- `show software` ZTE → `C620 / V2.0.0`.
- Run completo: 8339 secretos en 82 s → `uplink_vlan 5822 / mac_fdb 1526 / smartolt 207 / unresolved 784` (88% autónomo).
- TR-069: GenieACS 3069 dispositivos; en `pppoe_resolutions` → 68 `true`, 140 `false`.
- Flujo cache-aware: 1ª llamada resuelve+persiste, 2ª lee caché.
- Caso `agroindustrial1` (PPPoE manual no facturado) resuelve a TP-Link Cerrillos.
- Job registrado en `scheduled_tasks` (UI) con cron `45 3 * * *`.

---

## 7. Resoluciones aplicadas (2026-12-02)

Desarrollo de los puntos §3 y §5, punto por punto:

- **3.1 — caché multi-router**: política única [`select_ppp_secret`](backend/src/services/connection_resolver.py:36)
  (MAC + sesión activa), router canónico derivado antes de mirar la caché, y
  [`_cached_resolution`](backend/src/routers/connections.py:281) determinista (solo usa caché si
  hay un único OLT coincidente). Sin adivinar el router.
- **3.2 — `.first()` en diagnóstico**: [`_resolve_pppoe_router`](backend/src/routers/connections.py:189)
  ahora usa `select_ppp_secret` (misma política).
- **3.3 — serial esparso en batch**: [`read_onts_by_location_batch`](backend/src/olt/mac_fdb.py:279)
  cosecha serial/modelo con UNA sesión SSH por OLT (no por cliente); el job la usa en la rama
  `mac_fdb` con matcheo en memoria.
- **3.4 — `ont_model` nunca seteado**: se propaga por `resolve_connection`, `upsert_resolution`,
  `_row` y `topology` (ZTE ya lo llena; Huawei sigue `None` por formato CLI).
- **3.5 — doble fuente de ONT en panel**: el panel prioriza `topology` (resolver) sobre
  `subscribers` y marca `ont.source` (`resolver` | `smartolt`).
- **3.6 — doble camino en lectura viva**: [`_read_ont_live_by_pppoe`](backend/src/routers/connections.py:1096)
  intenta primero el resolver (cache-aware, con serial) y deja SmartOLT como fallback.
- **3.7 — Huawei FDB requiere vlan**: advertencia no bloqueante en [`OltPage.jsx`](frontend/src/pages/OltPage.jsx:531)
  cuando un uplink Huawei no tiene VLAN.
- **3.8 — re-resolución de `unresolved`**: TTL de 15 min ([`_recent_unresolved`](backend/src/routers/connections.py:306));
  `force=True` (botón "Actualizar info") sigue saltándose el TTL.
- **3.9 — `send_char_delay`**: sin acción (ya revertido; sin cambio neto).

Limpieza (§2 + §5.1):
- Eliminados los 4 helpers muertos de [`connections.py`](backend/src/routers/connections.py) y el
  import `OltUplink` + `import re` que quedaban huérfanos.
- Unificado `normalize_mac`: [`mac_lookup.py`](backend/src/olt/mac_lookup.py:30) delega en el parser
  único de [`mac_fdb.normalize_mac`](backend/src/olt/mac_fdb.py:40).

Pendientes que NO pertenecen a §3/§5 (sin cambios): registrar OLT de R019 + uplink, y la Fase 3
post-release (FDB TP-Link, cosecha de serial para routers de OLT única, sync → `ont_inventory`, OMCI multi-vendor).
