# Plan — Óptica de ONTs BRIDGE en OLTs TP-Link (TX-6610)

Fecha: dic-2026 · Estado: pendiente de decisión (firmware vs PPPoE IA)

## 1. Contexto y problema

En las OLTs TP-Link DS-P7001-08 (firmware actual), las ONTs **BRIDGE** (modelo
`TX-6610`) no pueden resolverse a nivel óptico desde la CLI por tres limitaciones
confirmadas en campo:

1. **`show mac address-table` solo da puerto PON** (no granularidad ONU), y además
   tiene un bug: `show mac address-table interface gpon 1/0/X` termina en `<cr>` sin
   filtro por ONT y mezcla la interfaz `Te1/0/X`.
2. **Hay varias TX-6610 por puerto PON**, así que `MAC → puerto PON` no alcanza para
   saber cuál ONU es el cliente.
3. Para una BRIDGE, la **MAC aprendida en la VLAN es la del router del cliente** (ej.
   Huawei AX1 `C4:16:88:...`), NO la de la ONT; y `show ont wan` devuelve vacío, así
   que no hay correlación `MAC → serial` como en las ROUTER.

Resultado: `show ont optical-info 1/0/{pon} {onu}` (el único comando con RX/TX/VCC/
BIAS/TEMP) requiere el `(pon, onu)` exacto, que no podemos derivar para una BRIDGE.
Por eso hoy **los operadores no ven óptica para clientes TP-Link en BRIDGE**.

## 2. Qué SÍ funciona (base ya implementada)

- **ROUTER TP-Link (XN020-G3/G3v, XC220-G3/G3v)**: correlación determinística
  `MAC ↔ serial` verificada 228/228. El serial `TPLG-XXXXXXXX` son los últimos 4 bytes
  de la MAC base de la ONT, y la MAC WAN aprendida en la VLAN es `base + offset`
  (offset 0..7) en el último byte. Código: [`_harvest_tplink_by_mac()`](backend/src/olt/ont_harvest.py:110),
  [`read_mac_and_ont_inventory()`](backend/src/olt/tplink_cli.py:516).
- **`show ont version`** expone el **modelo** (`EQUIP ID`): `TX-6610` / `XN020-G3` /
  `XC220-G3` / etc. Es la fuente de verdad para clasificar bridge vs router.
- **Huawei** (`display ont info <frame> all` + `scroll`) y **ZTE** (`show gpon onu
  baseinfo`) con óptica/estado vía sus respectivos lectores.

## 3. Vías de solución

### Vía A — Upgrade de firmware (evaluación en banco)

Objetivo: verificar si un firmware más nuevo expone **FDB / MAC aprendida con
granularidad por ONU** (u otro comando `show ont ...` que permita `MAC → (pon, onu)`).

Procedimiento de banco (hardware idéntico en laboratorio):
1. Registrar versión actual de firmware (`show system-info`) de la OLT productiva y de
   la de laboratorio.
2. Flashear el firmware candidato en el equipo de laboratorio.
3. Relevar el árbol CLI completo (`show ont ?`, `show mac address-table ?`,
   `show ?`, `interface gpon 1/0/X ?`) y buscar:
   - una tabla FDB con columna ONU-ID;
   - `show mac address-table` con parámetro `ont <id>` o similar;
   - cualquier `show ont ...` que devuelva MAC aprendida por ONU.
4. Verificar `show ont optical-info 1/0/{pon} {onu}` para una TX-6610 bridge en banco:
   ¿reporta RX/TX o sigue en `-`?
5. Si el firmware resuelve `MAC → ONU`: replicar el flasheo en la productiva o
   **swap por el equipo de banco ya configurado y probado** (rollback simple).

Riesgo: flashear una OLT productiva. Mitigación: equipo gemelo en banco + swap.

### Vía B — PPPoE Intermediate Agent (Circuit-ID / TR-101)

Objetivo: que la OLT inserte el **ONU-ID (PON/ONU/SN)** en cada sesión PPPoE, de modo
que el MikroTik/RADIUS reciba la ubicación exacta de la ONT aunque esté en bridge.

- Comando esperado en TP-Link (a confirmar en el CLI de banco): habilitar `pppoe-ia`
  / "PPPoE Intermediate Agent" con formato de Circuit-ID que incluya PON-ID + ONU-ID
  (+ SN). En firmwares DeltaStream suele ser algo como
  `pppoe-ia enable` + formato `{pon}/{onu}`.
- Si la VLAN 300 transportara DHCP en algún servicio: `dhcp option 82` con formato
  PON/ONU/SN (análogo).
- Consumo del dato: el MikroTik PPPoE server (o RADIUS) expone
  `Agent-Circuit-Id` / `Calling-Station-Id` por sesión. Con eso se arma el join
  `pppoe → (pon, onu)` → `show ont optical-info`.
- Riesgo: es un cambio de config en la OLT productiva (el usuario prefiere evitarlo
  por ahora). Se prueba primero en banco.

### Vía C — WebUI / SNMP (chequeo descartable)

- La WebUI muestra el modelo por ONU pero **no** muestra MAC con granularidad por ONU
  (verificado por el usuario).
- SNMP enterprise `1.3.6.1.4.1.11863` (agente v2c, community `emerald_ro`, puerto
  `12161`) **no** expone tabla de ONUs con serial/MAC (verificado en sesiones previas).
- Conclusión: no es una vía viable hoy.

## 4. Impacto y alcance

- Afecta únicamente a clientes **TP-Link en BRIDGE (TX-6610)**.
- Los clientes ROUTER (mayoría) y las OLTs Huawei/ZTE ya tienen óptica operativa.
- Caso de referencia: `agroindustrial1` (router cliente Huawei AX1 detrás de TX-6610,
  MAC `C4:16:88:B3:92:0E`).

## 5. Decisión pendiente

1. Hacer la prueba de firmware en banco (Vía A) y confirmar si expone `MAC → ONU`.
2. En paralelo, scoutear el comando de PPPoE IA en el equipo de banco (Vía B) como
   alternativa sin cambio de firmware.
3. Según resultado: actualizar este plan con el camino elegido y, si aplica, agregar
   el lector óptico BRIDGE correspondiente en el código.
