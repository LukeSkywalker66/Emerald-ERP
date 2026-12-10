# Plan — Próximo release: Reconciliación de ONTs + Biblioteca viva ONT/Marcas

Fecha: 2026-12-02. Estado: planificado (NO implementado). Sucede al release actual
"Resolución Autónoma de Conexiones + Cosecha de Seriales".

---

## 1. Contexto de partida (qué dejó el release actual)

- **Identidad base**: `ppp_secrets` (Mikrotik) → `pppoe_resolutions` (tabla canónica paralela,
  PK `pppoe_username + router_ip`). No se tocan `ont_inventory`, `connections`, `subscribers`
  ni `nightly_sync`.
- **Join PPPoE → router → VLAN → OLT**: `olt_uplinks` manual + FDB dirigida (Huawei/ZTE).
  SmartOLT pasó a ser enriquecedor, no la base.
- **Cosecha de seriales** (`harvest_ont_serials_task`, 4:15 AM): puebla
  `pppoe_resolutions.serial_number` / `ont_model` desde la OLT:
  - Huawei/ZTE: MAC (`last_caller_id`) → FDB → ubicación → `display ont info` / `show gpon onu detail-info`.
  - TP-Link: `show running-config` (serial ↔ pon/onu) + scan `show ont wan` (pppoe ↔ pon/onu).
  - La MAC de la ONT hoy sale del Mikrotik (`last_caller_id`), no de la tabla MAC de TP-Link.
- **TP-Link es crítico**: las ONT TP-Link NO existen en SmartOLT. Emerald es la única fuente
  de serial/modelo que ven los operadores para esas OLTs.

### Limitaciones conocidas al cierre de este release (importantes para no retrabajar)

1. **Serial esparso**: la cosecha solo completa filas con `olt_id` resuelto y solo cuando la
   ONT está online (aparece en FDB / `show ont wan`). ONTs offline o en routers de OLT única
   Huawei sin vlan quedan sin serial hasta la Fase 3.
2. **TP-Link sin MAC física**: la tabla MAC live de TP-Link (comando CLI) **no está verificada
   en campo**. La MAC que se guarda es la de sesión PPPoE (`last_caller_id`). En ONTs BRIDGE,
   esa MAC es la del router del cliente (aguas abajo de la ONT), no la MAC física de la ONT.
3. **Enumeración completa de la OLT**: hoy cosechamos *por demanda* (solo las ONTs de PPPoE
   resueltos). NO enumeramos la totalidad del puerto PON (ONTs de depósito, dadas de baja,
   pre-Emerald sin PPPoE activo). Es exactamente lo que habilita este plan.
4. **Huawei `display ont info` por ONT**: no hay dump bulk verificado; se itera por ubicación
   sobre la sesión abierta (patrón `read_onts_by_location_batch`).

---

## 2. Objetivo del próximo release

Dejar los datos de ONTs **reales y con seguimiento total**:

1. Para cada ONT física (enumerada desde las OLTs), saber su estado real:
   **en cliente** (y con qué cliente/conexión), **en depósito**, o **dada de baja**.
2. **Ingresar** las ONTs pre-Emerald que están en el cliente pero nunca pasaron por el sistema.
3. Nutrir un **catálogo/biblioteca de ONTs y marcas** reutilizable entre despliegues de Emerald,
   administrable por fuera y auto-enriquecida con el propio uso.

---

## 3. Fases propuestas

### Fase A — Enumeración completa de ONTs por OLT (prerrequisito)

Ampliar la cosecha de "por demanda" a "inventario completo por OLT":
- **ZTE**: dump completo de ONUs (`show gpon onu detail-info` global o equivalente) → serial + modelo + ubicación.
- **Huawei**: comando bulk de ONTs (`display ont info summary` / `display ont info <f> all` — verificar en campo) → serial + modelo + ubicación.
- **TP-Link**: ya está cubierto por `_parse_running_config` (serial + modelo + pon/onu de TODAS las ONTs registradas, online u offline). Es el inventario completo por definición.
- Resultado: una vista `olts` → `ont_inventory` (o tabla nueva de descubrimiento) con TODAS las
  ONTs físicas, no solo las de PPPoE activo.

> Decisión de diseño pendiente: persistir el descubrimiento en `ont_inventory` directamente
> (columna `source="olt_discovery"`) o en una tabla intermedia de reconciliación. Recomendado:
> tabla intermedia `ont_discovery` (evita tocar `ont_inventory` hasta que un humano/regla apruebe).

### Fase B — Máquina de estados ONT

Estados canónicos por ONT (serial):
- `en_cliente` (con `connection_id`/`pppoe_username`).
- `en_deposito` (sin cliente, con ubicación de depósito).
- `baja` (registrada pero fuera de servicio).
- `sin_catalogar` (descubierta pero sin fila en el catálogo → requiere creación manual).

Reglas de clasificación (a validar con operación):
1. ONT descubierta en OLT + MAC/serial matchea un PPPoE resuelto → `en_cliente`.
2. ONT descubierta + sin match PPPoE + está en el inventario sin cliente → `en_deposito`.
3. ONT en inventario + no aparece en ninguna OLT → `baja` (o fuera de servicio).
4. ONT descubierta + no está en inventario ni catálogo → `sin_catalogar` + alerta de ingreso manual.

### Fase C — Ingreso de pre-Emerald

