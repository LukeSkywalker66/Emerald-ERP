# Plan — Logging y Errores nivel NASA (Observabilidad de fallas)

> Estado: **PROPUESTA — pendiente de implementación** (ver `plans/BACKLOG.md`).
> Objetivo: todo error de producción, backend y frontend, centralizado, correlacionado,
> consultable desde la interfaz y exportable. Sin entrar al server a leer `docker logs`.

## 1. Principios de diseño (qué significa "nivel NASA")

1. **Todo error tiene un `request_id` único** (UUID) y se puede correlacionar entre
   frontend, backend, worker y logs del contenedor.
2. **Nada se pierde**: un 500 no controlado se captura y persiste ANTES de responder.
3. **Estructurado**: los logs son JSON parseable, no texto libre.
4. **Deduplicación por fingerprint**: mil errores iguales no generan mil filas ruidosas,
   sino un contador + última ocurrencia.
5. **Consultable y exportable**: UI con filtros, detalle de stack y export CSV/JSON.
6. **Retención acotada**: TTL configurable (no crecer infinitamente).
7. **Entornos separados**: cada registro sabe en qué entorno ocurrió (`dev`/`prod`).

## 2. Arquitectura general

```
Frontend (React)                          Backend (FastAPI)
  ├─ Error Boundary (React)                  ├─ Middleware request_id
  ├─ window.onerror / unhandledrejection     ├─ Structured JSON logging
  └─ reportClientError() ──────► POST /api/v2/error-logs
                                               ├─ Exception handlers (HTTPException,
                                               │    Exception, RequestValidationError)
                                               └─ log_error() ──► tabla error_logs
Celery worker (jobs)                                │
  └─ logger estructurado + traceback ───────────────┘
                                                        │
                                            UI "Errores" (filtros + detalle + export)
```

- El frontend reporta errores con el `request_id` que el backend le devolvió (header
  `X-Request-ID`) cuando aplica.
- El backend captura excepciones no controladas en un handler global y las persiste
  con ese mismo `request_id`.
- El worker (Celery) persiste sus fallos de tarea en `error_logs` con `source="worker"`.

## 3. Correlación (request_id / trace)

- Middleware `RequestContextMiddleware` en `main.py`:
  - Genera `request_id` (UUID) si el request no trae `X-Request-ID`.
  - Lo guarda en `contextvars` para que cualquier logger lo incluya.
  - Lo devuelve en el header `X-Request-ID` de la respuesta.
- El frontend, en cada error reportado, envía el `request_id` de la última respuesta
  (o genera uno propio) para unir el error de UI con el 500 del servidor.

## 4. Logging estructurado (backend)

- Formatter JSON (`logging.Formatter` custom) con campos fijos:
  `ts, level, logger, request_id, message, module, exc_info`.
- Handler dual:
  - `StreamHandler` → stdout (Docker / Graylog, operación en vivo).
  - `DBErrorHandler` → `log_error()` para niveles `ERROR` y `WARN` (no INFO, para
    no inflar la tabla).
- Mantener `logger = logging.getLogger(__name__)` en routers/services; no hay cambios
  de API, solo configuración central en `main.py` / `logging_config.py`.

## 5. Captura global de excepciones (backend)

En `main.py` registrar tres handlers:

| Handler | Qué captura | Status | Acción |
|---------|-------------|--------|--------|
| `HTTPException` | Errores controlados (422/404/403…) | el mismo | `log_error(level=WARN)` sin stack (o con stack si >=500) |
| `RequestValidationError` | Payload inválido | 422 | `log_error(level=WARN, context=errors)` |
| `Exception` (catch-all) | 500 no controlado | 500 | `log_error(level=ERROR, stack_trace=traceback.format_exc())` |

- Los handlers devuelven un JSON estable `{ "detail": "...", "request_id": "..." }`
  sin filtrar detalles sensibles (nunca SQL ni secretos).
- El `request_id` se incluye siempre en la respuesta para que el usuario lo cite.

## 6. Modelo de datos — extender `error_logs`

Campos existentes: `id, level, source, module, message, stack_trace, user_id,
request_method, request_path, status_code, context, created_at`.

Extensiones propuestas (migración):

