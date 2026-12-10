# Plan — Nuevo Beholder (módulo Conexiones)

> Absorbe Beholder como "guía espiritual funcional": nada se pierde, solo se agrega.
> Objetivo: diagnóstico diario carrier-class en Emerald, modular y escalable.

## 1. Inventario funcional Beholder (fuente de verdad, probado y curado)

| Función | Backend | Frontend actual |
|---|---|---|
| Búsqueda inteligente (nombre/dirección/DNI/usuario) | `GET /search` → [`search_clients`](backend/src/services/diagnosis.py:63) | [`SearchBox.tsx`](beholder_frontend/src/components/SearchBox.tsx:1) |
| Diagnóstico base (cliente, domicilio, PPPoE, plan, nodo, mac, last_logged_out) | `GET /diagnosis/{pppoe}` → [`get_diagnosis`](backend/src/db/postgres.py:319) | [`OutputBox.tsx`](beholder_frontend/src/components/OutputBox.tsx:1) |
| Mikrotik en vivo (active, uptime, secret) | [`validar_pppoe`](backend/src/clients/mikrotik.py:115) | OutputBox |
| ONT/ONU SmartOLT (status, señal, vlan) | [`smartolt.py`](backend/src/clients/smartolt.py:1) | OutputBox |
| Tráfico en vivo | `GET /live/{pppoe}` → [`get_live_traffic`](backend/src/services/diagnosis.py:74) | — |
| Telemetría + sesiones Graylog (botón) | [`oraculo.py`](backend/src/routers/oraculo.py:822) `/trafico-pppoe` + `/sesiones` | [`BeholderHistory.tsx`](beholder_frontend/src/components/BeholderHistory.tsx:1) |
| Traducciones de estados (Online, Power fail, LOS, Offline, Critical, Warning, Very good) | — | OutputBox |
| Copiar diagnóstico al portapapeles | — | `CopyButton.tsx` |

## 2. Nuevo Beholder (agregados, nada se elimina)

1. **Info administrativa ISPCube completa**: direcciones, teléfonos, ubicación (misma estética de ubicación de la app). Se consulta de la base nutrida por el nightly sync.
2. **Navegación entre conexiones del mismo cliente**: rail lateral con las demás conexiones seleccionables (ej. Municipalidad de Villa Dolores → sus conexiones).
3. **Mikrotik expandido**: logueado/no, uptime, **ip actual**, **profile**, **tx/rx totales de sesión** (ppp/interfaces).
4. **ONT directo a OLT** (SNMP lectura + SSH CLI), evitando SmartOLT: info óptica, VLAN/service-ports, log de últimas conexiones (dying gasp e históricos), online/offline/power-loss, tiempo online. Antenas Cambium vía SNMP = "próximamente".
5. **TR-069 embebido**: puertos LAN (estado + velocidad negociada), clientes conectados (cable/wifi + banda + RSSI), WiFi.
6. **Botón abajo**: telemetría y sesiones Graylog (igual que BeholderHistory).

## 3. Arquitectura backend (modular)

```
GET /api/v2/connections/{id}/panel         → admin + conexiones hermanas + ONT + TV + tickets (composición)
GET /api/v2/connections/{id}/diagnosis     → Mikrotik expandido (reusa consultar_diagnostico + ppp/interface)
GET /api/v2/connections/{id}/ont           → OLT directa (OltDriver SNMP/SSH) con fallback SmartOLT
GET /api/v2/cpe/connections/{id}           → TR-069 (device + reachability) + LAN/hosts/WiFi (nuevo)
GET /api/v1/oraculo/...                    → telemetría/sesiones (reusar tal cual)
```

- `OltDriver` ya tiene `get_onu_status`/`get_onu_signal`/`list_onus`/`discover`; se completan los drivers SNMP/SSH con las OIDs/CLI por vendor (depende del research en curso).
- TR-069: `cpe_hosts`, `cpe_lan_ports`, `cpe_wifi_status`, `cpe_devices` ya existen; falta el mapping TR-181 data-driven (`cpe_parameter_profiles`) y exponerlo.

## 4. Fases

1. **Paridad Beholder en Emerald**: búsqueda + diagnóstico base + Mikrotik + SmartOLT + telemetría/sesiones + copy, todo dentro del panel. (Nada se pierde.)
2. **Expansión ISPCube**: admin completa + rail de conexiones hermanas.
3. **Mikrotik expandido**: ip/profile/tx-rx de interfaz.
4. **ONT directo a OLT**: SNMP/SSH con fallback SmartOLT (posterior al research de perfiles/OIDs).
5. **TR-069 embebido**: LAN/hosts/WiFi/RSSI.
6. **Antenas Cambium SNMP**: "próximamente".

## 5. Decisiones

- Beholder = guía funcional probada; se traslada su lógica a los módulos Emerald, sin reescribir desde cero.
- Regla de ticket (vigente): consulta libre sin ticket; edición (TR-069/TV) exige ticket y queda en bitácora.
- La consulta base es por **conexión individual**; el rail de conexiones hermanas es navegación, no reemplazo.
- Nightly sync: auditar `clientes.raw_data`, `clientes_telefonos`, `clientes_emails` y agregar columnas si falta algo de ISPCube.
- **Mecanismo multivendor confirmado** (research Gemini, [`Gestión OMCI Huawei ZTE TR069.md`](reference/olt-omci/Gestión OMCI Huawei ZTE TR069.md:1)):
  - Huawei: `gpon ont home-gateway config-method omci` + `xpon ont-interoperability-mode gpon vendor [ID] itu-t g984` (V20+).
  - ZTE: nativo (`tr069-mgmt` + `security-mgmt ... protocol tr069`).
  - Estos comandos globales son la **config base** que SmartOLT aplica por dentro; el sondeo (`discover`) debe detectarlos/verificarlos.

## 6. Sección de tickets (historial + actuales)

El panel incluye, para la conexión:
- Tickets **abiertos/en curso** (click → abre el ticket).
- **Historial** de tickets (reusa `GET /v2/tickets/by-connection/{id}`).

## 7. Edición: modal de selección de ticket

Cualquier edición abre un modal que permite:
1. Seleccionar un **ticket activo** relacionado con la conexión, o
2. **Crear un ticket nuevo** para ese cambio.

Sin ticket seleccionado → solo lectura (no hay edición).

## 8. Acciones permitidas sobre la ONT (TR-069, vía GenieACS)

Todas bajo ticket, registradas en `cpe_operations` + bitácora:

1. SSID (todas las bandas).
2. WLAN password (2.4G / 5G).
3. Habilitar/deshabilitar puertos LAN.
4. Modificar canal y ancho de canal WiFi.
5. Bloquear cliente DHCP por MAC address.
6. Modificar lease time de DHCP.
7. Modificar VLAN de la WAN de Internet.
8. Modificar usuario de la WAN de Internet.
9. Modificar contraseña de la WAN de Internet.
10. Habilitar acceso remoto a la ONT (futuro: backend → red de gestión → web UI como fallback).
11. Reboot del dispositivo.

Mapping de parámetros TR-181 **data-driven** en `cpe_parameter_profiles` (por vendor/modelo).
