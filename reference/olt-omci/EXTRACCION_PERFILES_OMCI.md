# Extracción en limpio — perfiles OMCI/TR-069 para pruebas

> Consolidado de `smartolt-logs/log_Ejecuciones_SmartOLT.txt` y
> `herramienta-propia/provision_onus/`. Es la guía para poblar
> `olt_provisioning_profiles` y validar con el probe.

## 1. Parámetros ACS (comunes a todo)

| Parámetro | Valor |
|---|---|
| ACS URL | `http://138.59.172.24:7547` |
| VLAN de gestión (TR-069) | `150` |
| Prioridad/CoS | `2` (Huawei) / `tag pri 2` (ZTE) |
| Usuario ACS GenieACS | **definir en `.env`** (no hardcodear) |
| Password ACS GenieACS | **definir en `.env`** (no hardcodear) |
| Perfil TR-069 Huawei | resolver por sondeo (`display ont tr069-server-profile all`), no hardcodear |

## 2. Matriz OLT × ONT probada (SmartOLT)

| OLT | Vendor/Modelo | ONTs probadas | Data VLAN | Observaciones |
|---|---|---|---|---|
| ZTE C600 | ZTE | F670L, EG8141A5, EG8041X6-10, IC405WSG | 700 | receta ZTE canónica |
| ZTE C620 | ZTE | EG8041X6-10, EG8141A5, F670L | 700 | receta ZTE canónica |
| OLTHUAWEI | Huawei MA5608T R013 | EG8041X6-10, HG8546M, EG8141A5, IC405WSG | 200 | `ont-lineprofile-id 7` fijo |
| VILLA DOLORES2 | Huawei MA5800-X2 R019 | EG8021V5, HG8546M, EG8041X6-10, EG8141A5 | 120 | `ont-lineprofile-id 8` (y 10 para ZTE) |
| VILLA DOLORES2 × ZTE F670L | Huawei × ZTE | F670L | 120 | **combinación históricamente problemática**, SmartOLT la resolvió con `lineprofile 10` + `srvprofile 12` |
| OLT San José | Huawei MA5608T R015 (chipeada multimarca) | pendiente de logs | pendiente | se comporta como Villa Dolores2 (multimarca) |

## 3. Receta ZTE canónica (C600/C620)

Secuencia exacta (placeholders `{slot}/{port}/{id}/{sn}/{type}`):

```text
interface gpon_olt-{slot}/{port}
  onu {id} type {type} sn {sn}
$
interface gpon_onu-{slot}/{port}:{id}
  name ********
  description ********
  vport-mode manual
  tcont 1 profile SMARTOLT_DEFAULT_TCONT_GPON
  tcont 2 profile SMARTOLT-VOIPMNG-10M
  gemport 1 name internet tcont 1
  gemport 2 name mgmtvoip tcont 2
  vport 1 map-type vlan
  vport-map 1 1 vlan 700
  vport-map 1 2 vlan 150
$
pon-onu-mng gpon_onu-{slot}/{port}:{id}
  service vlan700 gemport 1 vlan 700
  service vlan150 gemport 2 vlan 150
  veip 1 port 1232 ipv4 host 2
  wan-ip 2 ipv4 mode dhcp vlan-profile SMARTOLT_VLAN_150 host 2
  wan 2 service tr069
  tr069-mgmt 1 state unlock acs http://138.59.172.24:7547 validate basic username ******** password *** tag pri 2 vlan 150
$
interface vport-{slot}/{port}.{id}:1
  service-port 1 user-vlan 700 vlan 700 ingress 300Mbps egress 300Mbps
  service-port 2 user-vlan 150 vlan 150 ingress SMARTOLT-VOIPMNG-10M egress SMARTOLT-VOIPMNG-10M
$
```

## 4. Receta Huawei canónica

### 4.1 OLTHUAWEI (MA5608T R013) — data VLAN 200

```text
interface gpon 0/{slot}
  ont add {port} {id} sn-auth "{sn}" omci ont-lineprofile-id 7 ont-srvprofile-id {srv} desc "{pppoe}"
  ont ipconfig {port} {id} dhcp vlan 150 priority 2
  ont tr069-server-config {port} {id} profile-id 3
quit
service-port {sp} vlan 200 gpon 0/{slot}/{port} ont {id} gemport 1 multi-service user-vlan 200 tag-transform translate inbound traffic-table index 300 outbound traffic-table index 300
service-port {sp2} vlan 150 gpon 0/{slot}/{port} ont {id} gemport 2 multi-service user-vlan 150 tag-transform translate inbound traffic-table index 7 outbound traffic-table index 7
```

