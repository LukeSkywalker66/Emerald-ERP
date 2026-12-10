# ESPECIFICACIÓN TÉCNICA DE CONTEXTO: GENIEACS REST API (NBI)

- **Base URL por defecto:** `http://localhost:7557`
- **Content-Type:** `application/json`

---

## 1. RECURSO: DISPOSITIVOS (`/devices`)
- **GET `/devices/`:** Consulta o lista dispositivos usando parámetros como `query` (filtros MongoDB URL-Encoded) y `projection` (opcional). Devuelve un array JSON con información detallada e identificación del CPE.
- **DELETE `/devices/<device_id>`:** Elimina el registro de un CPE de la base de datos del ACS.

---

## 2. RECURSO: GESTIÓN DE ETIQUETAS (`/tags`)
- **POST / DELETE `/devices/<device_id>/tags/<tag_name>`:** Permite añadir o eliminar etiquetas específicas asociadas a un dispositivo de forma directa.

---

## 3. RECURSO: TAREAS (`/tasks`)
Las tareas se encolan para enviarse al dispositivo mediante TR-069. Soporta operaciones como encolar con `connection_request`, listar la cola global con `GET /tasks` o cancelar tareas individuales con `DELETE /tasks/<task_id>`.
Tipos de tareas soportados en el payload de entrada (`name`):
- `reboot`: Reinicia el dispositivo.
- `factoryReset`: Restablece los valores de fábrica.
- `setParameterValues`: Modifica parámetros del CPE enviando un array de tuplas `[Nombre_Parámetro, Valor, Tipo_Dato_XML]`.
- `getParameterValues`: Lee valores de parámetros específicos en tiempo real.
- `download`: Actualiza firmware o descarga archivos especificando el nombre del archivo.

---

## 4. RECURSO: ARCHIVOS (`/files`)
Administra el almacenamiento de firmwares y archivos de configuración en `genieacs-fs`.
- **PUT `/files/<file_name>`:** Permite subir binarios usando headers requeridos como `File-Type`.
- **DELETE `/files/<file_name>`:** Elimina un archivo existente.

---

## 5. RECURSO: PRESETS (`/presets`)
- **PUT `/presets/<preset_name>`:** Define reglas condicionales automáticas basadas en eventos del CPE (como precondiciones y configuraciones de aprovisionamiento).
