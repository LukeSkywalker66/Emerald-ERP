# Guía de implementación — Telemetría por pools (Nodos + Telegraf dinámico)

Estado: lista para testear en dev, pendiente rollout a staging y producción.

## 1. Qué resuelve

Hoy el `router_map` del Starlark de Telegraf usa IDs de interfaz WAN (`in_snmp/out_snmp`)
que quedan desfasados al recrear interfaces, lo que cruza pools entre routers y
corrompe el `ip_cliente` en InfluxDB.

La solución:

- **Nodos (Módulo Nodos)**: fuente de verdad `router → (router_pub, pools)`.
  El sondeo Mikrotik guarda pools (`ppp_*`/`personal_*`), IPs públicas y interfaces.
- **Telegraf dinámico**: Emerald renderiza el `telegraf.conf` con resolución por
  **pertenencia a pool** (regla de oro) y lo publica en el log server vía SSH:
  escritura atómica → `telegraf --test` → `systemctl restart`.

Regla de oro (Starlark):

- `xlat_dst` ∈ pools(router) → **descarga**, cliente = `xlat_dst` (si `0.0.0.0` → `dst`).
- `src` ∈ pools(router) → **subida**, cliente = `src`.
- si no → descartar.

## 2. Componentes involucrados

| Componente | Archivo |
|---|---|
| Modelo de nodos | [`backend/src/models/node.py`](backend/src/models/node.py) |
| Migraciones | `backend/alembic/versions/2026_11_11_001_create_router_nodes_table.py` y `2026_11_11_002_seed_nodes_capabilities.py` |
| Sondeo Mikrotik | [`backend/src/services/node_sync.py`](backend/src/services/node_sync.py) |
| Render del config | [`backend/src/services/telegraf_render.py`](backend/src/services/telegraf_render.py) |
| Deploy SSH | [`backend/src/services/logserver.py`](backend/src/services/logserver.py) |
| Router API | [`backend/src/routers/nodes.py`](backend/src/routers/nodes.py) |
| Jobs Celery | `backend/src/jobs/node_sync.py`, `backend/src/jobs/telegraf_deploy.py` |
| Frontend | [`frontend/src/pages/NodesPage.jsx`](frontend/src/pages/NodesPage.jsx), [`frontend/src/pages/SettingsPage.jsx`](frontend/src/pages/SettingsPage.jsx) |
| Config | [`backend/src/config.py`](backend/src/config.py), `.env` |

## 3. Pasos previos (una sola vez por entorno)

### 3.1 Claves SSH Emerald ↔ log server

Se usa un usuario dedicado `aemerald` en el log server, con clave SSH y sudo
restringido SOLO a `systemctl restart telegraf`.

**En el host de Emerald (donde corren los contenedores):**

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/emerald_logserver
cat ~/.ssh/emerald_logserver.pub   # copiar este contenido
```

**En el log server (Debian), como root:**

```bash
# 1) Usuario dedicado
useradd --create-home --shell /bin/bash aemerald

# 2) Authorized keys
install -d -m 700 -o aemerald -g aemerald /home/aemerald/.ssh
touch /home/aemerald/.ssh/authorized_keys
chown aemerald:aemerald /home/aemerald/.ssh/authorized_keys
chmod 600 /home/aemerald/.ssh/authorized_keys
echo "PEGAR_CONTENIDO_DE_emerald_logserver.pub" | tee -a /home/aemerald/.ssh/authorized_keys

# 3) Escritura del telegraf.conf sin sudo
# Opción A (grupo telegraf, si existe):
#   usermod -aG telegraf aemerald && chmod g+w /etc/telegraf
# Opción B (simple para lab/prod pequeña):
chown -R aemerald:aemerald /etc/telegraf

