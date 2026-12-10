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

## 8. Nota de diseño

Las consultas modulares (`services/diagnostics/`) residen en el backend de Emerald
(otro servidor). En log-srv-01 solo se ejecuta el diagnóstico puntual documentado aquí.
