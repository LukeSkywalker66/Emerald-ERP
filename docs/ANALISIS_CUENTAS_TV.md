# Análisis y diseño — Cuentas de TV integradas al módulo CPE/ONT

> Estado: diagnóstico + diseño integrado para el próximo cambio mayor.
> Fecha: 2026-10-27

## 1. Objetivo

Definir cómo se manejan las cuentas de TV (usuarios PPPoE de IPTV) en los tickets de instalación de servicio de TV, cómo se relacionan con clientes y conexiones, cómo se administra su reutilización (baja/desasignación) y dónde pueden los operadores ver su estado y a quién están asignadas. El diseño se integra con el módulo CPE/ONT definido en [`PLAN_MODULO_CPE_TR069.md`](plans/PLAN_MODULO_CPE_TR069.md:1) y adopta el patrón carrier-class de **ticket como unidad de trabajo y bitácora de cambios**.

## 2. Estado actual

### 2.1 Modelo de datos

La cuenta de TV está modelada en [`TvAccount`](backend/src/models/installation.py:28), tabla `tv_accounts`:

- `id`, `username` (único), `password`.
- `connection_id` (nullable, FK a `connections.connection_id`, `ondelete=SET NULL`) — `NULL` = libre.
- `status` (`available` | `assigned`).
- `assigned_at` / `released_at` (última asignación/liberación).

La migración [`2026_10_12_003_create_tv_accounts.py`](backend/alembic/versions/2026_10_12_003_create_tv_accounts.py:25) crea la tabla y siembra 250 cuentas (`cliente001..cliente250@2finternet.ar`).

### 2.2 API

Router [`tv_accounts.py`](backend/src/routers/tv_accounts.py:31) montado en `/api/v2/tv-accounts`:

- `GET /api/v2/tv-accounts` (filtro `?status=`)
- `GET /api/v2/tv-accounts/next-available`
- `POST /api/v2/tv-accounts/{id}/assign` (body `connection_id`)
- `POST /api/v2/tv-accounts/{id}/release`

### 2.3 Flujo de creación

El wizard [`TvWizard.jsx`](frontend/src/components/tickets/wizards/TvWizard.jsx:77):

1. Busca una conexión existente del cliente.
2. Carga cuentas `available` + la sugerida.
3. Crea el ticket `tv` con `connection_id`.
4. **Después**, en llamada separada, ejecuta `assignTvAccount`.

La cuenta elegida solo queda en el texto de `description` (`Usuario TV: ...`), no como dato estructurado.

### 2.4 Relación con clientes

La cuenta **no** se vincula directo al cliente. La cadena es:

```
TvAccount.connection_id → Connection.connection_id → Connection.customer_id → Cliente
```

Modelos: [`TvAccount`](backend/src/models/installation.py:28), [`Connection`](backend/src/models/beholder.py:50), [`Cliente`](backend/src/models/beholder.py:83).

Esto coincide con la decisión conceptual acordada: la cuenta se asocia a una **conexión**, de modo que un cliente con dos domicilios puede tener dos cuentas distintas, o solo una en una de las conexiones.

### 2.5 Reutilización / baja

- Existe [`release`](backend/src/routers/tv_accounts.py:82), pero **nada lo invoca automáticamente**.
- [`WithdrawalWizard.jsx`](frontend/src/components/tickets/wizards/WithdrawalWizard.jsx:75) solo crea un ticket `withdrawal`; no libera la cuenta.
- El cierre/cancelación en [`tickets.py`](backend/src/routers/tickets.py:1255) hace rollback solo para `installation`; **no contempla `tv`**.

Resultado: al dar de baja TV, la cuenta queda `assigned` para siempre.

### 2.6 Visibilidad para operadores

- No hay página/UI para ver estado de cuentas ni a quién están asignadas.
- `GET /tv-accounts` devuelve `connection_id` pero no el cliente/dirección.

## 3. Integración con el módulo CPE/ONT

El módulo CPE ([`PLAN_MODULO_CPE_TR069.md`](plans/PLAN_MODULO_CPE_TR069.md:1)) gestiona y diagnostica las ONTs de los clientes **por conexión**:

- Resuelve el CPE por conexión: [`Subscriber.sn`](backend/src/models/beholder.py:16) → [`ConnectionAsset.serial_number`](backend/src/models/inventory.py:917) → `cpe_devices` (GenieACS cuando esté activo).
- Expone `GET /v2/cpe/connections/{id}` con modelo, serial, online, firmware.
- Frontend: [`CpeDevicePanel.jsx`](frontend/src/pages/cpe/CpeDevicePanel.jsx:1).