- Todo serial descubierto que no exista en el catálogo/inventario se reporta en una bandeja de
  revisión (con OLT, ubicación, modelo inferido y MAC asociada si existe).
- El operador confirma/crea el ítem de catálogo (marca/modelo) y la ONT entra a `ont_inventory`
  con su ubicación real.
- Mecanismo de alta masiva: agrupar por `ont_model` para crear el catálogo una sola vez.

### Fase D — Biblioteca viva de ONTs / Marcas

- Tabla `ont_catalog` (marca, modelo, vendor, specs OMCI/TR-069, perfiles aplicables) con UI de
  administración.
- Auto-enriquecimiento: cada ONT descubierta con modelo no catalogado alimenta una cola de
  "modelos pendientes"; al crearlos, se resuelven todas las ONTs de ese modelo en cascada.
- Exportable/importable para replicar la biblioteca en futuros despliegues de Emerald.

---

## 4. Dependencias y secuencia

1. Fase A (enumeración completa) es **prerrequisito** de B/C: no se puede reconciliar lo que no
   se puede enumerar.
2. Cerrar antes los huecos de la cosecha actual:
   - Verificar en campo el **comando bulk de Huawei** y el **comando MAC table de TP-Link**
     (para MAC física de ONT en modo BRIDGE).
   - Exigir/validar VLAN en uplinks Huawei (ya hay warning en UI; falta completar la cosecha
     de routers de OLT única).
3. Definir la fuente de verdad de "depósito" y "baja" (¿existe ya una tabla de stock/almacén?
   → integrar con el módulo de inventario/logística existente, no inventar una nueva).

---

## 5. Riesgos / dudas abiertas

- **Catálogo incompleto**: el parque es variado; la mayoría de modelos no estarán en el catálogo
  al inicio → carga manual considerable. Mitigación: Fase D con alta masiva por modelo.
- **Doble fuente de estado**: `ont_inventory` vs SmartOLT vs descubrimiento OLT pueden discrepar;
  hay que definir la autoridad (recomendado: OLT es la verdad física; SmartOLT, referencia
  histórica para ISPCube).
- **MAC en BRIDGE**: distinguir MAC de sesión (Mikrotik) de MAC física de ONT (OLT) para no
  mezclar identidades en la reconciliación.
- **Alcance del "depósito"**: validar si ya existe movimiento de stock para ONTs o hay que
  modelarlo.

---

## 6. Decidido / NO en este release

- Reconciliación + biblioteca viva → **próximo release**.
- OLT de R019 (TP-Link San Vicente) → se integrará en producción al recuperar management
  (1:1, router→OLT única; cae en `uplink_vlan`, sin código nuevo).

---

## 7. Scouting TP-Link real (dic-2026, DS-P7001-08 Cerrillos)

Resultados de campo que ajustan el diseño:

- **MAC por ONT NO disponible**: `show mac address-table` (y `dynamic`) solo muestra el trunk
  uplink `Te1/0/1`; las MAC de clientes aparecen detrás del puerto de trunk, no por PON/ONU.
  → No hay MAC física de ONT vía CLI. La MAC que guardamos es la de sesión PPPoE (Mikrotik).
- **Inventario completo**: `show ont info gpon 1/0/1-8` lista TODAS las ONTs (serial + estado
  online/offline + admin/active/config/match + line/service profile) en un comando. Implementado:
  [`_parse_ont_info`](backend/src/olt/tplink_cli.py:297) y [`TplinkCliReader.read_ont_inventory`](backend/src/olt/tplink_cli.py:473).
  Verificado contra la muestra real (2/2 filas, serial normalizado).
- **Óptica por puerto**: `show ont optical-info 1/0/{pon}` vuelca la tabla de todo el puerto
  (serial + RX/TX/VCC/BIAS/TEMP) — reutilizable para telemetría; el regex `_RE_OPTICAL_ROW` ya la cubre.
- **`terminal length 0`**: solo funciona en prompt exec (`#`), NO en `(config)#`. `_enable()` ya lo
  envía tras `enable` (en lecturas nunca se entra a config mode).
- **`show ont wan 1/0/{pon} {onu}`**: pide WAN connection ID (1-8) o `<cr>`; con ONT offline
  devuelve vacío. **Confirmado**: en ONT online trae `PPPoE user name : <usuario>` (probado
  `lroviedo`); `_extract_pppoe` ya lo parsea (regex `user\s*name\s*[:=]`).
- **Versión**: `show system-info` → `System Name: DS-P7001-08_E075CC`, `Software Version:
  1.0.1 Build 20220223`. `TplinkAdapter.version_command` ya era `show system-info`; se corrigió
  [`parse_version`](backend/src/olt/vendors.py:162) para leer el firmware SOLO de la línea
  `Software Version` (antes tomaba `1.0` de `Hardware Version`) y capturar `DS-P7001-08` completo.

### Estado de la integración TP-Link (cerrada salvo MAC física)

- Serial + modelo + ubicación + estado (online/offline): ✅ vía `show ont info gpon` / running-config.
- PPPoE ↔ ONT: ✅ vía `show ont wan`.
- Versión: ✅ `show system-info`.
- MAC física por ONT: ❌ no expuesta por CLI (la MAC table solo muestra el trunk `Te1/0/1`).
  La MAC que se usa es la de sesión PPPoE (Mikrotik `last_caller_id`).
