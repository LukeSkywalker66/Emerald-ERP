# Plan — Duración real de OTs y desbloqueo de la grilla (agenda vs realidad)

Fecha: dic-2026 · Estado: propuesta de arquitectura (pendiente de implementación)

## 1. Problema

Cuando una OT se cierra como **no realizada** (no había lugar en la NAP, el cliente no
estaba, no hay postes, etc.), la grilla de coordinación queda **bloqueada** por esa OT:
se resolvió en 5 minutos pero sigue ocupando el slot planificado (p. ej. 1 h). El mismo
síntoma aplica a OTs **completadas** en mucho menos tiempo que el planificado.

Causa raíz: la grilla usa **un solo campo** (`estimated_duration`) para dos conceptos
distintos — **lo planificado** (agenda) y **lo real** (calle). Al cerrar, la grilla no
transiciona de "plan" a "realidad".

## 2. Concepto central

Separar dos dimensiones que hoy están mezcladas:

| Dimensión | Campo | Significado |
|-----------|-------|-------------|
| Planificada | `estimated_duration` (existente) | Slot reservado en la agenda |
| Real | `actual_duration_minutes` (NUEVO) | Tiempo que efectivamente llevó |

La grilla muestra **plan** para OTs pendientes y **realidad** para OTs cerradas. Este
concepto es el cimiento del upgrade mayor "agenda coordinada vs realidad de la calle"
(que queda diferido), no un parche puntual.

## 3. Modelo de datos

- `WorkOrder.actual_duration_minutes: Optional[int]` (migración nueva).
- `WorkOrder.estimated_duration` / `estimated_duration_minutes` se mantiene intacto
  (es el slot planificado, no se toca).
- `WorkOrder.started_at` / `completed_at` ya existen (base del default inteligente).

## 4. Captura al cierre

Aplica a **completada** y **no realizada** por igual.

1. **Input manual (fuente de verdad)**: el técnico puede tipear la duración real.
2. **Default inteligente** si no tipea:
   - Si `started_at` existe y `elapsed = cierre − started_at` está dentro del rango
     sano `[2 min, 4 h]` → usar `elapsed`.
   - Si no hay timer (olvidó "empezar") o `elapsed` cae fuera del rango → usar
     `estimated_duration` (el plan).
3. **Nunca un default fijo para "no realizada"**: una instalación de antena que se
   intentó y no quedó puede haber consumido la hora completa; el técnico lo informa.

## 5. Reglas de la grilla

### 5.1 Colapso del bloque cerrado

Una OT cerrada se renderiza con `actual_duration_minutes` (no con el slot planificado).
El resto del slot queda liberado para el operador.

### 5.2 Anti-solapamiento automático (no pisar la siguiente)

Si la OT cerrada tiene una **tarea siguiente** (mismo técnico/cuadrilla) y el
`actual_duration` solaparía con el inicio de esa tarea:

```
actual_duration = min(actual_duration, siguiente_inicio − este_inicio)
```

- Se aplica **automáticamente** al cerrar y al editar; el técnico/operador no valida nada.
- **No desplaza** las tareas subsiguientes: solo se acota el bloque de la OT cerrada.
  Así se evita la "cascada" de empujar todo lo que sigue en la grilla.

### 5.3 Tope duro

`actual_duration_minutes` se acota a un máximo global (p. ej. **4 h**), para neutralizar
el caso "olvidó cerrar → tarea de 24 h". Si la realidad genuinamente supera el tope, el
operador lo ve reflejado (solapamiento visible) y replanifica; nunca un camino sin salida.

### 5.4 Sin deadlocks

- El operador **siempre** puede editar `actual_duration_minutes` post-cierre.
- El solapamiento genuino (tarea que físicamente se estiró sobre la siguiente) se
  **muestra**, no se bloquea: es una situación real que requiere replanificar/coordinar
  con el cliente, y la grilla la refleja tal cual.

## 6. Casos borde

| Caso | Comportamiento |
|------|----------------|
| OT corta (5 min vs plan 1 h) | `actual_duration` colapsa el bloque, grilla se libera |
| Olvidó "empezar" (sin timer) | default = `estimated_duration` (no 15 segundos) |
| Olvidó cerrar (timer 24 h) | tope duro 4 h + anti-solapamiento; no rompe la grilla |
| Tarea genuinamente larga (1 h de intento) | técnico tipea 60 min; se refleja |
| Solapamiento real con la siguiente | se muestra, no cascada; operador replanifica |

## 7. Por qué este enfoque y no las alternativas puras

- **No duración fija para "no realizada"**: la antena que no quedó puede haber llevado
  1 h; fijar un valor sería erróneo. Con input manual + default se resuelve.
- **El timer no es fuente de verdad**: solo un default. Mala internet u olvido de
  "empezar" no rompen la grilla (el tope duro y el fallback a `estimated_duration`
  lo cubren).
- **Reconoce lo corto, refleja lo largo**: el mayor impacto operativo es liberar la
  grilla con las tareas cortas; el solapamiento largo es una situación real que el
  operador debe atender, y la grilla la hace visible sin arrastrar al resto.

## 8. No-objetivos (diferidos)

- Replanificación automática de la agenda completa (agenda coordinada vs realidad).
- Lógica de desplazamiento/cascada de tareas subsiguientes.
- Estimación predictiva de duración por tipo de OT.

## 9. Fases de implementación sugeridas

1. Migración + campo `actual_duration_minutes` (backend).
2. Captura en el cierre (`complete_work_order` / `complete_work_order_with_inventory`):
   input manual + default inteligente + tope duro + anti-solapamiento.
3. Grilla: renderizar cerradas con `actual_duration` y liberar slot.
4. Edición post-cierre de `actual_duration_minutes` (bitácora).
5. Pruebas con casos borde de la tabla §6.
