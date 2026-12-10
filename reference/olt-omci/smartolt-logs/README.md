# smartolt-logs — referencia de comandos OMCI ejecutados por SmartOLT

> Material de referencia. No se importa ni ejecuta en la app.
> Sirve para derivar filas `tested` de la tabla `olt_provisioning_profiles`
> (matriz OLT × ONT).

## Qué volcar acá

Exportá de SmartOLT los **logs de comandos OMCI ejecutados por cada ONT**.
Idealmente una exportación por ONT o un archivo consolidado con estos datos:

| Campo | Ejemplo | Notas |
|---|---|---|
| `olt_vendor` | Huawei / ZTE | vendor de la OLT |
| `olt_model` | MA5800 / C320 | modelo de OLT (si está) |
| `ont_vendor` | Huawei / ZTE / TP-Link | vendor de la ONT |
| `ont_model` | HG8310 / F601 / XZ000 | modelo de ONT |
| `serial_number` | 48575443... | SN de la ONT |
| `commands` | `ont tr069-config ...` | lista de comandos ejecutados, en orden |
| `resultado` | ok / error | si funcionó en producción |

## Formatos sugeridos

- **JSON** (preferido): un array de objetos con los campos de arriba.
- **CSV**: una fila por comando (repetir los campos de identificación de la ONT).
- **Texto crudo**: si es la salida tal cual del log, agregá una nota indicando a
  qué OLT/ONT corresponde cada bloque.

## Cómo se usa

1. Volcá los archivos en esta carpeta (`smartolt-logs/`).
2. Anotá en este README qué combinaciones OLT×ONT cubren los archivos.
3. Esas combinaciones se cargan como perfiles `tested` en
   `olt_provisioning_profiles` (ya que son comandos que SmartOLT demuestra
   funcionando en producción).

## Estado

- Pendiente de agregar las exportaciones.
