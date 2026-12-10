"""Render del `telegraf.conf` (Starlark por pools) desde el inventario de nodos.

Fase 1 de la estrategia: Emerald es la fuente de verdad `router → (router_pub, pools)`
y genera un `telegraf.conf` con resolución por **pertenencia a pool** (regla de oro),
sin depender de IDs de interfaz WAN.

Regla de oro:
- `xlat_dst` ∈ pools(router) → descarga, cliente = `xlat_dst` (si 0.0.0.0 → `dst`).
- `src` ∈ pools(router) → subida, cliente = `src`.
- si no → métrica de rechazo `netflow_rejected` (visibilidad en vez de corrupción).

Pools considerados "de clientes" (con telemetría):
- Prefijo `ppp`  → clientes PPPoE (`ppp_50M`, `ppp_100M`, ..., `ppp_tr069`, `ppp_VPN`).
- Prefijo `personal` → clientes del personal de la empresa (`personal_100`, ...).

Los rangos de Mikrotik vienen como `start-end` (o CIDR / IP suelta); se convierten a
CIDR **redondeando hacia afuera** (a /24 o lo más cercano que abarque más), para no
perder IPs fijas asignadas por encima del rango dinámico.

Eficiencia: el mapa legible en CIDR se inyecta como literal y el Starlark lo
precalcula UNA sola vez (al cargar el script) a rangos enteros `[lo, hi]`, de modo
que el hot path por métrica solo hace comparaciones de enteros (sin parsear strings).

El token de InfluxDB se inyecta desde `.env` (ORACULO_INFLUX_TOKEN) y nunca queda
hardcodeado en el repo.
"""
from __future__ import annotations

import ipaddress

from src import config


def _is_client_pool(name: str) -> bool:
    """Pool de clientes con telemetría: convención `ppp*` o `personal*`."""
    n = (name or "").lower()
    return n.startswith("ppp") or n.startswith("personal")


def _range_to_cidrs(rng: str) -> list[str]:
    """Convierte `start-end`, `ip/n` o `ip` a CIDRs redondeando hacia afuera."""
    rng = (rng or "").strip()
    if not rng:
        return []

    try:
        if "/" in rng:
            return [str(ipaddress.ip_network(rng, strict=False))]

        if "-" in rng:
            start_s, end_s = rng.split("-", 1)
            start = ipaddress.ip_address(start_s.strip())
            end = ipaddress.ip_address(end_s.strip())

            # Redondeo hacia afuera a /24: piso en el inicio, techo en el fin.
            start_floor = ipaddress.ip_address(int(start) & 0xFFFFFF00)
            end_ceil = ipaddress.ip_address(int(end) | 0x000000FF)
            if end_ceil < start_floor:
                end_ceil = start_floor

            return [
                str(net)
                for net in ipaddress.summarize_address_range(start_floor, end_ceil)
            ]

        ip = ipaddress.ip_address(rng)
        return [str(ipaddress.ip_network(f"{ip}/32", strict=False))]
    except ValueError:
        return []


def _client_pool_cidrs(node) -> list[str]:
    """CIDRs únicos (redondeados) de los pools `ppp*`/`personal*` del nodo."""
    cidrs: list[str] = []
    for pool in (node.pools or []):
        if not isinstance(pool, dict):
            continue
        if not _is_client_pool(pool.get("name") or ""):
            continue
        for r in pool.get("ranges") or []:
            for cidr in _range_to_cidrs(r):
                if cidr not in cidrs:
                    cidrs.append(cidr)
    return cidrs


def build_router_map(nodes) -> dict[str, list]:
    """Mapa legible `source → [router_pub, [cidrs]]`.

    Se usan como claves la IP de gestión (IP exportadora) y cada identidad
    (IP pública/WireGuard) como alias.
    """
    router_map: dict[str, list] = {}
    for node in nodes:
        if not node.enabled:
            continue
        cidrs = _client_pool_cidrs(node)
        pub = (node.router_pub or "").strip()
        if not cidrs:
            continue

        keys: list[str] = []
        if node.management_ip:
            keys.append(node.management_ip.strip())
        for ident in (node.identities or []):
            ident = str(ident).strip()
            if ident and ident not in keys:
                keys.append(ident)

        for k in keys:
            router_map[k] = [pub, cidrs]
    return router_map


