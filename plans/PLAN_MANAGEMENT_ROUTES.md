# Plan — Gestión autónoma de rutas de gestión de nodos

> Estado: **PROPUESTA — análisis de arquitectura** (ver `plans/BACKLOG.md`).
> Objetivo: que Emerald administre por sí mismo las rutas del host hacia las IPs de
> gestión de los nodos Mikrotik (vía el concentrador TR-069), con probe de
> conectividad no bloqueante, de forma idempotente, auditable y portable.

## 1. Contexto del problema

- Los nodos tienen una `management_ip` privada (ej. `10.255.255.x`) que **no es
  alcanzable directamente** desde el host de Emerald.
- Todas esas IPs de gestión se concentran en el servidor TR-069
  `138.59.172.24` ↔ `10.200.99.1` (LAN virtual Proxmox entre dev y prod).
- Hoy [`node_sync._connect()`](backend/src/services/node_sync.py:50) prueba
  `management_ip` y, si falla (timeout ~10s), cae a `router_pub` (IP pública).
- El usuario quiere **autonomía**: que al dar de alta/baja/modificar un nodo,
  Emerald agregue/quite la ruta, pruebe `ping` y reporte si hay llegada, sin
  bloquear el alta del nodo. Y que la IP del concentrador sea configurable.

## 2. Decisión clave: ¿dónde viven las rutas?

Las rutas son **del host**, no del contenedor. Un contenedor Docker **no puede**
modificar la tabla de rutas del host salvo que se le dé `NET_ADMIN` + namespace
del host (peligroso). Estrategias evaluadas:

| Estrategia | Cómo | Pros | Contras |
|-----------|------|------|---------|
| **A. Agente host-side (recomendada)** | Emerald escribe el estado deseado (`routes.json`) en un volumen compartido; un `systemd` service/timer en el host lo aplica (`ip route`, `iptables`, `ping`) y escribe el resultado | App sin privilegios, sobrevive reinicios, auditable, desacoplado | Requiere instalar 1 servicio/script en el host |
| **B. SSH con sudo acotado** | Emerald ejecuta por SSH (usuario `emerald-net`) con `sudoers` NOPASSWD limitado a comandos exactos | Todo self-contained en un contenedor, cross-distro | Acopla app↔SSH, suma un secreto y más superficie |
| **C. NET_ADMIN / network_mode host** | Contenedor privilegiado con el namespace del host | Simple | Rompe el modelo de red actual, **inseguro** para una webapp |

**Recomendación: Estrategia A.** Es la más sólida y profesional: Emerald es la
fuente de verdad (persiste el estado deseado y el resultado), y un agente mínimo
del host aplica los comandos privilegiados. B queda como alternativa si se quiere
todo dentro del stack, con sudoers estricto.

## 3. Arquitectura propuesta

```
Emerald (backend)                      Host (Debian/iproute2)
  ├─ RouterManager (service)              ┌─ /etc/emerald/routes.json  (volumen)
  │   ├─ ensure_route(node)               │
  │   ├─ remove_route(subnet)             ├─ systemd: emerald-net-reconcile.service/timer
  │   └─ probe(subnet, ip)                │     · lee routes.json
  │                                       │     · ip route add/del (idempotente)
  ├─ Jobs / triggers                      │     · iptables SNAT (opcional)
  │   · al alta/baja/edición de nodo      │     · ping -c N -W t
  │   · reconcile al arranque             │     · escribe routes-result.json
  │                                       │
  └─ UI NodesPage                         └─ (resultado vuelve a Emerald vía volumen)
        · columna "Ruta" + "Alcance"          y se persiste en tabla `mgmt_routes`
```

- Emerald **nunca** ejecuta comandos privilegiados directamente.
- El agente host solo lee/escribe los dos archivos en un volumen montado
  (`/opt/emerald/network/`).

## 4. Modelo de datos

### 4.1 Configuración global (Settings)

| Clave | Tipo | Descripción |
|-------|------|-------------|
| `network.mgmt_gateway` | string | IP del concentrador (default `10.200.99.1`, público `138.59.172.24`). Configurable desde UI. |
| `network.mgmt_mode` | enum | `managed` (agente activo) \| `report-only` (solo prueba y reporta, no aplica) |

### 4.2 Tabla `mgmt_routes`