### 3.1 Jerarquía de datos

La ventana de clientes/CPE es una sola, con esta jerarquía:

```mermaid
flowchart LR
  CL[Cliente - dato base] --> C1[Conexion A]
  CL --> C2[Conexion B]
  C1 --> ONU1[ONT SN y modelo]
  C1 --> TV1[Servicio de TV - cuenta asignada]
  C2 --> ONU2[ONT SN y modelo]
  C2 --> TV2[Servicio de TV - sin cuenta]
```

Tanto el CPE/ONT como la cuenta de TV son **atributos de una conexión**.

## 4. Patrón carrier-class: el ticket como unidad de trabajo y bitácora

### 4.1 Cómo lo manejan los carriers (Telecom, Claro, etc.)

En sistemas carrier-class (CRM + OSS/BSS), **cada interacción con el cliente genera un registro de trabajo**:

1. **Interacción/Reclamo**: la llamada o solicitud abre un ticket (o "interaction record") con motivo, cliente y servicio afectado.
2. **Orden de trabajo**: si hay trabajo de campo o config, se deriva a una WO/Service Order. Si es solo administrativo (baja telefónica, cambio de clave), **no hay WO**: el ticket funciona como contenedor de bitácora.
3. **Cambios sobre el servicio**: toda modificación de un atributo (plan, clave WiFi, estado de TV) se ejecuta **dentro del contexto del ticket** y se registra como evento/actividad con `old → new`.
4. **Vista 360 del cliente**: agrega servicios e historial; los cambios nunca se hacen "sueltos", siempre referencian un ticket.

Resultado: la bitácora del cliente/conexión queda completa y auditable, y cada cambio tiene un "por qué" (el ticket).

### 4.2 Evaluación del flujo propuesto

El flujo propuesto (todo cambio atravesado por un ticket previo) **es correcto y es exactamente el patrón carrier-class**. No es confuso ni largo si se mitiga la fricción con dos reglas:

1. **Ticket administrativo liviano**: para cambios sin trabajo de campo (baja de TV telefónica, cambio de clave WiFi, reasignar cuenta TV) se usa un ticket **administrativo sin OT** — ya existe el mecanismo ([`TicketType.administrative`](backend/src/models/tickets.py:142) con `ticket_reason_id`). El operador elige el motivo y confirma en pocos clicks.
2. **El ticket abre el contexto de edición**: desde el ticket (o desde la ventana del cliente con el ticket activo como contexto), el operador opera sobre la conexión y cada cambio queda como evento de timeline con `old → new` (ya existe [`TicketTimeline`](backend/src/models/tickets.py:842)).

La alternativa (editar sin ticket) es más corta pero rompe la trazabilidad y dificulta saber quién/cuándo/por qué cambió algo. La fricción se paga una vez; la trazabilidad se usa siempre.

### 4.3 Aplicado a la cuenta de TV

- **Alta**: ticket de instalación TV → asigna cuenta a la conexión (atómico).
- **Baja**: ticket administrativo "Baja de servicio de TV" (sin OT) → desde la conexión se **des-relaciona** la cuenta (`connection_id = NULL`, `status = available`, `released_at = now`). Solo es un cambio administrativo; no se ejecuta nada por detrás. Queda disponible en la tabla solo lo que realmente no está en uso.
- **Reasignación**: la cuenta liberada queda disponible para la próxima instalación.

## 5. Diseño propuesto

### 5.1 Superficie de gestión

1. **Panel por conexión (módulo CPE/clientes)**: muestra ONT SN/modelo + servicio de TV (cuenta asignada o "sin TV") + acciones **asignar/liberar**, siempre dentro del contexto de un ticket.
2. **Vista global "Cuentas TV"** (opcional, liviana): padrón de 250 cuentas con filtro por estado y cliente/conexión asignada.

### 5.2 Enriquecimiento de ticket y OT

En el detalle de ticket ([`TicketDetailPage.jsx`](frontend/src/pages/TicketDetailPage.jsx:1530)) y de OT ([`WorkOrderExecutionPage.jsx`](frontend/src/pages/WorkOrderExecutionPage.jsx:727)), junto a los datos del cliente, mostrar un bloque "Conexiones del cliente":

- Lista de conexiones del cliente (multi-domicilio).
- Por conexión: dirección, PPPoE, **ONT SN/modelo**, y **TV: cuenta asignada o sin servicio**.

Backend a extender:

