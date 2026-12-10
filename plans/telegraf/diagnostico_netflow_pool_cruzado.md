# Diagnóstico — cruce de pool en ingestión netflow

Estado: diagnóstico en curso en log-srv-01 (sin tocar config de producción).

## 1. Objetivo

Determinar por qué `ip_cliente` queda rotulada con una IP de otro pool local
(`172.24.1.x`) en vez de la IP de sesión PPPoE (`172.45.1.201` de `mdlujan`),
y proponer un fix mínimo en el Starlark o en la `router_map`.

## 2. Hechos confirmados

- Input netflow UDP `:50055` → processor Starlark (`namepass = ["netflow"]`).
- El Starlark lee `router_ip = tags["source"]` (IP exportadora) y mapea a
  `[ip_publica, [ids_wan]]` vía `router_map`.
- Dirección: `in_snmp in wan` → descarga (`ip_cliente = xlat_dst`); `out_snmp in wan`
  → subida (`ip_cliente = src`); si ningún snmp está en la lista → flujo descartado.
- El Starlark **borra los campos crudos** antes de escribir en InfluxDB; por eso
  hay que leerlos del pcap.
- **Evidencia de exportación (pcap)**: 7 exportadores, todos claves válidas del mapa:
  `10.255.255.3` (26248), `10.255.255.5` (14965), `172.46.0.2` (6825),
  `10.255.255.4` (5886), `10.250.150.5`, `10.250.150.3`, `10.255.255.2`.
  → `10.255.255.4` (router de `mdlujan`) **sí exporta y sí está en el mapa** (H3 descartada).
- Destino de los flujos: `10.99.99.2:50055` (IP de gestión del log-srv).

## 3. Hipótesis (destiladas a 1–2)

- H1 — IDs WAN desfasados: los `in_snmp/out_snmp` reales de `10.255.255.4` ya no son
  `[15, 22, 24, 39]`; un ID LAN/pool-local terminó dentro de la lista WAN.
- H2 — Doble NAT/CGNAT: `xlat_dst` post-NAT trae `172.24.1.x` en vez del `framed_ip` PPPoE.
- H3 — Exportador mal mapeado → **descartada** (ver sección 2).
- H4 — Exportación en hop incorrecto.
- H5 — Asimetría de vistas NAT en el Starlark (descarga `xlat_dst` post-NAT vs subida `src` pre-NAT).
- H6 — Correlación errónea de eventos NAT/IPFIX en la agregación.
- H7 — Offset de índice de interfaz en la plantilla NetFlow.

## 4. Comandos de ejecución (corregidos)

Decodificación: tshark **no** disecciona el puerto `50055` como netflow por defecto
(solo 2055/2056/4739/9995/9996). Hay que forzar con `-d`. Además, `ip.addr == X`
filtra el encabezado UDP (exportador↔telegraf), **no** los registros de flujo.

### 4.1 Instalar tshark

```sh
echo 'wireshark-common wireshark-common/install-setuid boolean false' | sudo debconf-set-selections
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y tshark
sudo chmod a+r /tmp/netflow.pcap
```

### 4.2 Determinar protocolo (v9 = 0009, IPFIX = 000a)

```sh
tshark -r /tmp/netflow.pcap -c 3 -x 2>/dev/null | head -80
```

### 4.3 Decodificar y ver estructura

```sh
# IPFIX (lo más probable: el Starlark usa xlat_src/xlat_dst, campos post-NAT de IPFIX)
tshark -r /tmp/netflow.pcap -d udp.port==50055,ipfix -c 5 -V 2>/dev/null | head -200

# NetFlow v9 (alternativa)
tshark -r /tmp/netflow.pcap -d udp.port==50055,cflow -c 5 -V 2>/dev/null | head -200
```

### 4.4 Filtrar flujos por registro (no por ip.addr)

Una vez conocido el protocolo:
- NetFlow v9: `cflow.srcaddr`, `cflow.dstaddr`, `cflow.input_snmp`/`cflow.output_snmp`, `cflow.octets`.
- IPFIX: `ipfix.sourceIPv4Address`, `ipfix.destinationIPv4Address`,
  `ipfix.postNATSourceIPv4Address`, `ipfix.postNATDestinationIPv4Address`,
  `ipfix.ingressInterface`, `ipfix.egressInterface`, `ipfix.octetDeltaCount`.

## 5. Validación router_map (Tarea 2)

Confirmar que `source = 10.255.255.4` = `138.59.175.5` y que los `in_snmp/out_snmp`
reales son `[15, 22, 24, 39]`:

```sh
ssh admin@138.59.175.5 '/interface print detail'
# comparar índices SNMP de las WAN contra [15, 22, 24, 39]
```

## 6. Validación Graylog (Tarea 3)

```sh
curl -s -u TOKEN: 'http://127.0.0.1:9000/api/search/universal/relative?range=2592000' \
  -H 'Content-Type: application/json' \
  -d '{"query":"\"PPPOE\" AND _exists_:pppoe_action",
       "fields":["pppoe_action","framed_ip","mac_address","router_ip","timestamp"],
       "sort":"timestamp:asc"}'
```

