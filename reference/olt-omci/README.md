# Referencia — OLT / OMCI / TR-069

> Material de **referencia y documentación**. Nada de esta carpeta se importa ni se ejecuta en la aplicación.
> Su propósito es documentar los comandos OMCI y enfoques que "funcionan hoy" para derivar los perfiles de la matriz OLT × ONT (ver [`docs/ANALISIS_CUENTAS_TV.md`](../../docs/ANALISIS_CUENTAS_TV.md)).

## Estructura

```
reference/olt-omci/
├── README.md              # este índice
├── smartolt-logs/         # export/logs de SmartOLT: comandos OMCI ejecutados por ONT
│   └── README.md          # origen, formato y cómo se extraen los comandos a perfiles
└── herramienta-propia/    # fuentes de la herramienta previa de OMCI/TR-069
    └── README.md          # origen, alcance y qué comandos aporta
```

## Cómo agregar fuentes de forma ordenada

1. Colocar los archivos en la subcarpeta correspondiente (`smartolt-logs/` o `herramienta-propia/`).
2. Escribir en el `README.md` de la subcarpeta: origen de los datos, fecha, formato, y la combinación OLT × ONT que cubre cada comando.
3. No modificar código de la app con estas fuentes; son insumo para poblar la tabla `olt_provisioning_profiles` (perfiles `draft` → `tested`).

## Flujo de uso de estas fuentes

```mermaid
flowchart LR
  A[Logs SmartOLT] --> B[Extraer comandos por ONT]
  C[Herramienta propia] --> B
  B --> D[Completar matriz OLT x ONT]
  D --> E[Perfil tested o draft]
  E --> F[Job nocturno aplica solo tested]
```

## Estado

- `smartolt-logs/`: pendiente de agregar.
- `herramienta-propia/`: pendiente de agregar.
