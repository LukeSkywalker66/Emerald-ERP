# Guía — Acceso SNMP a OLTs para diagnóstico de ONTs

> Objetivo: habilitar SNMP (lectura/monitoreo) en las OLTs Huawei y ZTE para
> consultar datos de ONTs (potencia óptica, estado, VLANs/service-ports,
> eventos dying gasp, contadores) sin pasar por SmartOLT.
> La escritura/OMCI sigue por SSH/CLI (ver [`EXTRACCION_PERFILES_OMCI.md`](reference/olt-omci/EXTRACCION_PERFILES_OMCI.md:1)).

## 1. Principio

- **SNMP = lectura/polling** (óptica, estado, contadores, service-ports). Liviano en hardware y software.
- **SSH/CLI = escritura/OMCI** y descubrimiento de perfiles. Determinista.
- Los **OIDs exactos dependen del vendor y firmware**; esta guía da la habilitación y el procedimiento para relevarlos con `snmpwalk`, no OIDs hardcodeados.

## 2. Habilitación por vendor

### 2.1 Huawei (MA5608T / MA5800)

> ⚠️ **Versión SNMP = global en Huawei.** `snmp-agent sys-info version` reemplaza
> las versiones habilitadas de TODO el agente (no es por comunidad). Si SmartOLT
> ya funciona, primero `display snmp-agent sys-info version` y **NO cambies la
> versión**: solo agregá la community nueva. Si tenés que habilitar v2c, enumerá
> TODAS las versiones en uso (ej. `v1 v2c v3`) para no romper SmartOLT.

```text
# 1) Verificar versiones actuales (no modificar si v2c ya está habilitado)
display snmp-agent sys-info version

# 2) (SOLO si falta v2c) habilitar conservando las versiones existentes
snmp-agent sys-info version v1 v2c v3

# 3) Agregar UNA community NUEVA de solo lectura (no toca las de SmartOLT).
# ⚠️ La sintaxis de entrada al modo config DIFIERE según el firmware:
#   • MA5800 (V100R018/019) — CLI tipo Cisco: user view `Huawei>` → `enable` → `config`.
#   • MA5608T (V800R013)    — VRP clásico: user view `<Huawei>` → `system-view`.
#   La community debe tener 8-32 caracteres (STRING<8-32>).
#   `cipher` es OPCIONAL (almacenamiento cifrado); la forma en claro alcanza.

# MA5800 V100R018/019:
enable
config
snmp-agent community read <COMMUNITY>
return

# MA5608T V800R013:
system-view
snmp-agent community read <COMMUNITY>
return

# 4) Restringir QUIÉN puede consultar.
# ⚠️ En MA5608T el comando `snmp-agent community read` NO acepta `acl` (solo
# `mib-view`). No hay ACL por-community en este firmware.
# Opciones:
#   a) RECOMENDADO → filtrar por red/firewall: SNMP 161 solo desde la red de
#      gestión/backend, nunca desde internet.
#   b) Si existe `snmp-agent acl <acl>` (chequeá `snmp-agent ?`), es GLOBAL y
#      afecta a TODAS las communities (incluida SmartOLT): usarlo solo si
#      whitelisteás también las IPs del poller de SmartOLT.
```

MIBs a relevar (namespaces estándar Huawei):
- `HUAWEI-GPON-ONU-MIB` (potencia Rx/Tx por ONU, estado, uptime).
- `HUAWEI-GPON-OLT-MIB` (ONU por frame/slot/port, serial, status).
- `HUAWEI-XPON-MIB` / `HUAWEI-PON-MIB` (según firmware).
- Standard `IF-MIB`, `ENTITY-MIB`.

Comandos de relevamiento:
```bash
snmpwalk -v2c -c <COMMUNITY> <IP_OLT> 1.3.6.1.4.1.2011.6.128   # HUAWEI-GPON
snmpwalk -v2c -c <COMMUNITY> <IP_OLT> 1.3.6.1.4.1.2011.6
```