Chequear por sesión: duración sin solapes, `framed_ip` = IP PPPoE real,
`router_ip` = IP pública del nodo, contadores RX/TX del logout coherentes.

## 7. Reporte (Tarea 4)

Entregar con evidencia: (a) campos crudos del flujo de `mdlujan`, (b) punto exacto
del cruce del pool, (c) fix mínimo propuesto sin aplicar en producción.

## 7.1 Hallazgos confirmados (evidencia del pcap)

- Protocolo **NetFlow v9** con campos postNAT: template incluye `8`(src), `12`(dst),
  `10`(in_snmp), `14`(out_snmp), `1`(in_bytes), `2`(in_pkts), `225`(xlat_src),
  `226`(xlat_dst). El mapeo del Starlark es coherente con el template.
- **`router_map` WAN desfasado**: en R05 (`10.255.255.4`) la WAN real es solo `15`
  (`in_snmp=15` 15025×, `out_snmp=15` 63277×). `22`, `24`, `39` no aparecen en
  ningún flujo. Las interfaces LAN son índices dinámicos `157xxxxx` (`0x00F0xxxx`,
  túneles PPPoE).
- **`mdlujan` (`172.45.1.201`) no generó tráfico durante la captura**: ausente en
  `src`/`dst`/`xlat_src`/`xlat_dst` de todo el pcap. Su vecino `172.45.1.200` sí
  aparece y se rotula bien (`xlat_dst=172.45.1.200`).
- **El pool `172.24.1.x` vive en R07 (`10.255.255.3`)**, no en R05. En R05 el pool
  CGNAT es `172.25.1.x`.
- Dirección validada: descarga (`in=15`) → `xlat_dst` = IP real del cliente; subida
  (`out=15`) → `src` = IP real del cliente.

## 7.2 Comandos pendientes

```sh
# A) Graylog — framed_ip real de mdlujan (reemplazar TOKEN)
curl -s -u 'TOKEN:' 'http://127.0.0.1:9000/api/search/universal/relative?range=2592000' \
  -H 'Content-Type: application/json' \
  -d '{"query":"\"PPPOE\" AND _exists_:pppoe_action AND pppoe:mdlujan",
       "fields":["pppoe_action","framed_ip","mac_address","router_ip","timestamp"],
       "sort":"timestamp:asc","limit":500}' | python3 -m json.tool

# B) Mikrotik R05 — interfaces actuales (qué son 15/22/24/39)
ssh admin@138.59.175.5 '/interface print detail'

# C) Recaptura con mdlujan generando tráfico real (speedtest/streaming)
sudo tcpdump -i any udp port 50055 -s 0 -w /tmp/netflow_mdlujan.pcap
```

## 7.3 Diagnóstico final y fix propuesto

### Evidencia

- **InfluxDB** (`router_pub=138.59.175.5`, 30d): `ip_cliente` mezcla pools ajenos —
  `172.24.1.x`, `172.25.1.x`, `172.26.1.x`, `172.33.1.x`, `172.34.1.x`, `172.45.1.x`,
  `192.168.x.x`. Totales: `172.45.1.200` = 10,77 GB; `172.45.1.201` (mdlujan) = 62 KB;
  `172.24.1.201` (otro cliente CGNAT) = 3,4 KB.
- **pcap** R05 (`10.255.255.4`): WAN real = solo `15`; `22/24/39` no aparecen;
  interfaces LAN = `157xxxxx` (dinámicas PPPoE).
- **Graylog**: `mdlujan` `framed_ip=172.45.1.201` (fija), `router_ip=138.59.175.5`.

### Punto exacto del cruce

La entrada `"10.255.255.4": ["138.59.175.5", [15, 22, 24, 39]]` de la `router_map`
está desfasada: `22`, `24`, `39` ya no son interfaces WAN. El Starlark clasifica como
WAN cualquier flujo con `in_snmp`/`out_snmp` dentro de esa lista, de modo que flujos
de otras interfaces (tránsito hacia otros pools) se etiquetan con `xlat_dst`/`src` de
pools ajenos y se publican bajo `router_pub=138.59.175.5`.

### Fix mínimo (sin aplicar en producción)

1. Corregir `router_map` de R05: `[15, 22, 24, 39]` → `[15]` (solo la WAN real).
2. Validar todas las entradas del mapa con `/interface print detail` + ifIndex SNMP.
3. Hardening Starlark (opcional): aceptar `ip_cliente` solo si pertenece a los pools
   conocidos del router; descartar pools ajenos y LANs de cliente (`192.168.x.x`).

## 8. Nota de diseño

Las consultas modulares (`services/diagnostics/`) residen en el backend de Emerald
(otro servidor). En log-srv-01 solo se ejecuta el diagnóstico puntual documentado aquí.

## 9. Diseño robusto (recomendación)

### 9.1 Por qué es frágil hoy

La `router_map` mezcla dos cosas distintas:
1. **Identidad del router** (`source` IP exportadora → `router_pub`): estable.
2. **Interfaces WAN** (IDs SNMP para detectar dirección): frágil, los IDs cambian al
   recrear interfaces.