| Campo | Tipo | Uso |
|-------|------|-----|
| `id` | int PK | |
| `subnet` | string | CIDR de gestión (ej. `10.255.255.0/24`), único |
| `gateway` | string | gateway aplicado (snapshot de `network.mgmt_gateway`) |
| `node_ids` | jsonb | nodos que usan esta subnet (ref-counting) |
| `status` | string | `applied` / `failed` / `skipped` |
| `probe_ok` | bool | resultado del último ping |
| `probe_error` | string | detalle del fallo |
| `last_probe_at` | datetime | |
| `last_reconcile_at` | datetime | |

- **Ref-counting por subnet**: varios nodos comparten `10.255.255.0/24` (R006,
  R007, R038, R005, R169). La ruta se agrega una vez y se elimina solo cuando el
  **último** nodo de esa subnet se da de baja o cambia de IP.

## 5. Ciclo de vida

### Alta de nodo
1. Derivar `subnet` desde `management_ip` (o campo explícito `management_subnet`
   si la máscara no es /24).
2. `ensure_route(subnet, gateway)` → escribir en `routes.json`.
3. `probe(management_ip)` → ping con timeout corto.
4. Persistir en `mgmt_routes` con `status` y `probe_ok`. **No bloquear** el alta:
   el nodo queda creado y la ruta se marca `failed`/`pending` si no hay llegada.

### Cambio de IP de gestión
1. `remove_route(subnet_old)` (si el nodo era el último en esa subnet).
2. `ensure_route(subnet_new)` + probe.
3. Actualizar `mgmt_routes.node_ids`.

### Baja de nodo
1. Quitar el nodo de `mgmt_routes.node_ids`.
2. Si quedó vacío → `remove_route(subnet)` y quitar el SNAT asociado.

### Reconciliación
- Al arranque del agente y cada N minutos (systemd timer), comparar estado
  deseado vs `ip route show` y corregir desvíos (self-healing tras reinicio del
  host o borrado manual).

## 6. Firewall / NAT (camino de retorno)

La ruta sola no garantiza conectividad: los Mikrotiks deben saber **volver** al
host/contenedor. Dos opciones, en orden de preferencia:

1. **Ruteo simétrico en el concentrador** (recomendado): el `138.59.172.24`
   tiene rutas hacia cada management y hacia la subred del bridge Docker. Sin NAT.
2. **SNAT/MASQUERADE en el host** (si el concentrador no se toca):
   ```
   iptables -t nat -C POSTROUTING -d 10.255.255.0/24 -j MASQUERADE 2>/dev/null \
     || iptables -t nat -A POSTROUTING -d 10.255.255.0/24 -j MASQUERADE
   ```
   - Idempotente (`-C` check antes de `-A`) y con ref-counting por subnet.
   - Se elimina junto con la ruta cuando la subnet queda sin nodos.

**Nota sobre rangos Docker**: los bridges de Docker (`172.17.0.0/16`, `172.18.0.0/16`)
caen dentro de `172.16.0.0/12`; las subredes de gestión `172.33.x` y `172.46.x`
están **FUERA** de ese rango, así que **no hay colisión** con las rutas de gestión.

## 7. Portabilidad / SO

- **Asumir Linux + iproute2** (Debian, Ubuntu, y la mayoría de server-Linux).
- **Abstraer** tras una interfaz `RouteProvider`:
  - `DebianIpRouteProvider` → `ip route`, `ip -br addr`, `ping`, `iptables`.
  - `ReportOnlyProvider` → solo `ping`/reporte (para entornos no compatibles).
- Detectar el SO en el arranque del agente; si no es Linux/iproute2, pasar a
  `report-only` y avisar en la UI (no falla, no aplica).
- Todos los comandos exactos se documentan en `docs/CONFIG_NETWORK.md`.

## 8. Seguridad

- La app **no** recibe `NET_ADMIN`; el agente host es el único privilegiado.
- El agente corre con un usuario dedicado y, si usa sudo, `sudoers` acotado a
  comandos exactos (nunca shell amplio).
- Cada alta/baja/probe se loguea (tabla `mgmt_routes` + log) para auditoría.

## 9. Documentación requerida

- `docs/CONFIG_NETWORK.md`: cómo se instala el agente host, el volumen compartido,
  el gateway del concentrador, y el modelo de rutas/SNAT.
- UI: en NodesPage, columna de estado de ruta (`applied/failed/pending`) + tooltip
  con `probe_error`, para que el operador vea "hay o no hay llegada".

## 10. Fases de implementación