- [`tickets.py`](backend/src/routers/tickets.py:1076) (`connection_details`) y [`work_orders.py`](backend/src/routers/work_orders.py:507) (`ticket_info`): agregar `onu_sn`, `onu_model`, `tv_account` (username + status) para la conexión efectiva, y `customer_connections` (lista de conexiones del cliente con su ONT/TV).

### 5.3 Ciclo de vida

```mermaid
flowchart TD
  A[Cuenta disponible] -->|Ticket instalacion TV| B[Cuenta asignada a conexion]
  B -->|Ticket administrativo baja TV| A
```

- La **liberación es una acción administrativa manual** desde la conexión, siempre bajo un ticket (sin automatismo oculto).
- La **asignación es atómica** con la creación del ticket de instalación TV.

### 5.4 Atomicidad y trazabilidad

- Agregar `tv_account_id` (FK nullable a `tv_accounts`) en `tickets` y asignarlo en la misma transacción de creación del ticket TV.
- Registrar en el timeline del ticket: asignación/liberación con `old → new` y autor.
- Validar en `assign`: conexión existente, cuenta libre (`connection_id IS NULL` y `status = available`), y conexión sin otra cuenta activa.
- Auditoría de `assign`/`release` con el sistema de auditoría existente.

### 5.5 RBAC

Reusar lectura de `resource=clients`/CPE; agregar capability de escritura para asignar/liberar (p. ej. `tv_accounts.manage`). Detalle a confirmar en la sección 6.

## 6. Decisiones abiertas

1. **Subtipo de baja de TV**: confirmar que la baja se registra como ticket `administrative` con motivo "Baja de servicio de TV" (sin OT), en lugar de un `withdrawal` genérico.
2. **Vista global de cuentas**: ¿página propia (`/app/tv-accounts`) o solo dentro del panel por conexión?
3. **RBAC**: ¿qué roles pueden asignar/liberar cuentas?

## 7. Plan de implementación propuesto (orden)

1. Backend: enriquecer `connection_details`/`ticket_info` con ONT SN/modelo + TV account + conexiones del cliente.
2. Backend: enriquecer `GET /tv-accounts` con cliente y conexión asignada.
3. Backend: persistir `tv_account_id` en el ticket y asignar de forma atómica en la creación del ticket TV.
4. Backend: liberación manual bajo ticket administrativo + validaciones + timeline/auditoría de assign/release.
5. Frontend: panel por conexión — ONT SN/modelo + servicio de TV con acciones asignar/liberar dentro del contexto del ticket.
6. Frontend: vista global de Cuentas TV (si aplica según decisión 2).
7. Frontend: mostrar ONT SN/modelo y cuenta TV en detalle de ticket y de OT.
8. Frontend: hacer atómico [`TvWizard.jsx`](frontend/src/components/tickets/wizards/TvWizard.jsx:77) y reflejar la cuenta asignada.
9. Documentación final del flujo implementado.

## 8. Workstream relacionado: normalización TR-069 y recolección de datos CPE

**Relación con este diseño:** este workstream es la base para que, al tomar un ticket de cambio de clave WiFi, el sistema sepa automáticamente si se resuelve remoto o requiere visita. Es previo/paralelo al manejo administrativo de cuentas de TV, que **no** depende de TR-069 (asignar/liberar cuenta es solo un dato administrativo por conexión).

**Regla de decisión (cambio de clave WiFi):**

- Cliente de aire antena → no hay acceso remoto al router → visita.
- Fibra con ONT en bridge → no hay acceso al router → visita.
- Fibra con ONT TP-Link que no acepta OMCI para TR-069 → visita.
- Fibra con ONT administrable vía TR-069 → se resuelve desde el sistema, sin visita.

**Proceso nocturno propuesto:**

1. **Normalización TR-069**: por cada ONT de la red, determinar si es administrable vía TR-069; para las que lo permitan, habilitar el ACS vía OMCI desde la OLT.
2. **Recolección de datos CPE**: traer y cachear por conexión — hosts conectados (LAN/WiFi), banda y canal WiFi, estado/velocidad de puertos LAN, tráfico up/down por host, lease time si el CPE lo expone.
3. **Reconsulta online**: endpoint para refrescar bajo demanda antes de resolver un ticket.
4. **Check de llegada pre-ticket**: mini verificación TR-069 al tomar el ticket, para confirmar que realmente se puede cambiar sin visita.

**Viabilidad:** factible y no gigantesco si se fasea, porque el ACS (GenieACS) ya está configurado y hace el trabajo pesado. El esfuerzo se concentra en: perfiles TR-181 por vendor/modelo (data-driven), habilitación OMCI por OLT vía SmartOLT (la parte más vendor-específica), el job nocturno y las tablas de cache.