`ont-srvprofile-id` por ONT (OLTHUAWEI, lineprofile 7 fijo):
- EG8041X6-10 → 25
- HG8546M → 1
- EG8141A5 → 4
- IC405WSG → 11

### 4.2 VILLA DOLORES2 (MA5800-X2 R019) — data VLAN 120

```text
interface gpon 0/{slot}
  ont add {port} {id} sn-auth "{sn}" omci ont-lineprofile-id {line} ont-srvprofile-id {srv} desc "{pppoe}"
  ont ipconfig {port} {id} dhcp vlan 150 priority 2
  ont tr069-server-config {port} {id} profile-id 3
quit
service-port {sp} vlan 120 gpon 0/{slot}/{port} ont {id} gemport 1 multi-service user-vlan 120 tag-transform translate inbound traffic-table index {in} outbound traffic-table index {out}
service-port {sp2} vlan 150 gpon 0/{slot}/{port} ont {id} gemport 2 multi-service user-vlan 150 tag-transform translate inbound traffic-table index 7 outbound traffic-table index 7
```

Pares `(line, srv)` por ONT (Villa Dolores2):
- EG8021V5 → (8, 22)
- ZTE F670L → (10, 12)  ← combo problemático resuelto
- HG8546M → (8, 3)
- EG8041X6-10 → (8, 28)
- EG8141A5 → (8, 1)

## 5. Herramienta propia — comandos por flujo

### 5.1 Inyección Huawei (modo ROUTER)

```text
interface gpon 1/{slot}
ont add {port} {id} sn-auth {sn} omci ont-lineprofile-id {line} ont-srvprofile-id {srv} desc "{pppoe}"
quit
service-port vlan 700 gpon 1/{slot}/{port} ont {id} gemport 1 multi-service user-vlan 700 rx-cttr 6 tx-cttr 6
```

### 5.2 Inyección Huawei (modo BRIDGE)

```text
interface gpon 1/{slot}
ont add {port} {id} sn-auth {sn} omci ont-lineprofile-id 20 ont-srvprofile-id 20 desc "{pppoe}"
ont port native-vlan {port} {id} eth 1 vlan 700
quit
service-port vlan 700 gpon 1/{slot}/{port} ont {id} gemport 1 multi-service user-vlan 700 rx-cttr 6 tx-cttr 6
```

Perfiles por modelo (herramienta, inyección Huawei):
- EG8021V5 → (line 1, srv 2)
- EG8141A5 → (line 1, srv 1)
- HG8245H → (line 1, srv 4)
- Fallback → (line 6, srv 3) `Generic_1_V700`

### 5.3 Flujo ZTE (herramienta)

```text
pon-onu-mng gpon_onu-1/{slot}/{port}:{id}
  service 1 gemport 1 vlan 150
  wan-ip 1 ipv4 ping-response enable traceroute-response enable
  security-mgmt 1 state enable mode forward ingress-type iphost 1 protocol web
quit
```

## 6. Hechos operativos para el probe/automación

- **Conexión**: Netmiko `device_type: "huawei"` para Huawei; SSH puerto 22. La herramienta reconecta cada **200 ONUs** (delay 2s, 3 reintentos, backoff 5s).
- **Paginación**: consumir markers `---- More`, `Press 'Q'`, `Press to continue` enviando espacio; hasta 200 páginas.
- **OLT ocupada**: reintentar hasta 10 veces con delay 200s si aparece `Failure: System is busy`, `It will take several minutes to...`, `The percentage of saved data on...`.
- **Prefiltrado masivo TR-069** (Huawei): `display ont tr069-server-profile all` + `display ont tr069-server-profile bound-info profile-id {id}` (parsear F/S/P + rangos de ONU). ZTE no soporta este prefiltrado (fallback individual).
- **Indicador de TR-069 ya configurado**: service-port en VLAN 150 (Huawei).
- **ACS**: `http://138.59.172.24:7547`.

## 7. Mapeo a `olt_provisioning_profiles`

Cada fila de la matriz se carga con `status=tested` (probadas por SmartOLT en producción):

```text
(olt_vendor, olt_model, ont_vendor, ont_model) → omci_template + tr069_supported
```

- ZTE C600/C620 + {ZTE F670L, Huawei EG8141A5, EG8041X6-10, IC405WSG} → `tested`, receta §3.
- Huawei MA5608T R013 + {Huawei EG8041X6-10, HG8546M, EG8141A5, IC405WSG} → `tested`, receta §4.1.
- Huawei MA5800-X2 R019 + {Huawei EG8021V5, HG8546M, EG8041X6-10, EG8141A5} → `tested`, receta §4.2.
- Huawei MA5800-X2 R019 + ZTE F670L → `tested`, receta §4.2 con (10, 12).
- TP-Link / sin OMCI TR-069 → `tr069_supported=false` (requiere visita).