### 2.2 ZTE (C300 / C320 / C600)

> ⚠️ `snmp-server ...` es comando de **modo config**: tras el login quedás en
> modo enable (`ZXAN#`), así que hay que entrar con `configure terminal` y salir
> con `end`. La community SIEMPRE requiere la cláusula `view <VIEW>`; sin ella el
> CLI devuelve `%Error 140303: Invalid input detected at '^' marker`. El view por
> defecto presente en C600 es `allview` (verificá con
> `show running-config | include snmp-server community`; `show snmp-server` NO
> existe en ZXAN).

```text
configure terminal
snmp-server community <COMMUNITY> view allview ro
end
# persistir (opcional): graba TODO el running-config, ver §7
write
```

> Nota: ZTE muestra la community **cifrada** en `show running-config`; la
> verificación real de lectura es
> `snmpget -v2c -c <COMMUNITY> <IP_OLT> .1.3.6.1.2.1.1.1.0`.

MIBs a relevar (namespaces ZTE):
- `ZXGPON-ONU-MIB` / `ZXGPON-OLT-MIB`.
- `ZXON-ONT-MIB` (potencia óptica, estado de ONU).
- Standard `IF-MIB`, `ENTITY-MIB`.

Comandos de relevamiento:
```bash
snmpwalk -v2c -c <COMMUNITY> <IP_OLT> 1.3.6.1.4.1.3902   # ZTE enterprise
snmpwalk -v2c -c <COMMUNITY> <IP_OLT> 1.3.6.1.4.1.3902.3
```

### 2.3 TP-Link (DS-P7001-04/08 y similares)

> El **agente SNMP SÍ funciona** (SNMPv2c, community read-only), pero **NO expone
> MIB de GPON/ONU**: no hay serial de ONT ni MAC por ONU (verificado con `snmpwalk`
> sobre el árbol enterprise). Por eso el estado por ONU se lee **por CLI**
> (telnet/SSH, tipo BDCOM).

**Acceso SNMP (verificado en campo, DS-P7001-08):**
- Versión: `2c` · community: `emerald_ro` (read-only) · puerto externo NAT: `12161`.
- Enterprise OID: `1.3.6.1.4.1.11863` (TP-LINK), subárbol activo `.11863.6`.

**Lo que SÍ expone la MIB (árbol `.11863.6`):**
- `.6.1.1` — info de sistema (descr, name, hw/sw version, MAC de la OLT, serial del chasis).
- `.6.10` — tabla MAC/FDB (indexada por VLAN+MAC; valor = MAC). Misma granularidad que
  el CLI `show mac address-table`: **sin ID de ONU**.
- `.6.22 / .6.25 / .6.35 / .6.43` — stats de puertos (XGE/GE/PON `1/0/1..8`).
- `.6.82` — sesiones (console/telnet/ssh/http).

**Lo que NO expone:** tabla de ONU con serial/modelo/MAC por ONT. El serial y el estado
por ONU solo salen por CLI (`show ont info gpon`, `show running-config`).

Comandos read-only usados por el lector ([`tplink_cli.py`](backend/src/olt/tplink_cli.py:1)):

```text
enable
terminal length 0
show running-config                     # mapa serial → (pon, onu)
show ont wan 1/0/{pon} {onu}            # usuario PPPoE + modo (ROUTER/BRIDGE)
show ont optical-info 1/0/{pon} {onu}   # potencia óptica / temperatura (best-effort)
```

Requisitos de acceso: telnet (o SSH legacy: KEX `diffie-hellman-group1-sha1`,
host key `ssh-rsa`), usuario `admin`; puertos no estándar según despliegue
(ej. telnet `2123`, SSH `2122`).

## 3. Datos a relevar con snmpwalk (checklist)