# 4) sudo NOPASSWD solo para restart (Telegraf NO recarga config con reload/HUP)
tee /etc/sudoers.d/aemerald >/dev/null <<'EOF'
aemerald ALL=(root) NOPASSWD: /bin/systemctl restart telegraf
EOF
chmod 440 /etc/sudoers.d/aemerald
```

**Pre-cargar la host key del log server (recomendado, evita el warning y fija la identidad):**

```bash
ssh-keyscan -H <LOG_SERVER_IP> >> ~/.ssh/known_hosts
```

**Probar desde el host de Emerald:**

```bash
ssh -i ~/.ssh/emerald_logserver aemerald@<LOG_SERVER_IP> 'echo OK'
ssh -i ~/.ssh/emerald_logserver aemerald@<LOG_SERVER_IP> 'sudo systemctl restart telegraf && echo RESTART_OK'
```

### 3.2 `~/.ssh` montado en backend y worker

Los tres `docker-compose*.yml` deben montar `~/.ssh` en **backend** y **celery_worker**:

```yaml
volumes:
  - ./backend:/app
  - ${HOME}/.ssh:/root/.ssh:ro
```

(El `celery_worker` ya lo tenía; se agregó al `backend` de dev, staging y prod.)

### 3.3 Variables de entorno (`.env`)

```ini
# Log server (servidor de telemetría donde corre Telegraf)
LOG_SERVER_HOST=<IP_DEL_LOG_SERVER>
LOG_SERVER_PORT=22
LOG_SERVER_USER=aemerald
LOG_SERVER_SSH_KEY_PATH=/root/.ssh/emerald_logserver   # path DENTRO del contenedor
LOG_SERVER_SSH_PASSWORD=                                # solo fallback, preferir clave
LOG_SERVER_SSH_TIMEOUT_SEC=30

# Rutas de Telegraf EN EL LOG SERVER
TELEGRAF_CONFIG_MAIN=/etc/telegraf/telegraf.conf
TELEGRAF_CONFIG_DIR=/etc/telegraf/telegraf.d
TELEGRAF_BIN=/usr/bin/telegraf
TELEGRAF_SYSTEMD_SERVICE=telegraf
TELEGRAF_NETFLOW_PORT=50055

# InfluxDB (ya deberían existir; el token se inyecta en el config renderizado)
ORACULO_INFLUX_URL=http://127.0.0.1:8086
ORACULO_INFLUX_TOKEN=<TOKEN>
ORACULO_INFLUX_ORG=2FInternet
ORACULO_INFLUX_BUCKET=netflow
```

> `LOG_SERVER_SSH_KEY_PATH` es el path **dentro del contenedor** (`/root/.ssh/...`),
> porque el comando SSH se ejecuta adentro de backend/worker.

## 4. Despliegue de código (por entorno)

```bash
cd /opt/emerald-dev   # o el path del repo en ese entorno

# 1) Migraciones (las aplica el backend al levantar, pero se puede forzar)
docker compose -f docker-compose.yml exec backend alembic upgrade head

# 2) Recrear backend (aplica el nuevo mount de ~/.ssh) y worker
docker compose -f docker-compose.yml up -d --build backend celery_worker

# 3) Frontend (build estático)
docker compose -f docker-compose.yml up -d --build frontend
```

> Cambiar `docker-compose.yml` por `docker-compose.staging.yml` según el entorno.

## 5. Configuración operativa (una vez desplegado)

### 5.1 Cargar el /22 del ISP

**Ajustes → General → "Rangos IP Públicas del ISP"**: una red CIDR por línea
(ej. `138.59.172.0/22`). Se guarda como `isp_public_ranges`.

### 5.2 Cargar nodos

**Red y Clientes → Nodos → Nuevo nodo**:

- Nombre, IP de gestión, puerto API (8799 en tu caso), usuario/contraseña API.
- `router_pub`: IP pública principal del router.
- Al guardar, se dispara el sondeo automático (pools, IPs, interfaces).

Verificar con **Activity (test)** y **RefreshCw (sondeo)**: debe traer RouterOS +
versión, pools `ppp_*`/`personal_*`, e interfaces sin el choclo de PPPoE dinámico.

### 5.3 Publicar el Telegraf

**Nodos → Telegraf**: revisar el preview y **Publicar (deploy)**.

O esperar al job nocturno (`nodes-sync-diario` 3:15 → `telegraf-deploy-diario` 3:25).

## 6. Verificación

1. `docker logs emerald_worker_dev` → beat registra `node_sync` y `telegraf_deploy`.
2. En el log server: `systemctl status telegraf` activo y sin errores.
3. `telegraf --test --config /etc/telegraf/telegraf.conf` no arroja error.
4. InfluxDB: consultar `ip_cliente` de un cliente conocido y verificar que pertenece
   a los pools de su router (no pools ajenos).
5. Graylog: cruzar `framed_ip` de una sesión con el `ip_cliente` del gráfico.

## 7. Rollback

El deploy guarda backup automático del config anterior en
`/etc/telegraf/telegraf.conf.bak.emerald` (en el log server):

```bash
ssh -i ~/.ssh/emerald_logserver aemerald@<LOG_SERVER_IP> \
  'sudo cp /etc/telegraf/telegraf.conf.bak.emerald /etc/telegraf/telegraf.conf && sudo systemctl restart telegraf'
