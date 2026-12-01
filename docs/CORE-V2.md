# Nexo Core 2.0 — registro de ingeniería

## Principios permanentes
- Conservar el CRM, el portal, la interfaz existente, IDs, expedientes, roles y permisos.
- No modificar main ni desplegar cambios sin pruebas y aprobación.
- Migraciones aditivas, reversibles y verificadas con copias de datos.
- El workspace se obtiene de la sesión, nunca de un identificador arbitrario del cliente.
- No registrar audios, transcripciones, credenciales ni datos personales en logs.
- Monolito modular primero; servicios separados solo cuando las métricas lo justifiquen.

## Fase 1A: primer límite de concurrencia
Las rutas POST /api/analyse y /api/ask capturan el contexto autorizado bajo el bloqueo existente y ejecutan la IA fuera de él. Se revalida la sesión y el acceso antes de devolver el resultado. Se mantienen los contratos HTTP y el modo local. El resto de las escrituras sigue serializado: no es todavía una arquitectura distribuida.

## Fases siguientes (pendientes)
1. Medir latencia, concurrencia y tamaño de respuestas; agregar CI de regresión.
2. Introducir API paginada versionada y separar servicios/repositorios.
3. Migrar a PostgreSQL con esquema relacional, restricciones por tenant, RLS y pruebas de paridad; usar FastAPI sin romper las rutas existentes.
4. Cola persistente con idempotencia, reintentos limitados, cuotas y workers independientes.
5. Archivos privados en almacenamiento de objetos, enlaces firmados, límites y retención.
6. Recepción multiempresa, calendarios por asesor, autorización por canal, límites de consumo.
7. Despliegue con rollback, pruebas de restauración, métricas y pruebas de carga.

## Criterios de aceptación
- Una consulta lenta de IA no bloquea una lectura CRM.
- Revocar una sesión durante una consulta impide entregar su resultado.
- Suite anterior y nuevas pruebas pasan antes de fusionar.
- No se afirma capacidad de producción ni rendimiento sin mediciones.

## Verificación
```sh
python -m unittest discover -s tests -v
```

## Registro de validación — primer commit
- GitHub Actions #1: las 58 pruebas Python pasaron, incluidas las dos nuevas de concurrencia y revocación de sesión.
- El flujo JavaScript falló por ENOENT de dist/server/index.js: faltaba generar el adaptador legado con node scripts/build.mjs.
- Se añadió esa construcción antes de las pruebas JavaScript y se separaron las etapas para localizar fallos. No se omiten pruebas. Resultado de la nueva ejecución pendiente de verificación.