Para cada vendor/modelo, mapear los OIDs de:
1. **Potencia óptica** por ONU: Rx power (dBm), Tx power (dBm).
2. **Estado de ONU**: online/offline, power-loss, dying gasp, last status change.
3. **Service-ports / VLANs**: puerto, VLAN, gemport.
4. **Serial / modelo** de la ONT.
5. **Uptime** de la ONT.
6. **Contadores de tráfico** por PON/ONU (opcional).

El resultado de cada relevamiento se registra en la tabla `cpe_parameter_profiles`
(perfil SNMP por vendor/modelo) para que el [`snmp_driver.py`](backend/src/olt/snmp_driver.py:1)
lea de forma data-driven, sin OIDs en código.

### 3.1 Cómo relevar y registrar el mapeo (procedimiento)

1. **Enumerar el árbol del vendor** (desde el contenedor backend):

   ```bash
   # Huawei (MA5608T/MA5800)
   docker compose -f docker-compose.dev.yml exec backend \
     snmpwalk -v2c -c emerald_ro <IP_OLT> -Ob 1.3.6.1.4.1.2011.6
   # ZTE (C300/C320/C600)
   docker compose -f docker-compose.dev.yml exec backend \
     snmpwalk -v2c -c emerald_ro <IP_OLT> -Ob 1.3.6.1.4.1.3902
   ```

   Filtrá por lo que buscás:

   ```bash
   snmpwalk ... | grep -iE "power|status|serial|onu|vlan|port"
   ```

2. **Identificar las tablas indexadas**: las ONUs viven en tablas indexadas por
   `frame/slot/port/onu-id`. El OID de cada instancia termina en esos índices;
   el driver camina la tabla y correlaciona cada fila con su ONU por serial.

3. **Registrar el mapeo** (data-driven, en `cpe_parameter_profiles.params`):

   ```json
   {
     "vendor": "huawei",
     "model": "MA5608T",
     "oids": {
       "onu_rx_power_dbm": {"oid": "1.3.6.1.4.1.2011.6.128.1.1.2.1.4", "unit": "dBm", "scale": 0.01},
       "onu_tx_power_dbm": {"oid": "...", "unit": "dBm", "scale": 0.01},
       "onu_status":        {"oid": "...", "enum": {"1": "online", "2": "offline"}},
       "onu_serial":        {"oid": "..."},
       "onu_uptime":        {"oid": "..."}
     }
   }
   ```

   `scale` convierte el entero crudo a la unidad real (ej. `0.01` para centésimas
   de dBm); `enum` mapea códigos de estado a etiquetas legibles.

4. **Validar**: `snmpget -v2c -c emerald_ro <IP_OLT> <OID>` y contrastar el valor
   y las unidades contra lo que muestra el CLI de la OLT.

## 4. Seguridad

- Usar **SNMPv2c con community + ACL por IP de origen** como mínimo.
- Preferir **SNMPv3** (authPriv) si los equipos lo soportan.
- Nunca exponer SNMP a internet; solo a la IP del backend dentro de la red de gestión.
- El community string se guarda **cifrado (Fernet)** en la tabla `olts`; nunca en
  texto plano, ni en código, ni en el `.env`.

## 5. Dónde se configura hoy (módulo OLTs)

La config SNMP **ya no va en `.env`**: se carga por OLT en el módulo **OLTs**
(`Red y Clientes → OLTs → Nueva OLT`). Campos SNMP del formulario:

- `snmp_version` (default `2c`)
- `snmp_port` (default `161`)
- `snmp_community` (se guarda cifrada con Fernet; nunca se devuelve por API)

Las variables legacy `OLT_SNMP_*` quedan solo como fallback de migración del
driver; la fuente de verdad es la tabla `olts`.

### 5.1 ¿Qué versión de SNMP uso / cómo la verifico?

- **Huawei**: `display snmp-agent sys-info version` (muestra v1/v2c/v3 habilitados).
- **ZTE**: `show running-config | include snmp-server community` (`show snmp-server`
  NO existe en ZXAN).
