# Red de gestión — Rutas y NAT para Emerald

> Cómo hacer que Emerald (dev/prod) alcance las IPs de gestión de los nodos
> Mikrotik a través del concentrador GenieACS, y cómo mantenerlo al sumar nodos.

## 1. Topología

| Host | IP pública (ens18) | LAN Hermandad (ens19) | Otra |
|------|--------------------|-----------------------|------|
| GenieACS (concentrador) | `138.59.172.24` | `10.99.99.1` | `10.200.99.1` (ens20, no se usa) |
| emerald-dev | `138.59.172.25` | `10.99.99.25` | — |
| emerald (prod) | `138.59.172.26` | `10.99.99.26` | — |
| log-srv-01 | `138.59.172.14` | `10.99.99.2` | — |

- **Emerald y el GenieACS están en la misma LAN `10.99.99.0/24`** (ens19).
- El GenieACS **ya reenvía y hace MASQUERADE** para source `10.99.99.0/24` hacia
  las subredes de gestión (WireGuard `wg0` + PPTP `ppp0/ppp1/ppp3/ppp4`). **No se toca.**
- El **gateway** que debe usar Emerald es `10.99.99.1` (NO `10.200.99.1`).

## 2. Subredes de gestión actuales

| Subred | Nodos | Vía en el concentrador |
|--------|-------|------------------------|
| `10.255.255.0/24` | R006, R007, R005, R169, R038 | `wg0` |
| `10.250.150.0/24` | R019 (`.3`) y otros `/32` | `ppp1`/`ppp4` |
| `172.46.0.0/21` | R011 (`.2`) | `ppp0` |
| `172.33.1.0/24` | R017 (`.1`) | `ppp3` |

> ✅ Corregido: R017 tenía `management_ip = 172.33.0.2` (vlan150, no alcanzable).
> La IP de gestión real es `172.33.1.1`, la dirección del PPTP client
> `pptp-genieacsVPN` hacia el concentrador (peer `172.33.1.2`). Verificada por
> ping (< 1 ms) y RouterOS API abierto en `:8799`. La sesión PPPoE de R017
> (ej. `lmora`) responde en < 1 s en lugar de los ~10 s del fallback a IP pública.

## 3. Comandos a ejecutar (una vez por host: dev y prod)

Ejecutar con `sudo` en **emerald-dev** y en **emerald (prod)**:

```bash
# ── Rutas estáticas hacia el concentrador (idempotente con `replace`) ─────────
ip route replace 10.255.255.0/24 via 10.99.99.1
ip route replace 10.250.150.0/24 via 10.99.99.1
ip route replace 172.46.0.0/21  via 10.99.99.1
ip route replace 172.33.1.0/24 via 10.99.99.1

# ── MASQUERADE por DESTINO: cualquier tráfico hacia las subredes de gestión sale
# con la IP del host (10.99.99.x). No importa la subred del bridge Docker.
for S in 10.255.255.0/24 10.250.150.0/24 172.46.0.0/21 172.33.1.0/24; do
  iptables -t nat -C POSTROUTING -d "$S" -j MASQUERADE 2>/dev/null \
    || iptables -t nat -A POSTROUTING -d "$S" -j MASQUERADE
done
```

> Verificado en dev: `iptables` está instalado (symlink en `/sbin` y `/usr/sbin`) y
> la red de Compose es `172.20.0.0/16` (`emerald-dev_default`). Con la regla por
> destino no hace falta conocer ese rango.

## 4. Persistencia (sobrevive reboot)

### Rutas — `/etc/network/interfaces`

Agregar `up ip route replace ...` dentro de la interfaz `ens19`:

```
auto ens19
iface ens19 inet static
    address 10.99.99.25/24
    up ip route replace 10.255.255.0/24 via 10.99.99.1
    up ip route replace 10.250.150.0/24 via 10.99.99.1
    up ip route replace 172.46.0.0/21  via 10.99.99.1
    up ip route replace 172.33.1.0/24 via 10.99.99.1
```

### NAT — `iptables-persistent`

```bash
sudo apt-get install -y iptables-persistent
sudo netfilter-persistent save   # guarda las reglas actuales
```

## 5. Cómo agregar un nodo nuevo

Cuando integrás un nodo con una `management_ip` nueva:

1. Determinar su subred de gestión (la que el concentrador ya enruta vía wg0/pppX).
2. Agregar la ruta si la subred es nueva:
   ```bash
   ip route replace <SUBRED> via 10.99.99.1
   ```
3. Agregar su MASQUERADE:
   ```bash
   iptables -t nat -C POSTROUTING -d <SUBRED> -j MASQUERADE 2>/dev/null \
     || iptables -t nat -A POSTROUTING -d <SUBRED> -j MASQUERADE
   ```
4. Verificar (ver §6) y persistir (§4).

### Subredes extra que el concentrador enruta vía `wg0` (solo si algún día se consulta)

`10.200.32.0/21`, `100.64.0.0/20`, `172.17.8.0/21`, `172.22.0/21`, `172.35.0/21`,
`172.36.0/21`. No hacen falta para la gestión de nodos actual.

## 6. Verificación

```bash
# Desde el host
ping -c 2 -W 2 10.255.255.2        # debe responder (< 5 ms por LAN de gestión)
ping -c 2 -W 2 10.250.150.3
ping -c 2 -W 2 172.46.0.2
ping -c 2 -W 2 172.33.1.1          # R017 (pptp-genieacsVPN)

# Desde un contenedor (el backend usa este camino)
docker exec emerald_backend_dev sh -c 'ping -c 2 -W 2 10.255.255.2 2>/dev/null || echo "sin ping (puede no tener ping instalado)"'
```

Luego probar el diagnóstico de un nodo en la UI (ej. `agroindustrial1`): debería
traer la sesión Mikrotik casi instantánea.

## 7. Rollback

```bash
ip route del 10.255.255.0/24 via 10.99.99.1
ip route del 10.250.150.0/24 via 10.99.99.1
ip route del 172.46.0.0/21  via 10.99.99.1
ip route del 172.33.1.0/24 via 10.99.99.1

for S in 10.255.255.0/24 10.250.150.0/24 172.46.0.0/21 172.33.1.0/24; do
  iptables -t nat -D POSTROUTING -d "$S" -j MASQUERADE
done
```

## 8. Notas

- Esto es **Phase 1** (infra manual + probe). La gestión automática desde Emerald
  (agente host + `mgmt_gateway` configurable) está planificada en
  [`plans/PLAN_MANAGEMENT_ROUTES.md`](plans/PLAN_MANAGEMENT_ROUTES.md:1) para un
  próximo parche.
- No tocar el GenieACS: sus reglas `10.99.99.0/24` ya cubren Emerald.
