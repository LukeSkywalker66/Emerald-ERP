 # PROTOCOLO DE EXTRACCIÓN SNMP SEGURA: ZTE C600 (Serie TITAN)

## 1. EL PROBLEMA: RIESGO DE DENEGACIÓN DE SERVICIO (DoS)
Realizar un `snmpwalk` completo sobre el árbol MIB de una OLT ZTE C600 provoca un pico de CPU en el plano de control. Esto se debe a que la OLT genera métricas ópticas en tiempo real vía OMCI para miles de ONUs simultáneamente. Si el polling es agresivo, la OLT descarta peticiones SNMP (generando *timeouts*) o, en el peor de los casos, reinicia procesos críticos (GPON agent).

**Regla Cero:** NUNCA ejecutar `snmpwalk` sobre los OIDs raíz de interfaces o métricas GPON.

## 2. ARQUITECTURA DE SOLUCIÓN: "INDEX MAPPING" (CACHÉ + GET)
Para extraer información sin afectar el rendimiento de la OLT, el agente debe implementar un patrón de **Descubrimiento Asíncrono + Consulta Directa**:

1. **Fase de Mapeo (Background - Baja Frecuencia):**
   - Ejecutar `snmpbulkwalk` **exclusivamente** sobre la tabla de Serial Numbers (SN).
   - Extraer el `IfIndex` (Índice SNMP dinámico) que la OLT asigna a cada ONU.
   - Almacenar en una base de datos local la relación: `SN <-> IfIndex`.
   - *Frecuencia recomendada:* Cada 1 a 4 horas, o gatillado por un evento de provisión.

2. **Fase de Monitoreo (Tiempo Real - Alta Frecuencia):**
   - Cuando se requiere la señal óptica de un cliente, el sistema busca el `IfIndex` en la base de datos local.
   - Se ejecuta un `snmpget` (una sola solicitud O(1)) concatenando el OID base de la métrica óptica con el `IfIndex`.
   - *Carga en la OLT:* Insignificante (sub-milisegundo).

## 3. MAPA DE OIDS ESTRATÉGICOS (ZTE ZXAN-PON-MIB)
Estos OIDs pertenecen a la estructura estándar de ZTE para aprovisionamiento GPON/XG-PON. 

| Métrica | OID Base | Tipo de Operación Permitida |
| :--- | :--- | :--- |
| **ONU Serial Number** | `.1.3.6.1.4.1.3902.1015.1010.5.2.1.2` | `snmpbulkwalk` (Solo para mapeo) |
| **ONU Status** | `.1.3.6.1.4.1.3902.1015.1010.5.2.1.5` | `snmpget` (Usando IfIndex) |
| **OLT Rx Power** | `.1.3.6.1.4.1.3902.1015.1010.11.2.1.1` | `snmpget` (Usando IfIndex) |
| **ONU Rx Power** | `.1.3.6.1.4.1.3902.1015.1010.11.2.1.2` | `snmpget` (Usando IfIndex) |
| **ONU Tx Power** | `.1.3.6.1.4.1.3902.1015.1010.11.2.1.3` | `snmpget` (Usando IfIndex) |

*Nota de Parseo:* Los valores de potencia óptica retornados son enteros (Integer32). Deben dividirse por un factor constante (generalmente `1000` o `100`, dependiendo de la versión de ZXROS) para obtener el valor real en `dBm`. Ejemplo: `-23145` = `-23.145 dBm`.

## 4. TÉCNICAS DE EXPLORACIÓN SEGURA (CÓMO BUSCAR NUEVOS OIDS)
Si el agente necesita descubrir nuevos parámetros (ej. estado de los puertos ethernet de la ONU, alarmas, tráfico), debe seguir este protocolo de laboratorio:

1. **Uso de `snmpgetnext` en lugar de `snmpwalk`:**
   Para explorar una rama desconocida, usa comandos iterativos controlados (`snmpgetnext`) con pausas (`sleep`) entre ejecuciones. Esto evita inundar la cola del agente SNMP de la OLT.

2. **Acotar la búsqueda a un solo IfIndex conocido:**
   Si conoces el `IfIndex` de una ONU de prueba (ej. `268501249`), no busques la métrica globalmente. Haz un grep en el MIB dump o prueba OIDs agregando siempre ese índice específico al final para aislar el hallazgo.

3. **Herramientas de CLI recomendadas para el agente:**
   Para realizar el volcado de la tabla de SN de forma eficiente:
   ```bash
   snmpbulkwalk -v2c -c <comunidad> -Cr50 <ip_olt> .1.3.6.1.4.1.3902.1015.1010.5.2.1.2
   ```
   *(El parámetro `-Cr50` fuerza la lectura de 50 OIDs por PDU, reduciendo la cantidad de paquetes en la red y optimizando la CPU).*

## 5. EJEMPLO DE FLUJO LÓGICO PARA EL AGENTE
```python
# 1. Obtener IfIndex desde Caché/DB basado en el SN proporcionado
sn = "ZTEG12345678"
ifindex = db.get_ifindex_by_sn(sn) # Ejemplo de retorno: 268501249

# 2. Construir OID exacto
base_onu_rx_oid = ".1.3.6.1.4.1.3902.1015.1010.11.2.1.2"
target_oid = f"{base_onu_rx_oid}.{ifindex}"

# 3. Ejecutar consulta O(1)
raw_value = execute_snmp_get(target_oid)

# 4. Procesar dato y manejar excepciones (ej. ONU Offline)
if raw_value == "No Such Instance currently exists at this OID":
    return "ONU Offline o en Dying Gasp"
else:
    return float(raw_value) / 1000.0 # Ajustar factor según firmware
```