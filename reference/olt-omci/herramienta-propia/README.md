# herramienta-propia — fuentes de la herramienta manual de OMCI/TR-069

> Material de referencia. No se importa ni ejecuta en la app.
> Es la herramienta que usabas antes de SmartOLT para conectar a la OLT y
> ejecutar OMCI/TR-069 en las ONTs de los clientes.

## Qué volcar acá

- El código/scripts de la herramienta (o la parte relevante: conexión SSH,
  construcción de comandos, manejo de credenciales).
- Ejemplos de invocación por combinación OLT × ONT.
- Notas sobre lo que **sí funciona** en cada combinación (especialmente los
  casos que históricamente daban problemas, p. ej. ONT ZTE desde OLT Huawei
  y la corrupción de la WAN).

## Estructura sugerida

```
herramienta-propia/
├── README.md        # este archivo
├── src/             # fuentes (si los querés versionar tal cual)
├── comandos/        # comandos por combinación OLT x ONT (txt/json/md)
└── notas.md         # aprendizajes, errores conocidos, workarounds
```

## Cómo se usa

1. Volcá los fuentes en esta carpeta.
2. Documentá por cada combinación: vendor/modelo de OLT, vendor/modelo de ONT,
   comandos exactos y resultado.
3. Lo probado acá puede promoverse a perfiles `tested` en
   `olt_provisioning_profiles`; lo dudoso queda como `draft` para el probe.

## Estado

- Pendiente de agregar las fuentes.