```

## 8. Checklist de rollout

- [ ] Claves SSH: `emerald_logserver` generada en el host de Emerald.
- [ ] Usuario `aemerald` creado en el log server + `authorized_keys`.
- [ ] `sudoers.d/aemerald` con NOPASSWD solo para `systemctl restart telegraf`.
- [ ] Escritura de `/etc/telegraf` habilitada para `aemerald`.
- [ ] Conexión SSH manual probada (`echo OK` y `sudo systemctl restart`).
- [ ] `~/.ssh` montado en backend y celery_worker (los 3 compose).
- [ ] `.env` con `LOG_SERVER_*` y `TELEGRAF_*` correctos (path `/root/.ssh/...`).
- [ ] Migraciones `alembic upgrade head` aplicadas.
- [ ] Backend/worker recreados (`up -d --build`); frontend rebuild.
- [ ] `/22` del ISP cargado en Ajustes → General.
- [ ] Nodos cargados + test + sondeo OK.
- [ ] Preview de Telegraf revisado y deploy OK.
- [ ] Verificación de `ip_cliente` coherente en InfluxDB.

## 9. Escala y mejora futura (nota técnica)

### ¿Starlark aguanta 10.000 conexiones?

Sí, con el diseño actual. Lo que importa no es la cantidad de conexiones sino la
tasa de **flujos (métricas) por segundo** que exportan los routers. Para ~10.000
sesiones PPPoE, la tasa típica es de decenas de miles de métricas/s en hora pico,
y el Starlark ya quedó optimizado para eso:

- Los CIDR se convierten a rangos enteros **una sola vez** al cargar el script.
- El hot path por métrica hace solo `_ip_to_int` (1 split + 4 ints) y un loop de
  comparaciones enteras sobre ~20–40 rangos, sin parsear strings.

**Monitorear**: CPU del log server (`top`, `telegraf` self-monitoring). Si el
proceso Starlark empieza a consumir más de ~1 core sostenido, es el indicador
temprano de que hay que pasar a la alternativa nativa.

### Mejora futura (post-producción, si hace falta)

Alternativas más eficientes que el Starlark interpretado, en orden de esfuerzo:

1. **Procesador nativo Go para Telegraf** (plugin custom): misma arquitectura,
   pero compilado; ~10–100× más rápido en el hot path. Requiere mantener un
   módulo Go propio y recompilar telegraf con el plugin.
2. **Normalizador externo** (Fase 2 del plan original): un servicio stateless
   (ej. Vector) que recibe netflow, lee el inventario `router → pools` desde
   Emerald (API), enriquece/valida y escribe a InfluxDB. Desacopla la lógica de
   Telegraf y escala horizontal.
3. **Downsampling más agresivo**: si el cuello es InfluxDB y no CPU, subir
   `period` de `basicstats` o particionar buckets.

**Criterio de activación**: cuando el log server supere un umbral de CPU
sostenido (ej. >70% de un core en hora pico) o se detecten drops de flujos.
Hasta entonces, el Starlark optimizado es suficiente y de bajo riesgo.
