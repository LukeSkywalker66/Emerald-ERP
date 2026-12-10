# Requerimientos — Telemetría de consumo fiable + base de diagnóstico automatizado

Estado: **documento de requerimiento a futuro** (borrador vivo, se actualiza a medida que avanza).

## 1. Contexto y problema

- El gráfico de consumo y el historial de sesiones no coinciden con la lectura del Mikrotik.
- Esquema InfluxDB validado (correcto): measurement `netflow`, fields `download_bytes_sum`/`upload_bytes_sum`, tags `ip_cliente`/`router_pub`/`source`; rollup `netflow` (1m) → `netflow_resumen` (5m).
- [`telegraf.conf`](telegraf.conf:1) analizado: el procesador Starlark normaliza (`ip_cliente` = `xlat_dst` en descarga / `src` en subida; `router_pub` desde `router_map`), pero **borra los campos crudos** antes de escribir en InfluxDB.
- **Causa raíz pendiente de confirmar**: el `ip_cliente` termina con una IP de otro pool local (p. ej. `172.24.1.x`) en vez de la IP de la sesión PPPoE (p. ej. `172.45.1.201` de `mdlujan`). El cruce ocurre en la ingestión (Mikrotik netflow → Telegraf), **no** en Emerald.

## 2. Objetivos

1. Diagnosticar y corregir la ingestión para que `ip_cliente` sea **siempre la IP de la sesión PPPoE** (la del `framed_ip` de Graylog).
2. Validar la lectura de Graylog (duración de sesión, IP cliente, IP router) como fuente de verdad.
3. Modularizar las consultas de diagnóstico para reutilizarlas desde otros módulos/procesos.
4. Materializar un **índice de sesiones** `pppoe → (ip, router, inicio, fin, mac, rx/tx bytes)`.
5. Dejar una **base estable** para el worker de diagnóstico automatizado (prueba y ajuste constante).

## 3. Usuarios de prueba (fixtures de validación)

| pppoe | IP conocida | router (público) | Notas |
|---|---|---|---|
| `mdlujan` | `172.45.1.201` (fija ~1 año) | `138.59.175.5` | IP fija; ideal para detectar cruce de pool |
| `scsosa` | dinámica | `138.59.175.7` | ONT EG8021V5, 5 hosts WiFi |
| `cseva` | — | — | ONT EG8141A5 (sin `X_HW_*` en TR-098) |

(Completar con más usuarios de cada pool a medida que se validen.)

## 4. Validación Graylog (qué chequear y cómo)

Para cada usuario de prueba:

1. **Duración coherente**: para cada par `logged in`/`logged out`, `duración = fin - inicio` debe ser positiva y razonable (sin sesiones solapadas ni huecos).
2. **IP cliente correcta**: `framed_ip` debe ser la IP PPPoE real del abonado (contrastar contra Mikrotik `/ppp/active` o `/ppp/secret`).
3. **IP router correcta**: `router_ip` debe ser la IP pública del nodo (contrastar contra `nodes.ip_address` y la `router_map` de Telegraf).
4. **Contadores del logout**: parsear los RX/TX bytes del mensaje `logged out` (fuente autoritativa que coincide con Mikrotik).
5. **Emparejamiento robusto**: sesiones sin `logout` (abiertas) se cierran con "ahora" para el rango consultado.

Queries base (JSON body de `/api/search/universal/relative`):

```
query: "PPPOE" AND _exists_:pppoe_action
range: 2592000  (30 días)
fields: pppoe_action,framed_ip,mac_address,router_ip,timestamp
sort: timestamp:asc
```

## 5. Modularización de consultas de diagnóstico

Nuevo paquete `backend/src/services/diagnostics/` con contratos Pydantic claros:

- `graylog_sessions.py` — consulta Graylog, parseo, emparejamiento login/logout → `SesionPppoe`.
- `influx_traffic.py` — consulta InfluxDB por segmento (reutiliza la lógica actual de Oráculo).
- `session_index.py` — materialización y lectura del índice `pppoe_sessions`.
- `orchestrator.py` — reconstrucción del consumo: índice de sesiones → segmentos → InfluxDB → serie fusionada.

Contratos (Pydantic) mínimos:

```python
class SesionPppoe(BaseModel):
    pppoe: str
    framed_ip: str
    router_ip: str
    inicio: datetime
    fin: Optional[datetime]
    mac: Optional[str]
    rx_bytes: Optional[int]
    tx_bytes: Optional[int]

class SegmentoTrafico(BaseModel):
    ip_cliente: str
    router_pub: str
    inicio: datetime
    fin: datetime
```

Reglas de modularización:
- Cada consulta es **stateless** y **reintentable/idempotente**.
- Logging estructurado por módulo (`diagnostics.graylog`, `diagnostics.influx`, `diagnostics.session_index`).
- Sin lógica de negocio acoplada: el orquestador consume contratos, no detalles de HTTP/Influx/Graylog.

## 6. Índice de sesiones (pieza nueva)

Tabla Postgres `pppoe_sessions` (baja cardinalidad, una fila por sesión):

```
pppoe_username, framed_ip, router_ip, mac, inicio, fin, rx_bytes, tx_bytes, source
```

- **Fuente**: Graylog `logged in`/`logged out` (y Mikrotik como respaldo si hiciera falta).
- **Materialización**: job Celery nocturno + catch-up on-demand cuando un cliente consulta un rango no materializado.
- **Beneficio**: la consulta de consumo deja de depender de re-consultar Graylog en cada gráfico; se vuelve O(1) por cliente y reutilizable por el worker automatizado.

## 7. Base para el worker de diagnóstico automatizado

- El worker consumirá: **índice de sesiones** + InfluxDB (consumo) + Mikrotik (sesión viva) + OLT SNMP (óptica/estado) + TR-069 (dispositivos/señal).
- Diseño orientado a prueba/ajuste constante:
  - Cada fuente es un **proveedor** con una interfaz uniforme `probe(connection) -> dict`.
  - Resultados **firmados por fuente y timestamp** para trazabilidad.
  - **Idempotente**: re-ejecutar no duplica ni corrompe.
  - **Degradación elegante**: una fuente caída no tumba el diagnóstico completo.

## 8. Diagnóstico en el servidor de telemetría (log-srv-01)

Pasos cuando se abra la sesión VS Code Remote:

1. Capturar netflow crudo: `sudo tcpdump -i any udp port 50055 -w /tmp/netflow.pcap` mientras `mdlujan` genera tráfico.
2. Inspeccionar `src`, `dst`, `xlat_src`, `xlat_dst`, `in_snmp`, `out_snmp` de los flujos de `172.45.1.201`.
3. Validar la `router_map` (que `10.255.255.4` = `138.59.175.5` y `wan_interfaces [15, 22, 24, 39]` sean correctas).
4. Determinar el fix: campo del Starlark (`xlat_dst`/`src` → el correcto) o IDs de la matriz/interfaces WAN.

## 9. Criterio de aceptación

- El gráfico de consumo de `mdlujan` (IP fija) coincide con el contador del Mikrotik en el mismo rango.
- Las sesiones de Graylog muestran duración, IP cliente e IP router coherentes para todos los usuarios de prueba.
- Las consultas de diagnóstico están modularizadas y reutilizables (sin duplicar lógica).
- El índice de sesiones se materializa y la consulta de consumo es fina y rápida.