# Starlark: `_ip_to_int` + precompute de rangos enteros + `apply` (hot path).
# El literal legible en CIDR se inyecta como argumento de `_build_router_map(...)`.
STARLARK_HEADER = '''def _ip_to_int(ip):
    parts = ip.split(".")
    if len(parts) != 4:
        return -1
    total = 0
    for p in parts:
        if not p.isdigit():
            return -1
        total = total * 256 + int(p)
    return total

def _build_router_map(cidr_map):
    router_map = {}
    for source, entry in cidr_map.items():
        pub = entry[0]
        ranges = []
        for cidr in entry[1]:
            addr, prefix_s = cidr.split("/", 1)
            addr_int = _ip_to_int(addr.strip())
            if addr_int >= 0 and prefix_s.isdigit():
                prefix = int(prefix_s)
                if prefix >= 0 and prefix <= 32:
                    # Máscara de RED de 32 bits: /24 -> 0xFFFFFF00.
                    mask = ((4294967295 << (32 - prefix)) & 4294967295) if prefix > 0 else 0
                    lo = addr_int & mask
                    hi = addr_int | (4294967295 ^ mask)
                    ranges.append([lo, hi])
        router_map[source] = [pub, ranges]
    return router_map

router_map = _build_router_map(%s)

def _match(ranges, ip):
    c = _ip_to_int(ip)
    if c < 0:
        return False
    for pair in ranges:
        if c >= pair[0] and c <= pair[1]:
            return True
    return False

def _reject(metric, in_bytes, reason, router_pub):
    metric.name = "netflow_rejected"
    metric.fields.clear()
    metric.fields["rejected_bytes"] = in_bytes
    metric.fields["rejected_count"] = 1
    metric.tags["reason"] = reason
    if router_pub != "":
        metric.tags["router_pub"] = router_pub
    return metric

def apply(metric):
    in_bytes = metric.fields.get("in_bytes", 0)
    if in_bytes == 0:
        return None

    router_ip = metric.tags.get("source", "")
    if router_ip not in router_map:
        return _reject(metric, in_bytes, "unknown_source", "")

    entry = router_map[router_ip]
    router_pub = entry[0]
    ranges = entry[1]

    xlat_dst = str(metric.fields.get("xlat_dst", ""))
    xlat_src = str(metric.fields.get("xlat_src", ""))
    src = str(metric.fields.get("src", ""))
    dst = str(metric.fields.get("dst", ""))

    direction = ""
    client_ip = ""

    # Descarga: el cliente es el DESTINO. Probamos post-NAT (`xlat_dst`) y
    # pre-NAT (`dst`) como fallback (flujos sin NAT o con xlat vacío).
    if direction == "" and xlat_dst != "" and xlat_dst != "0.0.0.0" and _match(ranges, xlat_dst):
        direction = "download"
        client_ip = xlat_dst
    if direction == "" and dst != "" and dst != "0.0.0.0" and _match(ranges, dst):
        direction = "download"
        client_ip = dst

    # Subida: el cliente es el ORIGEN. Probamos pre-NAT (`src`) y post-NAT
    # (`xlat_src`) como fallback (algunos firmware exportan el src ya traducido).
    if direction == "" and src != "" and src != "0.0.0.0" and _match(ranges, src):
        direction = "upload"
        client_ip = src
    if direction == "" and xlat_src != "" and xlat_src != "0.0.0.0" and _match(ranges, xlat_src):
        direction = "upload"
        client_ip = xlat_src

    if direction == "":
        return _reject(metric, in_bytes, "no_pool", router_pub)

    if client_ip == "" or client_ip == "255.255.255.255" or client_ip.startswith("224.") or client_ip.startswith("239."):
        return _reject(metric, in_bytes, "invalid_client", router_pub)

    metric.fields.clear()
    metric.tags["ip_cliente"] = client_ip
    metric.tags["router_pub"] = router_pub

    if direction == "download":
        metric.fields["download_bytes"] = in_bytes
    else:
        metric.fields["upload_bytes"] = in_bytes

    return metric
'''


def render_config(nodes) -> str:
    """Genera el `telegraf.conf` completo con la resolución por pools."""
    cidr_map = build_router_map(nodes)
    starlark = STARLARK_HEADER % repr(cidr_map)

    influx_url = config.ORACULO_INFLUX_URL or "http://127.0.0.1:8086"
    influx_token = config.ORACULO_INFLUX_TOKEN or ""
    influx_org = config.ORACULO_INFLUX_ORG or "2FInternet"
    influx_bucket = config.ORACULO_INFLUX_BUCKET or "netflow"
    netflow_port = config.TELEGRAF_NETFLOW_PORT

    return (
        "[agent]\n"
        '  interval = "10s"\n'
        "  skip_processors_after_aggregators = true\n"
        "  round_interval = true\n"
        "  metric_batch_size = 50000\n"
        "  metric_buffer_limit = 500000\n"
        '  collection_jitter = "0s"\n'
        '  flush_interval = "10s"\n'
        '  flush_jitter = "0s"\n'
        "  omit_hostname = false\n"
        "\n"
        "[[inputs.netflow]]\n"
        f'  service_address = "udp://:{netflow_port}"\n'
        '  read_buffer_size = "25MiB"\n'
        "\n"
        "[[processors.starlark]]\n"
        '  namepass = ["netflow"]\n'
        "  source = '''\n"
        f"{starlark}"
        "'''\n"
        "\n"
        "[[aggregators.basicstats]]\n"
        '  period = "1m"\n'
        "  drop_original = true\n"
        '  stats = ["sum"]\n'
        "\n"
        "[[outputs.influxdb_v2]]\n"
        f'  urls = ["{influx_url}"]\n'
        f'  token = "{influx_token}"\n'
        f'  organization = "{influx_org}"\n'
        f'  bucket = "{influx_bucket}"\n'
        "\n"
    )