**Fases sugeridas:**

1. Inventario: mapear conexión → ONT y marcar administrables vs no administrables.
2. Habilitación OMCI para modelos soportados.
3. Recolección nocturna de datos básicos + cache.
4. Reconsulta online y check de llegada pre-ticket.
5. Escritura remota real (aplicar clave WiFi vía tarea GenieACS).

### 8.1 Acceso directo a la OLT y deprecación gradual de SmartOLT

**Estado actual:** el cliente [`smartolt.py`](backend/src/clients/smartolt.py:1) es una capa de API SaaS sobre las OLTs y hoy solo provee **lectura**: listado de ONUs, estado, señal óptica y VLANs. No expone OMCI.

**Conclusión:** para habilitar TR-069 vía OMCI hay que llegar a la OLT **de todas formas**; SmartOLT nunca cubrió esa capacidad. Por lo tanto, ir directo a la OLT no es un "pasamanos extra", es la capacidad que falta.

**Estrategia recomendada:**

- **SNMP** para monitoreo/lectura (inventario ONU, RX/TX óptico, estado, puertos, contadores). MIBs por vendor.
- **SSH/CLI** para aprovisionamiento/OMCI (habilitar ACS TR-069, config de servicio). Es lo que usan los técnicos en campo y da comando/respuesta determinista.
- **Patrón driver**: definir una interfaz `OltDriver` (`list_onus`, `get_onu_status`, `get_onu_signal`, `send_omci`, ...) con implementaciones por vendor; SmartOLT queda como un driver inicial/fallback mientras se migra.
- **Deprecación gradual**: agregar drivers SSH/SNMP para los modelos de OLT reales, validar lado a lado contra SmartOLT, y recién entonces desactivar SmartOLT por OLT.

**Costo real:** no es el protocolo, es la **especificidad por vendor** (sintaxis CLI OMCI, MIBs) y la gestión de credenciales/sesiones SSH. Eso se aísla en el patrón driver.

### 8.2 Matriz OLT × ONT y discovery de perfiles

La habilitación OMCI **no es única**: depende de la combinación **vendor/modelo de OLT** × **vendor/modelo de ONT**. Cada combinación puede requerir un abordaje distinto y no existe una única forma probada; demanda prueba y error controlada.

**Modelo de perfiles data-driven (recomendado):**

- Tabla de perfiles clave `olt_vendor + olt_model + ont_vendor + ont_model` → plantillas de comandos OMCI + parámetros.
- Cada perfil tiene estado (`draft`, `tested`, `deprecated`) y versión, para poder iterar sin tocar código.
- Un mismo vendor de OLT con ONTs de distinto vendor son filas distintas de la matriz.

**Proceso de discovery (onboarding de una combinación nueva):**

1. Con una ONT de laboratorio conocida, ejecutar el comando OMCI candidato.
2. Capturar salida y validar que el ACS TR-069 quedó configurado.
3. Registrar el perfil como `tested` con evidencia.
4. Recién entonces el job nocturno aplica ese perfil en producción.

Esto separa el **prueba y error** (en laboratorio) de la **operación** (aplicar solo perfiles probados), y hace el sistema ajustable sin deploy.

### 8.3 Modularidad de fuentes, probe de discovery y fuentes de referencia

**Estructura de paquetes aislada (objetivo):** que los commits de TR-069/OLT no toquen el resto de la app.

```
backend/src/olt/          # acceso a OLT (autocontenido)
  base.py                 # OltDriver (interfaz)
  smartolt_driver.py      # driver actual (fallback)
  huawei_ssh_driver.py    # CLI OMCI
  zte_ssh_driver.py       # CLI OMCI
  snmp_driver.py          # monitoreo/lectura
  profiles.py             # lookup de perfiles OLT x ONT (data-driven)
  probe.py                # CLI de discovery (NO se ejecuta en runtime)

backend/src/cpe/          # módulo CPE/TR-069 (autocontenido)
  genieacs.py / service.py / schemas.py / router.py / models.py
```

Los routers públicos (`routers/cpe.py`, `routers/tv_accounts.py`) dependen solo de interfaces/servicios, no de drivers concretos.

**Probe de discovery (recomendado):** un CLI simple e independiente (`olt/probe.py`) que ejecuta comandos OMCI de forma directa contra una ONT de laboratorio, muestra la salida y guarda el resultado. Sirve para probar todas las combinaciones **sin recrear el entorno completo**; cuando una combinación queda validada, se registra el perfil como `tested` y recién ahí lo usa el job nocturno.