| Fase | Contenido |
|------|-----------|
| 1 | Settings `network.mgmt_gateway` + `network.mgmt_mode` + tabla `mgmt_routes` + migración |
| 2 | `RouterManager` (ensure/remove/probe) + proveedores Debian/report-only |
| 3 | Agente host (`emerald-net-reconcile`) + volumen compartido + systemd unit/timer |
| 4 | Integración con alta/baja/edición de nodo (no bloqueante) + reconcile al arranque |
| 5 | UI: estado de ruta en NodesPage + documentación `docs/CONFIG_NETWORK.md` |
| 6 | (opcional) SNAT automático + pinning de subnet Docker |

## 11. Definición de hecho (DoD)

- Al integrar un nodo, se genera su ruta hacia el concentrador, se prueba el ping
  y se muestra el resultado en la UI sin bloquear el alta.
- Al dar de baja o cambiar la IP de gestión, la ruta vieja se elimina (respetando
  ref-counting) y se aplica la nueva.
- El gateway del concentrador es configurable (no hardcode).
- Tras un reinicio del host, el estado de rutas se reconcilia solo.
- Emerald no requiere privilegios de red en el contenedor.

## 12. Decisiones tomadas (tras relevar el Debian ACS y los hosts)

Topología real (de `/etc/network/interfaces`):

- **emerald-dev**: ens18 `138.59.172.25`, ens19 `10.99.99.25` (LAN Hermandad Virtual).
- **emerald (prod)**: ens18 `138.59.172.26`, ens19 `10.99.99.26`.
- **GenieACS**: ens18 `138.59.172.24`, ens19 `10.99.99.1`, ens20 `10.200.99.1`
  (VLAN Proxmox **no usada por Emerald**).
- **log-srv**: ens19 `10.99.99.2`.

Emerald vive en **`10.99.99.0/24`**, la MISMA LAN que ens19 del GenieACS y el log
server. Por eso las reglas `FORWARD`/`MASQUERADE` del Debian para source
`10.99.99.0/24` **ya cubren a Emerald**: **no hay que tocar el Debian**.

El Debian ya es concentrador: `wg0` lleva `10.255.255.0/24` (+ `10.200.32.0/21`,
`100.64.0.0/20`, `172.17.8.0/21`, `172.22.0/21`, `172.35.0/21`, `172.36.0/21`);
PPTP lleva `172.46.0.0/21` (ppp0), `10.250.150.x` (ppp1/ppp4), `172.33.1.0/24` (ppp3).

Gap R017: `172.33.0.2` no tiene ruta (ppp3 peer `172.33.1.1`, ppp2 DOWN).

Decisiones:

1. **Estrategia A (agente host)**: `ip route add/del` + `ping` + MASQUERADE por subnet.
2. **Gateway para Emerald = `10.99.99.1`** (ens19 del GenieACS, NO `10.200.99.1`).
   El Debian **no se toca** (ya reenvía y masquerea `10.99.99.0/24`). En el host de
   Emerald: ruta estática `via 10.99.99.1` + MASQUERADE solo para contenedores Docker.
3. **Campo `management_subnet` por nodo** (opcional, default `/32`), con ref-counting.
   Las máscaras NO son uniformes (/24, /21, /32).

## 13. Recomendación final y alcance

**¿Quién debe gestionar las rutas en un ERP carrier-class?** En la práctica de
telcos/ISP maduros, la red (rutas, VPN, OSPF, firewall) la administra una capa
separada de network automation (Netbox como fuente de verdad + Ansible/Nornir para
aplicar), y el ERP/OSS **solo consume conectividad y reporta**. El ERP no es un
router manager.

Para el tamaño actual de Emerald, la vía equilibrada es:

- **Phase 1 (rápida, recomendada ahora)**: agregar las rutas estáticas `via 10.99.99.1`
  + el MASQUERADE de contenedores **una vez** en cada host (persistente en
  `/etc/network/interfaces` o netplan + `iptables-persistent`), y que Emerald
  **solo haga probe/reporte** (`network.mgmt_mode = report-only`). No rompe la
  operativa actual (rutas específicas + regla NAT aditiva, sin tocar la default).
- **Phase 2 (cuando el churn de nodos lo justifique)**: automatizar con el agente
  host (`Estrategia A`) para que alta/baja/edición de nodo manejen las rutas.

El `mgmt_gateway` configurable en Settings es lo único específico del entorno, y es
dato (no código): correcto.

**Log server**: `10.99.99.2` está en la MISMA LAN `10.99.99.0/24` que Emerald, así
que ya es alcanzable a velocidad de LAN sin rutas extra. Si hoy Graylog/Influx se
consultan por IP pública (`138.59.172.14`), conviene apuntar a `10.99.99.2` en el
`.env` — eso sí acelera las consultas.