- **La versión es GLOBAL del agente, no por comunidad.** En v1/v2c la community es
  solo un secreto compartido: se acepta con cualquier versión que el agente tenga
  habilitada. No existe "una versión por comunidad"; Emerald habla v2c contra las
  versiones que el agente tenga habilitadas (las mismas que ya usa SmartOLT).
- ⚠️ **No ejecutes `snmp-agent sys-info version` a ciegas**: reemplaza el conjunto
  de versiones habilitadas. Si SmartOLT ya funciona, verificá y NO lo cambies;
  solo agregá la community nueva (§2.1).
- Si recién se habilita, elegís la versión. Esta guía estandariza **v2c +
  community read-only + ACL por IP**. En el formulario dejá `snmp_version = 2c`,
  salvo que el equipo solo soporte v3 (en ese caso configurá v3 authPriv).

### 5.2 No interferir con SmartOLT

- SmartOLT consulta las OLTs con **su propia community/credencial**. **No la toques.**
- Para Emerald creá una **community NUEVA de solo lectura** (ej. `emerald_ro`) y
  restringila con ACL a la IP del backend. SNMP read-only no modifica nada:
  no toca service-ports, VLANs ni la config que usa SmartOLT.
- En MA5608T **no hay ACL por-community** (`snmp-agent community read` solo acepta
  `mib-view`). El filtrado de origen va por red/firewall; ver §2.1 punto 4.
- Nunca uses una community **read-write** (`read`/`ro` únicamente).

## 6. Estado

- [ ] Habilitar SNMP en Huawei y relevar OIDs con snmpwalk.
- [ ] Habilitar SNMP en ZTE y relevar OIDs con snmpwalk.
- [ ] Cargar perfiles SNMP en `cpe_parameter_profiles`.
- [ ] Implementar lectura en `snmp_driver.py` (data-driven).

## 7. Operación rápida (SSH + pruebas)

### 7.1 Dónde ejecutar `snmpwalk` / `snmpget`

Desde el **contenedor backend** (tiene `net-snmp` instalado):

```bash
docker compose -f docker-compose.dev.yml exec backend \
  snmpwalk -v2c -c emerald_ro <IP_OLT> <OID>

# test básico (sysDescr):
docker compose -f docker-compose.dev.yml exec backend \
  snmpget -v2c -c emerald_ro <IP_OLT> .1.3.6.1.2.1.1.1.0
```

También desde el host si tiene `snmp` instalado. El botón **Probar** del módulo
OLTs ejecuta internamente ese `snmpget` de sysDescr desde el backend.

### 7.2 Borrar un ACL creado por error

```text
undo acl 2000
```

(elimina el ACL y todas sus reglas).

### 7.3 SSH a OLTs viejas (MA5608T / MA5800)

El servidor SSH de estas OLTs es antiguo y exige algoritmos legacy que OpenSSH
moderno deshabilita por defecto. [`ssh_cli.py`](backend/src/olt/ssh_cli.py:1) ya los
soporta (ciphers `aes128-cbc`, MAC `hmac-sha1`, KEX `diffie-hellman-group1-sha1`,
host key `ssh-rsa`) y usa `sshpass` para password-auth (sin exponer el password en
el argv). Equivale a:

```text
ssh -c aes128-cbc -m hmac-sha1 -o KexAlgorithms=+diffie-hellman-group1-sha1 \
    -o HostKeyAlgorithms=+ssh-rsa -o PubkeyAcceptedKeyTypes=+ssh-rsa \
    emerald@<IP_OLT> -p <PUERTO>
```

**Usuario dedicado:** creá un usuario `emerald` en cada OLT (no reutilices
`smartolt`) para separar accesos y auditoría. Cargá ese usuario/password en el
módulo OLTs (`ssh_username`, `ssh_password`).