| Campo | Tipo | Uso |
|-------|------|-----|
| `request_id` | String(36), index | correlación frontend/backend/worker |
| `environment` | String(20) | `dev` / `prod` / `staging` |
| `fingerprint` | String(64), index | hash de `source + module + message normalizado` para deduplicar |
| `occurrences` | Int, default 1 | contador de repeticiones |
| `last_seen_at` | DateTime | última ocurrencia |
| `resolved` | Bool, default False | marcar como resuelto (workflow) |
| `meta` | JSONB | datos extra (headers sanitizados, query params, user-agent) |

Regla de escritura (`log_error`): si ya existe un `error_logs` abierto (`resolved=False`)
con el mismo `fingerprint` y `environment`, incrementar `occurrences` y actualizar
`last_seen_at` en vez de insertar una fila nueva.

## 7. API

Reusar y ampliar `backend/src/routers/error_logs.py`:

- `POST /api/v2/error-logs` — reporte (público/best-effort, ya existe). Sumar
  `request_id` y `environment`.
- `GET /api/v2/error-logs` — lista paginada con filtros: `source, level, environment,
  resolved, fingerprint, search, date_from, date_to` (admin).
- `GET /api/v2/error-logs/{id}` — detalle completo (stack trace + meta).
- `PATCH /api/v2/error-logs/{id}/resolve` — marcar resuelto / reabrir.
- `GET /api/v2/error-logs/export?format=csv|json&...` — export con los mismos filtros.
- `GET /api/v2/error-logs/stats` — agrupación por `module + message` (top errores,
  tasa por día) para el dashboard.

## 8. Interfaz (UI)

Nueva página **"Errores"** (o pestaña en Settings), accesible solo admin:

- Toolbar de filtros: source, level, environment, estado (abierto/resuelto), búsqueda,
  rango de fechas.
- Tabla: timestamp, level, source, module, message (truncado), occurrences, status,
  request_id.
- Drawer de detalle: stack trace completo (mono), context/meta, request_id con botón
  "copiar".
- Botón **Exportar CSV** y **Exportar JSON** (llama al endpoint de export).
- Indicador de "top errores" (agrupación por fingerprint) al tope.

Componentes sugeridos: `frontend/src/pages/errors/ErrorLogsPage.jsx` +
`frontend/src/components/errors/ErrorDetailDrawer.jsx` +
`frontend/src/services/errorLogs.service.js`.

## 9. Export

- CSV: columnas `id, created_at, level, source, module, message, occurrences, status_code,
  request_id, request_path, environment`.
- JSON: array crudo de `ErrorLogResponse`.
- Ambos respetan los mismos filtros de la lista (permite exportar "todos los 500 de
  esta semana en prod").

## 10. Entornos y reproducción desde desarrollo

- Cada registro guarda `environment` (de `APP_ENV`).
- El sync prod→dev (ya planificado) incluye `error_logs` (últimos N días) para poder
  reproducir fallos de producción en desarrollo con datos reales.

## 11. Retención y limpieza

- Job de limpieza (Celery beat): borrar `error_logs` resueltos con `last_seen_at`
  anterior a `RETENTION_DAYS` (default 90). Configurable por `settings`.

## 12. Alertas (fase opcional)

- Job que detecta `occurrences` nuevos por `fingerprint` por encima de un umbral en una
  ventana (ej. 10 ocurrencias en 15 min) y notifica (Slack/Telegram/email).
- Evita ruido: solo alerta la PRIMERA vez que un fingerprint cruza el umbral, no en
  cada ocurrencia.

## 13. Fases de implementación

| Fase | Contenido | Entregable |
|------|-----------|-----------|
| 1 | Middleware `request_id` + formatter JSON + handlers globales + persistir en `error_logs` | 500s consultables con stack |
| 2 | Migración de `error_logs` (request_id, environment, fingerprint, occurrences, resolved, meta) + deduplicación en `log_error` | Datos listos para UI/export |
| 3 | API de listado/detalle/resolve/export/stats | Backend completo |
| 4 | UI "Errores" + export CSV/JSON | Consulta y export desde la app |
| 5 | Retención TTL + job de limpieza | No crecer infinito |
| 6 | (opcional) Alertas + sync prod→dev de `error_logs` | Reproducción y avisos |

## 14. Definición de hecho (DoD)

- Un 500 en producción (backend) y un error JS en el frontend quedan ambos en
  `error_logs` con `request_id` correlacionado.
- Desde la UI admin se filtran por entorno/nivel/módulo, se ve el stack trace completo
  y se exporta a CSV/JSON.
- El volumen de `error_logs` no crece sin límite (TTL activo).