Además no hay validación: un flujo con IP de pool ajeno se escribe igual
(corrupción silenciosa). Falta una capa de validación entre recepción y escritura.

### 9.2 Respuestas

1. **Mantener IDs sanos**: mover el mapeo a un artefacto generado desde el inventario
   de Emerald (`nodes.ip_address` + pools de PPP profiles). Un job de reconciliación
   alerte sobre: `source` desconocido (router nuevo), `ip_cliente` de pool ajeno
   (mapa desfasado) y drift de interfaces WAN (comparar observado vs configurado).
2. **Qué interfaz es WAN**: las que llevan tráfico público (uplink). Con 2 WAN, ambas
   van en el set. PERO el cliente no debería resolverse por IDs de interfaz.
3. **Inteligencia faltante**: validación por **pertenencia a pool**. Como las IP de
   cliente son siempre de los pools del PPP profile (sin CGNAT), el cliente correcto
   es el candidato (`src`/`dst`/`xlat_src`/`xlat_dst`) que cae dentro de los pools del
   router. Todo lo demás se descarta y se cuenta (alerta).
4. **Diseño robusto/escalable**:
   - Fuente de verdad: inventario `router → (router_pub, source, pools)`.
   - Normalizador: resuelve `ip_cliente` por pertenencia a pool (no por IDs de interfaz);
     dirección = según el campo que matcheó (`xlat_dst`=descarga, `src`=subida).
   - Conservar campos crudos para forense/reproceso.
   - Métricas de rechazo/desconocido para alertar (visibilidad en vez de corrupción).

## 10. Razonamiento del flujo de datos (estrategia)

### Qué trae cada registro trafficflow (NetFlow v9)

- `src`/`dst`: IPs pre-NAT. `xlat_src`/`xlat_dst`: IPs post-NAT.
- `in_snmp`/`out_snmp`: interfaz entrada/salida. `in_bytes`/`in_pkts`: volumen.

### Semántica con NAT en el router (FTTH y aire)

- Descarga: cliente = `xlat_dst` (dst-nat → IP privada PPPoE). Subida: cliente = `src`.
- IP fija pública: cliente = `dst`/`xlat_dst` (descarga) o `src` (subida).

### El ID de interfaz es redundante para resolver cliente+dirección

La dirección y el cliente se resuelven por pertenencia a pool, sin IDs de interfaz.
Los IDs quedan solo como metadata diagnóstica.

### Regla de oro

1. `xlat_dst` ∈ pools(router) → descarga, cliente = `xlat_dst` (si `0.0.0.0` → `dst`).
2. `src` ∈ pools(router) → subida, cliente = `src`.
3. si no → descartar + métrica (alerta).

### Filtrado y agrupación

- Capturar todo; filtrar en el normalizador por `source` conocido y cliente ∈ pools.
- Agrupar por (router, cliente); resolver cliente → `pppoe` vía índice de sesiones.

## 11. Obtención y mantenimiento del inventario de pools

### Dónde están los pools

- En el Mikrotik (fuente autoritativa): `/ppp profile` (`remote-address` = nombre de
pool) y `/ip pool` (nombre → rangos CIDR). También `/system identity`, IP de gestión
e interfaces WAN reales. No están en Emerald todavía.

### Proceso de sincronización (nocturno + on-demand)

- Job en Emerald conecta a cada router (SSH/API), extrae perfiles/pools/interfaces y
mantiene tablas: `routers`, `router_pools` (router_id, cidr),
`router_wan_ifaces` (router_id, snmp_id).
- La jerarquía `router → pool` es la clave: el lookup se hace primero por router, lo
que desambigua rangos solapados entre routers distintos.

### Cómo consume Telegraf

- El Starlark NO puede consultar DB en runtime. Dos caminos:
- A) Generar el `router_map` (pools + WAN) desde las tablas y recargar telegraf
 (rápido, destraba ya).
- B) Normalizador que lea las tablas y enriquezca/valide (robusto, escala).

### Recomendación

- Fase 1: generación de config + reload (corrige con datos reales de inmediato).
- Fase 2: normalizador stateless + reconciliación/alertas (escala y autosanado).

## 12. Especificación para Emerald (inventario → telegraf dinámico)

- Emerald sincroniza cada Mikrotik (REST/SSH): `/system identity`, IP exportadora,
  IP pública, `/ppp profile` + `/ip pool` (pools CIDR), interfaces WAN (diagnóstico).
- Tablas: `routers`, `router_pools(router_id, cidr)`, `router_wan_ifaces`.
- Telegraf: extraer `[[processors.starlark]]` a `/etc/telegraf/telegraf.d/router_inventory.conf`;
  Emerald lo renderiza desde las tablas con `router_map = source → [router_pub, [cidrs]]`
  y lógica por pool (no por IDs de interfaz).
- Escritura atómica (tmp+mv) → validar `telegraf --test` → `systemctl reload telegraf`
  (SIGHUP). Solo recargar si la validación pasa.
- Acceso de Emerald a log-srv-01: SSH (simple) o sidecar que lee la API de Emerald
  (desacoplado, recomendado).
- Frecuencia: sync nocturno + on-demand; reconstruir config solo si cambió el inventario.