## 8. Pendientes para las pruebas

1. OLT San José (Huawei MA5608T R015 chipeada): faltan logs por suscripción vencida; asumir comportamiento multimarca como Villa Dolores2 y validar con probe.
2. Confirmar en OLT los perfiles `line/srv` reales con `display gpon onu-lineprofile all` y `display gpon onu-srvprofile all`.
3. Confirmar data VLAN por OLT (ZTE 700, OLTHUAWEI 200, VillaDolores2 120) y VLAN de gestión 150.
4. Empezar con `dry-run` del probe antes de aplicar comandos reales.

## 9. Sondeo dinámico previo (discovery) por OLT

Antes de ejecutar cualquier comando de provisión, **siempre** se hace un sondeo
de la estructura real de la OLT, para armar los comandos con precisión y no
romper nada ante cambios de configuración:

**Huawei (SSH):**
```text
display version
display gpon onu-lineprofile all
display gpon onu-srvprofile all
display ont tr069-server-profile all
display traffic table ip
display vlan
display service-port all
```

**ZTE (SSH):**
```text
show version
show gpon profile tcont
show gpon onu profile
show running-config
```

Con eso se resuelven en runtime:
- `line_profile_id` / `srv_profile_id` por modelo de ONT (mapeo en `.env` + sondeo).
- `tr069_profile_id` (Huawei) por nombre de perfil.
- `data_vlan` y `mgmt_vlan` por OLT.
- `traffic_table` (índice o nombre) existentes.

El mapeo de credenciales, IPs, vendor, modelo y **modo OMCI** de cada OLT vive
en `.env` (datos sensibles), no en código ni en la base.

## 10. Modo OMCI: vendor vs multivendor

**Aclaración importante:** `omci_mode` es una **abstracción de configuración por
OLT**, no una función/commando específico "multivendor". No existe un toggle
único; es una **capacidad** que depende del equipo:

- **ZTE**: soporte multi-vendor nativo (el log de SmartOLT muestra ZTE C600/C620
  provisionando ONTs Huawei).
- **Huawei**: solo con firmware "chipeada" reconoce otros vendors (San José y
  Villa Dolores2; el log muestra Villa Dolores2 provisionando ZTE F670L). La
  Huawei no chipeada (OLTHUAWEI) solo aparece con ONTs Huawei.

Cada OLT declara su `omci_mode` en `.env` (debe **confirmarse por OLT**, no se
autodetecta):

- `vendor`: solo reconoce ONTs de su propio vendor.
- `multivendor`: acepta ONTs de otros vendors (chipiada / nativa).

Criterio de aplicación:
- Combinación cross-vendor + `omci_mode=multivendor` → se usa el perfil/receta
  correspondiente (§3/§4).
- Combinación cross-vendor + `omci_mode=vendor` → **no se intenta OMCI**: se
  marca `unsupported` (requiere visita).
- El sondeo no modifica el `omci_mode`; solo lo lee de `.env` y lo aplica como
  criterio lógico en la construcción de comandos.

## 11. Mecanismo multivendor confirmado (research Gemini)

Fuente: [`Gestión OMCI Huawei ZTE TR069.md`](reference/olt-omci/Gestión OMCI Huawei ZTE TR069.md:1).
Confirma que **sí existe** el "toggle" multivendor, y cuáles son los comandos:

**Huawei (MA5600T / MA5800)** — forzar OMCI Base (no XML propietario):
```text
gpon ont home-gateway config-method omci
```

**Huawei firmware V100R020+** — relajar seguridad para ONTs de terceros
(evita el estado "Failed"):
```text
xpon ont-interoperability-mode gpon vendor [ID_VENDOR] itu-t g984
```

**Huawei — perfil y aplicación TR-069:**
```text
ont tr069-server-profile add profile-id 1 profile-name "ACS-Profile" url "http://acs.isp.com:7547" user "admin" "password" auth-realm "auth"
ont tr069-server-config pon 0 all profile-id 1
```

**ZTE (C300/C320/C600)** — nativo (sin toggle), con inyección explícita:
```text
tr069-mgmt 1 state unlock
tr069-mgmt 1 acs [URL_ACS] validate basic username admin password [PASS]
tr069-mgmt 1 tag pri 5 vlan [VLAN_GESTION]
security-mgmt 99 state enable ingress-type lan protocol tr069
```

**Fallback**: DHCP Option 43 (si la ONT no acepta las MEs TR-069).

**Topología crítica**: VLAN de gestión dedicada **sin NAT** entre el ACS y las
ONTs (si el ACS ve todas las ONTs detrás de una IP nateada, falla el
Connection Request).
