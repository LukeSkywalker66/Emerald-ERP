# Backlog de implementaciones pendientes

Índice vivo de propuestas de implementación. Cada entrada apunta a un documento
`PLAN_*.md` que describe el QUÉ y el CÓMO antes de escribir código. Cuando una
entrada se implementa, se marca como `✅ Implementado`; si está bloqueada por un
dato/requisito externo, se marca `⛔ Bloqueada`.

## Convención

1. Toda mejora no trivial se documenta en `plans/PLAN_<TEMA>.md`.
2. Se agrega una fila acá con estado y prioridad.
3. Antes de implementar en una sesión, se lee el PLAN correspondiente.

## Pendientes priorizados

| Estado | Prioridad | Documento | Tema |
|--------|-----------|-----------|------|
| 🔵 Pendiente | Alta | [`PLAN_LOGGING_ERRORES.md`](plans/PLAN_LOGGING_ERRORES.md) | Logging/errores nivel NASA (UI + export) |
| 🔵 Pendiente | Alta | [`PLAN_MANAGEMENT_ROUTES.md`](plans/PLAN_MANAGEMENT_ROUTES.md) | Gestión autónoma de rutas de gestión de nodos (concentrador + probe) |
| 🔵 Pendiente | Alta | [`PLAN_DURACION_REAL_OTS.md`](plans/PLAN_DURACION_REAL_OTS.md) | Duración real de OTs + desbloqueo de grilla |
| 🔵 Pendiente | Media | — | Sync prod→dev (snapshot) — ver `docs/SYNC_DEV_FROM_PROD.md` |
| ⛔ Bloqueada | Media | [`PLAN_TP_LINK_BRIDGE_OPTICAL.md`](plans/PLAN_TP_LINK_BRIDGE_OPTICAL.md) | BRIDGE óptica: firmware release 7 o PPPoE IA |
| ⛔ Bloqueada | Baja | — | OLT R019 + uplink (management perdido en prod) |
| 🔵 Pendiente | Baja | — | Bugs legacy restantes (se pasan de a uno) |

## Estados

- `🔵 Pendiente` — documento listo, sin empezar.
- `🟡 En curso` — implementándose en la sesión actual.
- `✅ Implementado` — desplegado y verificado.
- `⛔ Bloqueada` — depende de un dato/requisito externo.