**Fuentes de referencia (documentación, no código de runtime):** carpeta dedicada para:

- Logs de SmartOLT con los comandos OMCI ejecutados por ONT (indican lo que "funciona hoy").
- La herramienta propia previa de OMCI/TR-069.

Estos archivos **no se importan ni se ejecutan** en la app; son material para derivar los perfiles de la matriz. Ubicación sugerida:

```
reference/olt-omci/
  README.md               # índice y estado de cada fuente
  smartolt-logs/          # logs/export de comandos OMCI por ONT
  herramienta-propia/     # fuentes de la herramienta previa
```

Cada subcarpeta con su propio README indicando origen, alcance y qué se extrajo a perfiles.

## 9. Diseño de detalle — perfiles, job nocturno y panel

### 9.1 Data model de perfiles (matriz OLT × ONT)

**`olt_provisioning_profiles`** — el "qué comando para qué combinación":

- `id`, `olt_vendor`, `olt_model` (nullable = wildcard), `ont_vendor`, `ont_model` (nullable = wildcard).
- `omci_template` (JSONB): lista de comandos con placeholders (`acs_url`, `user`, `pass`, ...).
- `tr069_supported` (bool): `false` para combos que no aceptan OMCI TR-069 → implica "requiere visita".
- `status` (`draft` | `tested` | `deprecated`), `version`, `tested_at`, `tested_by`, `evidence`.
- Resolución por precedencia: match exacto (vendor+modelo) → match por vendor → wildcard → sin perfil.

**`ont_inventory`** — estado de normalización por ONT (se rellena con el job):

- `connection_id`, `serial_number`, `olt_vendor`, `olt_model`, `ont_vendor`, `ont_model`.
- `tr069_manageable` (bool resuelto), `tr069_enabled` (ACS efectivamente configurado).
- `normalization_status`: `pending | profile_missing | enabled | unsupported | failed`.
- `last_check_at`, `last_check_ok`, `last_error`.

**Cache de datos CPE** (recolección TR-069, snapshot por `synced_at` + `connection_id`):

- `cpe_hosts`: mac, ip, tipo (`lan`/`wifi`), banda, rssi, lease_time, rx/tx bytes, last_seen.
- `cpe_wifi_status`: ssid 2.4/5, canal, habilitado, psk enmascarada.
- `cpe_lan_ports`: índice, admin status, link, velocidad negociada, duplex.
- `cpe_devices` (ya en el plan CPE): modelo, firmware, online, last_inform.

### 9.2 Job nocturno (pipeline)

Ejecutado en ventana off-peak, idempotente y con reintentos:

1. **Inventario**: traer ONUs (SmartOLT hoy, OLT directo mañana) → upsert `ont_inventory`.
2. **Normalización**: por cada ONT resolver perfil de la matriz:
   - `tested` + `tr069_supported=true` → aplicar OMCI, verificar aparición en GenieACS → `enabled`.
   - `draft` / sin perfil → `profile_missing` (no toca nada).
   - `tr069_supported=false` → `unsupported` (requiere visita).
3. **Recolección**: solo para ONTs `enabled`, leer TR-181 básico vía GenieACS → upsert `cpe_hosts`, `cpe_wifi_status`, `cpe_lan_ports`, `cpe_devices`. Con throttling/batches para no saturar el ACS.
4. **Métricas/alertas**: cobertura (`enabled` vs total), pendientes de discovery, fallos.
5. **Reconsulta online**: endpoint separado, no parte del job.

### 9.3 UI del panel por conexión

Un solo panel por conexión (dentro de cliente/CPE) con bloques:

- **Cabecera de conexión**: dirección, PPPoE, plan.
- **ONT**: vendor/modelo, SN, online/firmware, badge de administrabilidad (`remoto ✓` / `visita ✗` / `pendiente discovery`), last check.
- **TV**: estado del servicio (cuenta asignada o sin TV), username de la cuenta, acciones **asignar/liberar** (solo con ticket como contexto).
- **Tabs** (del plan CPE): WiFi / LAN / Dispositivos / Historial, alimentados por la cache.
- **Banner de contexto de ticket**: si se abrió desde un ticket, muestra "operando sobre ticket #X — motivo Y"; si no, pide crear/vincular ticket antes de editar.

Flujo de baja de TV: ticket administrativo "Baja de servicio de TV" → en el bloque TV, botón "Desasignar cuenta" → confirmación → desvincula `connection_id` → evento en timeline del ticket.
