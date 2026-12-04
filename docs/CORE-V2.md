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
- Se añadió esa construcción antes de las pruebas JavaScript y se separaron las etapas para localizar fallos. No se omiten pruebas. GitHub Actions #2: éxito, 58 pruebas Python y todas las pruebas JavaScript.

## Fase 1B — API paginada y repositorio CRM
- Nuevo GET /api/v2/crm/{clients|properties|visits|operations|events}?limit=25&after=ID.
- Respuesta: items, limit, nextCursor (null al terminar). Orden por ID estable, no por fecha. Sin snapshot entre páginas; cambios concurrentes pueden alterar los resultados. No devuelve conteos globales.
- Filtro de workspace y asesor en SQL antes de LIMIT; segunda comprobación con la política de acceso existente. Índice aditivo workspace/kind/id. No acepta workspace del cliente.
- Las rutas anteriores y /api/state conservan sus contratos; la UI aún no consume la API nueva. El esquema sigue en SQLite y el bloqueo global no se ha eliminado por completo. La nueva capa permite portar las consultas a PostgreSQL posteriormente.
- Actualizadas acciones CI a checkout v5, setup-node v5 y setup-python v6 (node24); se conserva Node 22 para tests. GitHub Actions #3: éxito.

## Fase 2A — PostgreSQL: importación aislada
- Esquema de transición para las 12 tablas SQLite, conservando IDs, hashes, sesiones, JSON, avatares binarios y fechas originales. JSONB para registros y publicaciones, claves foráneas e índices por tenant. Las restricciones nuevas rechazan datos incoherentes en lugar de corregirlos silenciosamente.
- scripts/migrate_postgres.py abre una copia SQLite en modo solo lectura, comprueba esquema e integridad, importa por lotes en una transacción y compara cantidad y hash canónico del contenido de cada tabla. Rechaza un esquema nexo existente; cualquier error revierte la creación completa.
- No copia archivos físicos de uploads ni configuraciones de API. Los metadatos sí se conservan; estos archivos necesitan una fase aparte, copia consistente y verificación de hashes antes de cualquier corte.
- PostgreSQL 16 de CI es desechable; no se conecta a producción. El usuario actual sigue usando SQLite. No se habilita acceso del backend al esquema nuevo hasta portar consultas/escrituras, introducir roles de servicio y RLS, y verificar paridad y restauración.
- Dependencia psycopg separada: la instalación Python local y Android no cambian.
- GitHub Actions #4: éxito (regresión y migración PostgreSQL).

### Uso en laboratorio (no producción)
1. Crear una copia consistente de SQLite y de sus adjuntos mediante el respaldo existente. Si el esquema es antiguo, actualizar SOLO la copia con Nexo actual.
2. Crear una base PostgreSQL aislada y vacía, con acceso privado y usuario de migración. Definir NEXO_MIGRATION_DSN de forma segura en el entorno.
3. Instalar `python -m pip install -r requirements-postgres-migration.txt`.
4. Ejecutar `python scripts/migrate_postgres.py /ruta/copia/nexo.sqlite3 --confirm-new-target`.
5. Revisar conteos de las tablas. No desplegar: queda pendiente migrar medios, configuración, verificar permisos de runtime/RLS y ejecutar pruebas de paridad funcional.

No subir snapshots, archivos privados ni credenciales a GitHub.

## Fase 2B — RLS y adaptador de lectura experimental
- Migración 0002_crm_read_rls.sql: rol sin login, sin bypass RLS y solo SELECT de registros CRM. RLS forzado, filtro tenant y asignación por asesor; sin contexto válido no hay registros. Sin políticas de escritura.
- crm_postgres.py replica el contrato de paginación SQLite con transacciones y contexto local; no se conecta a HTTP todavía. Pruebas con login sin privilegios, comparación SQLite/PostgreSQL, reutilización de conexión, consultas sin filtro y rechazo de escritura/lectura de usuarios.
- El contexto RLS se establece desde identidad autenticada por el backend; las variables de sesión no autentican por sí mismas. Nunca entregar credenciales SQL a clientes. El login dedicado no debe ser dueño del esquema ni miembro de roles privilegiados. La autorización de sesión, escrituras, ficheros, marketplace y otros módulos sigue pendiente de portar.
- La migración requiere un administrador de base de datos con permiso de crear roles y un esquema nuevo previamente importado. Ejecutarla en una sola transacción en laboratorio. No modifica el servidor SQLite.
- GitHub Actions #5: éxito (regresión, migración y aislamiento RLS).

## Fase 3A — FastAPI paralelo de solo lectura
- Paquete nexo_api: aplicación ASGI, capa de persistencia SQLite en modo solo lectura, sesión existente validada y consulta paginada dentro de una misma transacción. Sin bloqueo global del servidor anterior.
- GET /healthz y GET /api/v2/crm/{kind}; respuestas privadas no cacheables. Se rechazan consultas sin sesión, tenant enviado por el cliente, parámetros repetidos, hosts no locales y métodos de escritura.
- Servicio experimental local, puerto 8081. No modifica Docker/Caddy ni la API antigua. No usa PostgreSQL todavía: un snapshot migrado no es una fuente de autorización sincronizada. Se conectará PostgreSQL cuando estén listas la autenticación y la persistencia completas.
- Dependencias independientes en requirements-api.txt y tres pruebas ASGI con una base SQLite ficticia; nuevo job CI fastapi-read.
- Laboratorio: instalar requirements-api.txt, definir NEXO_LAB_DB con una base de pruebas consistente, ejecutar python -m nexo_api. No exponer el puerto ni utilizar información de clientes reales. No sirve la interfaz ni acepta escrituras todavía.
- Próximo: repositorios de escritura y autenticación PostgreSQL, con RLS y paridad antes del cambio de infraestructura.
- GitHub Actions #6: éxito en regresión, PostgreSQL y FastAPI.

## Fase 3B — FastAPI + PostgreSQL de laboratorio
- Función SQL resolve_crm_session: verifica hash de sesión, expiración, usuario y empresa activos; devuelve solo identidad/rol. SECURITY DEFINER con search_path fijo, tablas calificadas y EXECUTE limitado al rol lector. El propietario debe ser de confianza; nunca conceder credenciales SQL a usuarios finales.
- Nuevo adaptador PostgreSQL autenticado: transacción REPEATABLE READ de solo lectura, rol restringido, timeout, parámetros validados y RLS. Autenticación y datos provienen de la misma base; no mezclar sesiones SQLite con snapshots PG. Revocación visible en la siguiente transacción, no interrumpe una lectura ya iniciada.
- NEXO_LAB_POSTGRES_DSN selecciona PostgreSQL explícitamente; NEXO_LAB_DB conserva SQLite. Servicio solo local, sin escrituras ni fallback silencioso, sin cambios de despliegue. Usar solo datos ficticios y login restringido, no superusuario. Las conexiones son por petición; pooling y pruebas de carga pendientes.
- CI incorpora prueba ASGI+PG con dos tenants, sesiones inválidas/expiradas/revocadas, usuarios y espacios suspendidos, paginación, rechazo de escritura y acceso directo a tablas de autenticación. GitHub Actions #7: éxito en los tres jobs.

## Fase 3C — Pool PostgreSQL acotado
- Pool psycopg_pool por proceso, iniciado y cerrado con el ciclo ASGI. 1 conexión mínima, 4 máximas por defecto, hasta 16 peticiones en espera, adquisición de 2 segundos y timeout SQL de 5 segundos. Límites de laboratorio, no dimensionamiento de producción; el máximo total escala con el número de procesos.
- Cada petición usa una transacción REPEATABLE READ de solo lectura, con rol/contexto local. Al devolver la conexión, DISCARD ALL elimina estado residual; se desactiva auto-prepare. Si la conexión no es saludable se sustituye. Saturación o fallo de DB devuelve HTTP 503 sin detalles internos. /healthz comprueba proceso; /readyz comprueba acceso básico a DB, no todos los permisos o migraciones.
- Prueba ASGI/PG ampliada: dos empresas concurrentes con pool de una conexión, reutilización del mismo backend PID, limpieza de contexto persistente, saturación controlada, recuperación y cierre del pool. Se mantienen las pruebas anteriores.
- No hay escrituras ni despliegue público. SQLite sigue como alternativa explícita. El siguiente objetivo es implementar escrituras transaccionales con RLS y control de concurrencia, empezando por clientes.
- GitHub Actions #8: éxito.

## Fase 4A — Edición transaccional limitada de clientes
- 0004_client_write.sql añade revisión entera, rol escritor separado, RLS UPDATE solo para clientes, permisos de columnas y trigger que impide cambiar campos protegidos. Auditoría en la misma transacción con actor y empresa. No concede INSERT/DELETE.
- GET/PATCH /api/v2/crm/clients/{id} en FastAPI de laboratorio, habilitado explícitamente con NEXO_LAB_CLIENT_WRITES=1 y login con rol nexo_client_writer. GET devuelve item y revision; PATCH recibe {"revision":1,"patch":{"name":"Nuevo nombre"}}. Solo name, phone, email y notes. HTTP 409 si la revisión cambió. No modifica asignaciones ni historiales. Sin creación/borrado todavía.
- Autenticación desde PostgreSQL, filtro tenant/asesor y comprobación de origen de navegador, cuerpo JSON limitado a 16 KiB. Revocaciones posteriores a la autenticación de una operación en curso no la cancelan.
- Aplicar 0004 solo después de 0001–0003 en laboratorio. No desplegar ni editar copias reales en paralelo con SQLite. El migrador base sigue verificando las 12 tablas originales antes de aplicar 0004.
- CI añade prueba de dos PATCH concurrentes, una sola escritura y auditoría, permisos entre tenants/asesores, campos protegidos y rechazo de origen ajeno. GitHub Actions #9: éxito.

## Fase 4B — Alta idempotente de clientes
- 0005_client_create.sql añade RLS INSERT para clientes, registro de idempotencia por empresa/actor/clave y auditoría automática de altas. La clave no se comparte entre usuarios. Sin permisos de DELETE ni UPDATE sobre el registro de solicitudes.
- POST /api/v2/crm/clients (modo laboratorio de escritura): requiere Idempotency-Key de 16–128 caracteres y JSON con name, role, currency; phone/email/notes opcionales. 201 alta, 200 repetición idéntica (devuelve estado actual si sigue autorizado), 409 misma clave con otros datos. Los asesores quedan autoasignados; administradores crean sin asignación. No se permite asignar desde el payload.
- Bloqueo consultivo transaccional por tenant/actor/clave y restricción única para reintentos concurrentes, aislamiento READ COMMITTED explícito. Alta, auditoría e idempotencia se confirman o revierten juntas. No deduplica personas que se crean con claves distintas; búsqueda de duplicados y política de retención de claves pendientes.
- Se mantienen edición optimista, límites de cuerpo, origen y autenticación. Pruebas concurrentes de reintento, aislamiento y auditoría en PostgreSQL. No habilita despliegue público ni integra UI.
- Aplicar 0005 después de 0004 en laboratorio. No ejecutar sobre la base de producción. GitHub Actions #10: éxito.

## Fase 4C — Transferencia de expedientes
- POST /api/v2/crm/clients/{id}/assignment con revision y advisorId (null para desasignar), solo administradores del workspace. La función SQL nexo.transfer_client verifica sesión propia y destino activo del mismo tenant; no recibe tenant ni actor del cliente. Bloquea expediente e historial, incrementa revisiones y otorga acceso a inmuebles vinculados como en el backend original. Conserva autoría y permisos anteriores de inmuebles; no comparte entre empresas. Si un vínculo es inconsistente, revierte toda la transferencia.
- Función SECURITY DEFINER de alcance limitado, search_path fijo, sin SQL dinámico; REVOKE PUBLIC. 0006 debe aplicarse por el mismo propietario de tablas de confianza con BYPASSRLS en el laboratorio. Se refuerza el trigger de actualización para logins que heredan permisos, y se distingue auditoría de reasignación. El rol API no recibe permisos generales de actualización de otros tipos.
- El historial aún no tiene escritores concurrentes en FastAPI. Antes de incorporar creación de visitas, operaciones y agenda, sus escritores deberán coordinarse con el bloqueo del cliente para no introducir registros huérfanos durante transferencias. Los permisos de archivos siguen pendientes; no se habilita producción.
- Pruebas de transferencia y autoría, acceso de asesores, destino externo, revisión antigua, rollback por referencia cruzada y protección de campos incluso sin SET ROLE. GitHub Actions #11: éxito.

## Fase 5A — Edición de inmuebles en laboratorio
- 0007_property_edit.sql: función SQL estrecha que autentica la sesión, comprueba tenant y asignación, limita las escrituras a administradores y asesores independientes (misma política que el legado), valida campos y revisión, y registra auditoría. No concede UPDATE general sobre inmuebles. Requiere mismo dueño de tablas de confianza con BYPASSRLS.
- GET/PATCH /api/v2/crm/properties/{id}, contrato item/revision. PATCH acepta campos descriptivos, precio, moneda, estado y medidas, pero no modifica propietario, asignaciones, multimedia, coordenadas ni características. Conserva vínculos y campos no editados. 409 por revisión antigua.
- Bloquea cualquier edición si existe una publicación vinculada (incluso draft/paused), hasta portar el marketplace y coordinar sus escritores con el bloqueo del inmueble. No publica, pausa ni sincroniza anuncios todavía. Tampoco crea o elimina inmuebles.
- Pruebas de aislamiento, rol gerente/independiente, dos ediciones concurrentes, guardia SQL de campos, auditoría y protección de publicaciones. No integra UI ni habilita producción. GitHub Actions #12: éxito.

## Fase 5B — Alta idempotente de inmuebles
- POST /api/v2/crm/properties en laboratorio: Idempotency-Key de 16–128 caracteres, title, zone, operation, currency, type, status y price obligatorios. Campos descriptivos/medidas opcionales; ownerId (null o cliente Propietario del mismo tenant y visible), advisorIds opcionales. Gerentes pueden asignar asesores activos propios; independientes se autoasignan; asesores de agencia no pueden crear.
- 0008 reutiliza la validación SQL de edición y agrega función de creación con identidad derivada de sesión, bloqueo transaccional por clave y ledger privado. Alta, vínculos, auditoría e idempotencia atómicos. Repetición devuelve estado actual si autorizado; cambio de payload con misma clave da 409. No deduplica inmuebles registrados con otras claves. No concede escrituras generales de propiedades.
- No publica automáticamente, ni acepta fotos/coordenadas/características todavía. El cambio posterior de propietario y la reasignación de inmuebles con historial requieren endpoints propios. Mantener el orden de bloqueos con escritores futuros; no usar dos bases activas. La política nueva exige rol Propietario para el vínculo, como el formulario anterior.
- Pruebas de creación simultánea, permisos, vínculos cruzados, reintentos, auditoría y ausencia de nuevas publicaciones. Se mantienen todas las pruebas anteriores. GitHub Actions #13: éxito. No hay despliegue ni cambios de main.

## Fase 5C — Vínculos de inmuebles
- POST /api/v2/crm/properties/{id}/relationships con revision y ownerId (null para desvincular) y/o advisorIds. Función SQL de alcance limitado, sin UPDATE general, sesión verificada en DB y validación de empresa. Administración de asesores solo para gerentes; independiente puede cambiar propietario visible de su inmueble. Asignaciones requieren usuarios activos y propietarios del mismo tenant con rol Propietario.
- No permite retirar asesores con visitas, operaciones o eventos asociados, incluidos históricos; índice por propertyId. Transacción, bloqueo del cliente antes del inmueble y revisión optimista; cambio sin efecto no incrementa revisión. Auditoría de vínculos (si cambia propietario y asesores juntos se registra como cambio de propietario). No registra valores personales en auditoría.
- Se mantiene bloqueo de edición de inmuebles con cualquier publicación vinculada hasta migrar marketplace. Los escritores futuros de historial deben bloquear cliente e inmueble antes de crear/modificar referencias. No se realizan borrados ni cambios de archivos.
- Pruebas de permisos, vínculos cruzados, revisión antigua, rollback, no-op, historial preservado y función SQL restringida. GitHub Actions #14: éxito. Laboratorio únicamente; main intacta.

## Fase 6A — Borradores de visita
- 0010_visit_drafts.sql: POST /api/v2/crm/visits con Idempotency-Key, clientId, propertyId, date (fecha y hora local ISO sin zona), transcript opcional. Cliente e inmueble del mismo workspace, responsable derivado del cliente, asignación comprobada, autoría derivada de sesión. Bloqueos de cliente e inmueble FOR SHARE antes de insertar, coordinados con transferencias y cambios de asignaciones. Ledger privado y auditoría en la misma transacción.
- GET/PATCH /api/v2/crm/visits/{id}, respuesta item/revision. PATCH solo date/transcript, control de revisión, y rechazo de hojas confirmadas, borradores con hoja ya generada o audio/transcripción vinculados. No se permite cambiar vínculos o autores por PATCH. Límite de 10000 caracteres y cuerpo HTTP 16 KiB: deliberadamente menor al legado hasta migrar procesamiento de audios y texto largo.
- Funciones estrechas SECURITY DEFINER, sesión verificada en DB, permisos de ejecución restringidos, sin INSERT/UPDATE general de visitas. No se habilita confirmación, análisis IA, carga de audio, ni creación de seguimiento todavía. Las reasignaciones pueden actualizar responsable de hojas confirmadas, no su contenido.
- Pruebas con PostgreSQL de aislamiento, idempotencia, revisión concurrente, evidencia protegida y carrera alta/transferencia. GitHub Actions #15: éxito. Laboratorio, main intacta.

## Fase 6B — Confirmación transaccional
- POST /api/v2/crm/visits/{id}/confirm con revision, sheet, updateClient y createFollowUp (opcionales, false por defecto). Valida estructura de hoja y límites. Confirma autoría de sesión. Cliente, visita e inmueble se bloquean en orden compatible con transferencias. Una sola confirmación por revisión.
- Hoja confirmada, actualización opcional de preferencias y agenda opcional se guardan juntas con auditoría. Mezcla needs/zones conservando orden y sin duplicados; presupuesto requiere moneda explícita para evitar mezclar importes; seguimiento requiere nextStep y fecha YYYY-MM-DD y se programa a las 09:00 locales (compatibilidad con legado).
- Trigger impide modificar evidencia o borrar visitas confirmadas, incluso por escritores privilegiados ordinarios. Reasignaciones pueden cambiar advisorId/updatedAt sin modificar autoría ni contenido. No constituye protección frente a administradores capaces de deshabilitar triggers.
- Evidencia vinculada a audio o trabajos de transcripción sigue bloqueada hasta migrar esos servicios. No hay generación automática de IA en esta fase: la hoja debe llegar revisada. Límite HTTP de 16 KiB sigue vigente; UI no integrada.
- Pruebas de confirmación simultánea, permisos, validación, actualización de preferencias, seguimiento único y protección SQL/transferencia. GitHub Actions #16: éxito. Laboratorio únicamente.

## Fase 7A — Operaciones comerciales
- 0012_operations.sql: alta idempotente con Idempotency-Key, clientId, propertyId, stage, currency; value y notes opcionales. Mantiene las seis etapas del legado sin imponer una secuencia obligatoria, y no cambia automáticamente el estado del inmueble ni genera facturación por un cierre. Identidad, permisos y responsable derivados de sesión/cliente. Bloqueos compartidos cliente/inmueble antes de insertar; ledger privado.
- GET/PATCH /api/v2/crm/operations/{id}, contrato item/revision; edición de etapa, moneda, valor y notas solamente. No reasigna referencias ni permite borrar. Las transferencias del expediente conservan autoría y mueven responsabilidad; los vínculos protegen asignaciones de inmuebles. Auditoría distingue alta, cambio de etapa y edición. No guarda un historial detallado de valores anteriores todavía.
- Funciones SQL restringidas, validación de campos y revisión, pruebas ASGI/PostgreSQL de permisos, idempotencia, competencia entre cambios, carrera con transferencia y protección del historial. No integra interfaz ni publica cambios. GitHub Actions #17: éxito.

## Fase 7B — Agenda comercial
- 0013_events.sql: POST /api/v2/crm/events con Idempotency-Key y title/date/type/status obligatorios, notes y referencias opcionales (null o ID). Fecha local ISO. Tipos Visita, Seguimiento, Llamada, Documentación, Otro; estados Pendiente, Completada, Cancelada. Responsable derivado de cliente, o asesor autenticado si no hay cliente, o asignación administrativa de asesor activo propio. Actividad sin responsable visible solo para administradores. Rechaza vínculos cruzados y asignaciones incompatibles.
- GET/PATCH /api/v2/crm/events/{id} permite editar título, fecha, tipo, estado y notas con revisión; no cambia vínculos, responsable ni autoría. Los seguimientos creados por confirmación también se pueden editar conservando visitId. Bloqueos de cliente/inmueble para altas, compatibles con transferencias; ledger privado y auditoría transaccional. No elimina actividades ni envía recordatorios externos. Listado paginado existente por ID; filtros cronológicos pendientes.
- Pruebas ASGI/PostgreSQL de actividades independientes, asignadas y vinculadas, fechas inválidas, aislamiento, idempotencia, reprogramación concurrente y carrera con transferencia. GitHub Actions #18: éxito. Laboratorio únicamente; main intacta.

## Fase 8A — Cola persistente de análisis de visitas
- 0014_ai_queue.sql: POST /api/v2/crm/visits/{id}/analysis-jobs con revision, GET /api/v2/crm/visits/{id}/analysis-jobs/{jobId}. Requiere empresa con IA habilitada, sesión y acceso al borrador sin audio vinculado, texto de 15–10000 caracteres. Una solicitud por revisión; máximo 20 trabajos pendientes por empresa, 429 al saturar. Sin copia de transcripción en ledger.
- Rol nexo_ai_worker separado (NOLOGIN), solo EXECUTE de claim/finish; credenciales de login distintas de API. Reclamación con FOR UPDATE SKIP LOCKED, lease de 90 segundos, token de fencing, máximo 3 intentos, espera 5/10 segundos en fallos temporales. Trabajo abandonado se recupera al vencer el lease; una reclamación puede limpiar un trabajo inválido y devolver vacío. No hay heartbeat ni equidad estricta entre empresas todavía.
- Antes de reclamar y finalizar se comprueban vigencia de revisión, acceso del solicitante, usuario/empresa activos y habilitación IA; si cambia el origen, se cancela o se oculta resultado obsoleto. Puede cambiar el origen mientras corre un proveedor futuro: no se garantiza cancelar una llamada ya iniciada. Resultado validado por estructura de hoja y máximo 16 KiB, nunca confirma ni escribe CRM. Error público acotado, sin detalles internos.
- Primitivas Python claim/finish, sin bucle de ejecución ni proveedor; utilizar conexiones autocommit y transacciones breves. No hay API de audio, secretos externos, costes, despliegue, retención/purga ni cuota monetaria. Entrega al menos una vez, no garantiza llamadas externas exactamente una vez.
- Pruebas PostgreSQL de acceso, doble alta, workers simultáneos, lease expirado y fencing, reintento agotado, invalidación, permisos y ausencia de escritura de hoja. Se ajusta limpieza de roles de pruebas de cadena completa. GitHub Actions #19: éxito. Main intacta.

## Fase 8B — Ejecutor local autónomo
- python -m nexo_api.worker_runner (requiere NEXO_LAB_WORKER_DSN con login dedicado miembro de nexo_ai_worker, requirements-postgres-migration.txt y migración 0014). --once procesa como máximo una reclamación; --poll 0.1–30 segundos, por defecto 1. Rechaza NEXO_DEPLOYMENT=1. No lanzar contra datos productivos. No requiere nuevas migraciones.
- Conexión autocommit, claim/finish en transacciones breves, procesamiento fuera de transacción. SIGINT/SIGTERM dejan terminar la operación local activa y evitan nuevas reclamaciones; espera interrumpible; reconexión exponencial 1–30 segundos. Un fallo ambiguo de finish no se reenvía; el estado persistente y el lease permiten recuperar. No escribe secretos, texto, tokens ni detalles de errores en logs.
- Procesador determinista: devuelve un extracto explícitamente marcado «Prueba local (sin análisis IA)». No extrae hechos, no llama proveedores, no usa API de pago, no confirma hojas. Los resultados son solo de laboratorio y no deben emplearse como análisis real. El proceso local no tiene heartbeat ni timeout de procesamiento externo; antes de conectar proveedores hay que implementar límites de tiempo y costes, trazabilidad de proveedor y separación de resultados de prueba.
- Pruebas unitarias de ciclo, reconexión, apagado, errores y privacidad; integración PostgreSQL de dos ejecutores independientes, transacción inactiva durante procesamiento y resultados persistentes. GitHub Actions #20: éxito. Main intacta.

## Fase 8C — Cuotas de procesamiento experimental
- 0015_ai_usage.sql (aplicar con workers detenidos): límites por empresa y mes UTC, por defecto 100 intentos y 1000000 caracteres de entrada; configuración por propietario de BD, no por usuarios. Contadores y reserva atómica antes de devolver texto al worker, compartidos por todos los procesos. Cada reclamación consume cuota, incluso reintentos o abandono; sin reembolso. La reserva usa el mes de reclamación. Una alta en cola no reserva cuota; al agotarla, la reclamación termina en failed/quota_exhausted sin devolver texto. Nueva revisión necesaria para nueva solicitud; no hay reinicio automático de fallidos al cambiar de mes.
- Ledger privado de intentos con número, empresa, mes, caracteres, procesador local_test y resultado de ciclo, sin texto ni secretos. Trigger registra expiración, reintento o finalización. Solo cuenta desde la migración, sin reconstruir consumos anteriores. No mide tokens, dinero, tiempo real de proveedor ni llamadas facturadas. No habilita proveedores externos; los límites monetarios, deadline cancelable y trazabilidad de proveedores reales siguen pendientes.
- GET /api/v2/ai/usage muestra consumo y límites del mes actual a gerente o independiente autenticado; no acepta workspace externo. Roles API/worker sin acceso directo a tablas de consumo. 
- Pruebas PostgreSQL de contadores, aislamiento, cuota de caracteres y carrera por última reserva, más pruebas anteriores. GitHub Actions #21: éxito. Laboratorio únicamente; main intacta.

## Fase 8D.1 — Reserva monetaria simulada
- 0016_simulated_provider_budget.sql: tablas privadas de planes, totales por mes UTC y reservas por intento. Unidad microUSD entera; tarifas simuladas por millón de unidades, redondeo hacia arriba. Sin plan no hay reserva. Solo el propietario configura presupuesto y máximos de entrada/salida. No se fijan precios comerciales ni de proveedores reales.
- reserve_simulated_call exige lease vigente y origen autorizado, permite una reserva por intento y reserva el peor caso antes de devolver capacidad. Contador mensual atómico entre workers. No se devuelve autorización en duplicados, y nunca se libera reserva al fallar, expirar o medir consumo menor. settle_simulated_call valida lease y límites, registra medición una sola vez con tarifas congeladas. No registra texto ni credenciales.
- Adaptador de laboratorio explícito reserve/simulate/settle, unidades artificiales = bytes UTF-8; no son tokens reales. No se conecta al runner por defecto ni a red externa. El resultado es extracto local marcado. No es un tope de factura real; hace falta modo de trabajo independiente, tarifas verificadas, timeout cancelable, máximos efectivos del proveedor, gestión de llamadas inciertas y trazabilidad real antes de habilitar IA de pago.
- Pruebas unitarias y PostgreSQL: default deny, carrera por presupuesto, no devolución, medición fuera de límites, repetición, lease expirado, aislamiento y permisos. GitHub Actions #22: éxito. Laboratorio, main intacta.

## Fase 8D.2 — Aislamiento de la cola de proveedores
- 0017_provider_isolation.sql, aplicar con workers detenidos. mode local_test por defecto o provider explícito al encolar; deduplicación por visita/revisión/modo. Plan deshabilitado por defecto, configurado solo por propietario de BD, modelo y tarifas administrativas (sin precios reales predefinidos). GET de trabajo identifica modo, proveedor y modelo. Worker local no puede reclamar, terminar ni reservar trabajos provider.
- Rol nexo_provider_worker separado, sin acceso directo a tablas. claim_provider_analysis reserva cuota común y techo monetario separado, bloqueos por empresa/mes; congela modelo, límites y tarifas en ledger antes de entregar texto. Un solo intento por trabajo: expiración o fallo incierto no se reintenta y conserva reserva completa. finish_provider_analysis registra medición y resultado atómicos, verifica lease y límites, oculta resultado obsoleto. Reserva no reembolsable. Los reportes tardíos tras expiración requieren reconciliación futura. No se afirma tope de factura real.
- Primitivas provider_worker.py sin transporte; pruebas con resultados y mediciones sintéticas, no representan análisis de OpenAI. Todavía no hay tokenizador, plazo cancelable, llamada HTTP, credenciales ni ejecutor comercial. No ejecutar la cola provider fuera de pruebas hasta integrar transporte, validación de modelo/tarifas y consentimiento/configuración real.
- Pruebas de aislamiento de modos/roles, default deny, reservas independientes, expiración sin reintento, medición fuera de límites y duplicación. Actualización de limpieza de roles en pruebas de cadena completa. GitHub Actions #23: éxito. Main intacta.

## Fase 8D.3 — Adaptador Responses API y ejecutor one-shot
- openai_provider.py: endpoint HTTPS fijo, modelo exacto configurado por operador, sin modelo/tarifa por defecto. Cuenta entrada vía /v1/responses/input_tokens usando mismo contenido/instrucciones/formato, antes de /v1/responses; max_output_tokens según reserva. JSON Schema estricto, validación local y SQL de hoja, no herramientas externas, store=false y background=false en generación. Respuesta acotada, sin redirects/proxies del entorno, deadline compartido 45s por defecto, no reintentos. Nunca confirma automáticamente. Documentación consultada: https://developers.openai.com/api/reference/resources/responses/methods/create y https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count.
- provider_runner.py: un trabajo por ejecución, conexión autocommit con rol dedicado. Por defecto desactivado; NEXO_LAB_PROVIDER_ENABLE=1, NEXO_LAB_PROVIDER_DSN, NEXO_LAB_OPENAI_API_KEY, NEXO_LAB_OPENAI_MODEL; también plan habilitado en BD. No activar fuera de laboratorio autorizado. No se inicia desde API ni worker local. Usar dependencias requirements-api.txt y requirements-postgres-migration.txt. Modelo exacto devuelto debe coincidir con configuración (preferir versión fija compatible, no alias mutable). Credenciales no se almacenan en repo ni se imprimen.
- Un fallo de generación o respuesta inválida termina sin reintento. Si hay medición válida se conserva; si no, reserva completa permanece. Deadline cancela espera cliente, no garantiza cancelar procesamiento ni cobro remoto. Conteo previo no garantiza factura ni sustituye conciliación; también envía texto al proveedor y requiere autorización previa. Verificar condiciones y costes de conteo, tarifas reales, disponibilidad del modelo y consentimiento antes de habilitar. No se hicieron llamadas reales; no hay garantías de latencia, precio o calidad real.
- Pruebas HTTP MockTransport y unitarias de runner; no nuevas migraciones. GitHub Actions #24: éxito. Main intacta.

## Fase 9A — Reservas privadas de archivos
- 0018_private_media_intents.sql: registro separado de nexo.files importados, estado pendiente/cancelado/vencido (vencimiento calculado), 15 minutos, idempotencia por empresa/usuario/clave, SHA-256 declarado, tamaño declarado máximo 80 MiB. Clave de objeto generada por servidor con hash de empresa y UUID, nunca nombre de usuario. No expone clave ni URL. Límite experimental de 20 reservas activas y 256 MiB declarados pendientes por empresa; no equivale a cuota de almacenamiento efectivo. No carga, publica, verifica ni borra bytes.
- POST /api/v2/media/records/{rid}/uploads con Idempotency-Key, filename, mime, sizeBytes, sha256; GET /api/v2/media/uploads/{id}; POST /api/v2/media/uploads/{id}/cancel con {}. Requiere acceso actual al expediente; solo gerente o independiente puede reservar/cancelar archivos de inmuebles. Audio solo en visita borrador; documentos PDF e imágenes JPEG/PNG/WebP para clientes e inmuebles. Revisión del padre registrada para revalidación posterior. Los metadatos siguen al acceso actual del expediente. No crea entradas en files ni modifica evidencia.
- Pruebas PostgreSQL de permisos, colisión idempotente, cuota, caducidad, transferencia, nombre inseguro y ausencia de archivo verificado. Siguiente: adaptador de objetos privado y verificación de bytes/checksum/tamaño antes de finalizar, con limpieza de objetos huérfanos y revalidación de revisión, estado y permisos. S3 todavía no configurado. GitHub Actions #25: éxito. Main intacta.

## Fase 9B — Transferencia privada verificada en laboratorio
- 0019_verified_media.sql incorpora estado verified y verified_at; las funciones internas autorizan exclusivamente al creador de reserva con permiso actual, revalidan revisión/estado del expediente, expiración, tamaño y SHA-256. Bloqueo padre antes de reserva; finalización idempotente. El estado verified queda separado de nexo.files importados y de cualquier publicación o audio vinculado a una visita.
- LocalObjectStore: directorio privado confiable fuera de raíz pública, clave estricta generada por servidor, escritura temporal, hash y tamaño medidos, fsync del archivo y publicación atómica sin reemplazo mediante hard link. Repetir comprueba contenido existente. No expone rutas ni claves de objeto en respuestas. Directorio debe estar bajo control exclusivo del proceso; no se protege frente a modificaciones externas por administrador de disco. No se ha probado durabilidad ante pérdida de energía.
- PUT /api/v2/media/uploads/{id}/content, solo si create_app recibe media_store explícito además de escrituras PostgreSQL; deshabilitado en arranque normal. Cuerpo binario, MIME declarado coincide, límite tamaño reservado (hasta 80 MiB), dos transferencias simultáneas por proceso, 180 s para recibir cuerpo, spool temporal a disco; no hay transacción DB durante recepción ni escritura. Revalida sesión y expediente tras almacenamiento. No acepta confirmación de checksum declarada por cliente.
- Verifica integridad, NO seguridad del contenido, formato interno ni malware. No hay descarga, adjunción a audio, publicación, limpieza de huérfanos, cuota acumulada de disco, S3 ni arranque productivo. Fallo entre persistencia y commit puede dejar objeto huérfano privado; no borrar automáticamente mientras pueda existir una operación concurrente. Próximo paso: adapter S3 con objeto inmutable, permisos mínimos, reconciliación y recuperación; conservar el contrato de verificación.
- Pruebas unitarias de escritura simultánea/inmutabilidad y pruebas PostgreSQL/ASGI de integridad, permisos, revisión cambiada durante escritura, cancelación e idempotencia. GitHub Actions #26: éxito. Main intacta.

## Fase 9C — Adaptador S3 privado
- S3ObjectStore implementa contrato put_verified, mide snapshot antes de red, PutObject único condicionado IfNoneMatch=* con SHA-256/SSE-S3/ExpectedBucketOwner, HeadObject confirma tamaño/checksum/cifrado, 412 idempotente solo si coincide, 409/otros fallos no reintentan. No expone URLs ni credenciales. No nuevas migraciones.
- SDK opcional requirements-storage.txt, activación explícita NEXO_LAB_S3_ENABLE=1 y variables dedicadas; solo loopback, nunca despliegue productivo. Sin creación de recursos. Bucket dedicado con política de no sobrescritura/no borrado y acceso público bloqueado; ver deploy/S3-LAB.md. Backend fijo por base; no migrar cambiando variables. La política y los permisos reales deben verificarse antes de desplegar.
- Pruebas Stubber en job CI dedicado sin red AWS; no garantiza funcionamiento en bucket real. Todavía no hay descarga, vinculación de audio, limpieza de huérfanos, cuota total, escaneo de contenido ni deadline total de transferencia. GitHub Actions #27: éxito. Main intacta.

## Fase 9D.1 — Descarga privada verificada
- 0020_media_download.sql: media_read_target solo autoriza objetos verificados a usuarios con acceso vigente al expediente. No devuelve claves de objeto al navegador. GET /api/v2/media/uploads/{id}/content habilitado solamente cuando existe un media_store. Lectura a archivo temporal y verificación de tamaño y SHA-256 antes de enviar bytes, tanto local como S3; S3 exige además checksum declarado, longitud y SSE-S3. Revalida sesión, permisos y metadatos antes de enviar. No hay bloqueo de BD durante I/O.
- Descarga como adjunto application/octet-stream, nombre codificado RFC 5987, no-store, nosniff, CSP, sin rangos; dos descargas simultáneas por proceso; archivo temporal y cupo se liberan al terminar respuesta o desconexión. La revocación durante streaming no retira bytes ya entregados. No equivale a antivirus ni a validación de formato. Lecturas S3 tienen coste y no hay deadline total del SDK ni cuota acumulada.
- Pruebas PostgreSQL/ASGI de acceso antes/después de transferencia, objetos no verificados, integridad, recuperación tras error, headers; Stubber de GET y checksum. CI #28 falló porque un bloque de pruebas de descarga posterior a transferencia se insertó antes de preparar datos; los otros tres jobs aprobaron. Corrección #29 mueve el bloque a su posición correcta, sin retirar comprobaciones, GitHub Actions #29: éxito.
- Restricción del piloto: usar únicamente créditos AWS disponibles y elegibles. Propuesta una EC2 con PostgreSQL local y S3 limitado, sin RDS/ALB/NAT/Kubernetes. El usuario confirma disponer de saldo OpenAI separado de créditos AWS; habilitar solo tras verificar clave, modelo, presupuesto, consentimiento y prueba real. Revisar saldo y caducidad, servicios elegibles, estimación y alertas antes de aprovisionar. Las alertas no son un tope de cargos. No se han creado recursos ni se ha validado aún la operación en AWS. Core v2 sigue siendo laboratorio; no exponer directamente a internet ni confundir con interfaz integrada. Main intacta.

## Fase 10A — Nexo Agente Android y Nexo Gerencia web
- Decisión de producto solicitada: APK para agente, web para gerencia, backend y datos compartidos. Primera versión Android WebView del CRM móvil existente, origen HTTPS fijo documentado app.chatgo.ia.bo (pendiente DNS y despliegue). Sin claves ni servidor embebidos. Micrófono con permiso Android/origen, selector de documentos experimental, sin grabación de fondo, ubicación ni descarga nativa. El backend sigue siendo autoridad de roles; aún no existe exclusión de cuentas admin dentro del APK. No es una interfaz v2 integrada.
- android-agent/ proyecto Gradle JDK17/AGP8.7.3/SDK35; workflow Nexo Agente Android compila debug/lint, verifica firma y adjunta APK + SHA256SUMS. No firma comercial, ni publicación en Play Store, ni prueba en dispositivo todavía. Ver android-agent/README.md.
- Para el piloto inmediato, usar versión Python existente y su despliegue HTTPS de una sola EC2 con almacenamiento persistente local si supera prueba de aceptación; PostgreSQL/S3 v2 no están conectados a esa interfaz y no deben presentarse como activos en producción. Mantener migración v2 en paralelo. OpenAI disponible según usuario, verificar saldo y configurar fuera del repo. AWS limitado a créditos elegibles. No se aprovisionó infraestructura. Main intacta. CI #30 y APK pendientes.

## Fase 10B — Piloto cerrado y comprobación HTTPS
- NEXO_CLOSED_PILOT=1 por defecto en Compose; solo aplica con NEXO_DEPLOYMENT=1. Bloquea mutaciones públicas (registro, consultas/reportes del marketplace) y webhooks externos; no bloquea navegación pública ni el CRM autenticado. Cuentas de agentes creadas desde gerencia. No equivale a firewall privado ni a cuota de IA. El modo demo local permanece igual.
- deploy/check_pilot.py comprueba por HTTPS el dominio previsto, salud, acceso anónimo denegado, registro cerrado, sesiones y roles de tres cuentas, asignaciones, acceso cruzado representativo y disponibilidad de almacenamiento; pide contraseñas sin eco y no registra datos ni llama proveedores. Cierra sesiones al terminar. No sustituye pruebas reales de grabación, persistencia, carga ni seguridad. Solo piloto con datos ficticios consentidos hasta validar seguridad.
- CI #30 y APK aún en ejecución al iniciar este cambio. CI #31 pendiente. Sin recursos AWS creados ni cambios en main.

## Fase 10C — Producto Android nativo y diseño de gerencia
- Solicitud explícita: APK nativo, sin WebView. Reemplaza MainActivity por vistas Android (LinearLayout, TextView, EditText, Spinner, etc.), HTTPS directo con sesión en memoria y restricción de cuenta advisor en cliente; permisos de negocio en servidor. Pantallas nativas de acceso, jornada, cartera, fichas, visitas, cuenta, creación de borrador, captura MediaRecorder AAC/M4A, envío y transcripción mediante API legacy, edición de campos de hoja y confirmación explícita. No incluye navegador embebido ni claves. No integra todavía PostgreSQL v2. No se ha probado en teléfono ni se asegura recuperación de audio tras cierre del proceso, ni modo offline/segundo plano, fotografías/documentos, edición total de ficha o firma release. Proteger datos de prueba.
- Web gerencia: elimina fondo espacial y decoración dominante, conserva verde petróleo/marfil, crea mesa de operaciones con datos del backend: cartera, embudo, borradores, agenda, actividad por asesor. Conserva pantallas de gestión existentes; diseño responsive, CSS compartido en shell y adaptación Worker. Pruebas de UI actualizadas para gerencia y preservación de jornada anterior.
- CI #31 aprobado. APK anterior WebView falló y se sustituye, no se distribuirá. Nuevo build nativo pendiente de CI y pruebas reales. Main intacta. Sin aprovisionar AWS.

## Fase 10D — Diseño centrado en expedientes (solicitud de usuario)
- Elimina del inicio de gerencia las tarjetas KPI, cifras grandes, embudo cuantificado y tabla de totales por asesor. Sustituye por mesa de trabajo de dos paneles: bandeja seleccionable y expediente contextual. Filtros por revisar, por asignar, seguimientos y negociaciones, con registros reales, responsable, contexto y enlaces a acciones existentes. Sin números ornamentales, gráficos o datos inventados. Reportes conservan estadísticas cuando aportan información. Mantiene contraste, navegación teclado y adaptación móvil.
- Pruebas JS de bandejas, escape de contenido, enlaces, permisos previos y ausencia de patrón KPI; cache de shell actualizado. CI #33 pendiente; no se ha realizado revisión visual en navegador ni compilación nativa en este cambio. Main intacta.

## Fase 10E — Acceso específico del agente y compilación
- CI web #33 aprobado. Build Android #32 falló antes de compilar Java: sdkmanager no estaba en PATH. Workflow instala herramientas Android CLI en directorio de runner, configura ANDROID_HOME y licencias/SDK35, mantiene Gradle 8.9. Nueva compilación pendiente.
- POST /api/auth/agent-login emite sesión solo para advisor en workspace agency, con credenciales válidas. Admin e independiente rechazados sin cookie; login web sin cambio. Las sesiones son las mismas sesiones legacy y la autorización de expedientes sigue en backend; no es autenticación de dispositivo ni token con scope separado. Independiente conserva su web. Pruebas de permisos, cliente propio y revocación.
- Android usa endpoint dedicado, añade alta nativa de cliente propio, elimina recuento ornamental y captura selección de visita en hilo UI. Sin WebView. Sigue pendiente prueba de dispositivo, recuperación de audio y demás funcionalidades. Main intacta, sin recursos AWS nuevos. CI #34 pendiente.

## Fase 10F — Primera instalación Android
- Build Android #3 aprobado y APK debug instalado en Samsung del usuario. Captura confirma pantalla nativa; login no completado, servidor piloto todavía no desplegado, credenciales demo locales no son cuentas AWS. CI regresión #34 figura cancelado, no aprobado.
- Corrige máscara explícita de contraseña, evita restauración del campo, deshabilita botón durante acceso, reduce timeouts de acceso y comunica errores de respuesta/conexión. Build nuevo pendiente; no corrige por sí solo disponibilidad del servidor. No se crea infraestructura ni se modifica main.

## Fase 10G — Recuperación de audio nativo
- Android #4 y regresión del commit anterior aprobados. Cola de grabaciones privadas por inmobiliaria/asesor/visita/UUID, persistente tras reiniciar el proceso. Capturas finalizadas se marcan ready y se sincronizan manualmente desde Hoy o Cuenta o al detener en primer plano; capturas interrumpidas permanecen conservadas y pueden no ser reproducibles. No se promete grabación en segundo plano, recuperación de audio incompleto ni modo offline integral.
- Endpoint legacy POST /api/visits/{id}/agent-audio valida acceso, rol, borrador, consentimiento registrado, tamaño, contenedor básico M4A e identificador idempotente. Archivo privado exclusivo, no reemplaza audio previo; vincula el audio en transacción SQLite y permite reintento idéntico. Pruebas de permisos, consentimiento, repetición y conflicto. No equivale a validación completa de códec ni antivirus; no hay limpieza automática de huérfanos. No se expone AWS ni se toca main. CI nueva pendiente.

## Fase 10H — Cartera y agenda Android nativas
- Build y regresión de 10G aprobados (47244088911/47244088913); aún falta prueba de dispositivo con cortes reales.
- Alta y edición nativas de clientes propios: contacto, intención, tipo, presupuesto, moneda, dormitorios, zonas, preferencias y notas. Sin cambio de asesor ni permisos de administración. Agenda desde Hoy: alta/edición, selectores Android de fecha y hora, vínculos opcionales con cartera, tipos y estados de la API existente. Las pantallas usan API legacy autenticada; no almacenan datos de cartera offline. Bloquea apertura de revisión de hoja desde APK mientras existe audio local pendiente; el servidor no conoce ese estado local.
- No se ha desplegado ni modificado AWS, ni main. CI nueva pendiente. Pendientes: pruebas reales, documentos/fotos, edición comercial de oportunidades y hoja completa, Core v2 integrado, firma estable. No hay control de concurrencia optimista en estas rutas legacy.

## Fase 10I — Oportunidades y coincidencias nativas
- Regresión y Android de 10H aprobados (47244786334/47244786409). APK incorpora oportunidades propias agrupadas por etapa textual, alta/edición de cliente e inmueble asignados, valor, moneda y notas; confirmación explícita de cierre/descarte, sin cambio automático de inventario o facturación. Acceso desde jornada y expediente. Coincidencias del cliente mediante API existente, razones y criterios pendientes en texto sin puntuaciones ornamentales, limita render a cartera local autorizada. Sin cambios de permisos, sin WebView.
- Prueba de regresión para acceso cruzado a oportunidades, asignaciones prohibidas y cierre sin cambio de inmueble. Compilación y CI nuevas pendientes; falta prueba real de dispositivo. Aún usa API legacy, no Core v2 integrado. Sin recursos AWS ni cambios en main.

## Fase 10J — Adjuntos Android
- Regresión y Android 10I aprobados (47250881433/47250881466). Selector nativo ACTION_OPEN_DOCUMENT sin permiso de galería, PDF/JPEG/PNG/WebP, hasta 10 MiB, confirmación de autorización, listado de adjuntos de clientes, visitas e inmuebles visibles. Carga solo a clientes propios y visitas propias en borrador mediante endpoint nuevo, no a inmuebles. Reintento con mismo UUID mientras vive el proceso; no se promete cola de documentos persistente ni visor/descarga nativa en esta fase. Guardar notas antes de adjuntar a visita.
- Endpoint nuevo legacy restringido a asesor de inmobiliaria, verifica expediente, MIME/firma básica, tamaño y límite 30 archivos/100 MiB por expediente en esta ruta, escritura exclusiva y replay por UUID/hash, sin reemplazo. No es escaneo antivirus, ni validación integral del formato, ni cuota global; las rutas anteriores conservan sus reglas. Pruebas de acceso, formato, replay y visita confirmada. CI nueva pendiente, sin despliegue ni recursos AWS ni cambios en main.

## Fase 10K — Hoja de visita revisable
- CI 10J aprobado: 47257031419 y 47257031468. APK permite guardar hoja generada y modificaciones como borrador, editar los 13 campos, presupuesto/oferta/moneda/interés, validar fecha, aplicar preferencias al cliente o crear seguimiento mediante confirmación explícita. Vista de hoja confirmada de solo lectura. Cambiar transcripción descarta hoja antigua con aviso en APK; regenerar requiere confirmación. Etiqueta método automático versus IA cuando consta. No se garantiza exactitud del proveedor.
- Validación compartida legacy de hojas en escritura y confirmación: campos conocidos, listas acotadas, tipos, fechas, montos finitos positivos, interés/moneda permitidos; actualización de presupuesto exige moneda; no cambia moneda de cliente sin presupuesto. Seguimiento exige fecha y próximo paso. Confirmación transaccional, permisos actuales y pruebas de borrador/validación/confirmación. Puede rechazar hojas legacy malformadas que antes se admitían; revisar datos existentes antes de migrar. No hay control optimista ni integración Core v2 aún. CI nueva pendiente. AWS y main intactos.

## Fase 10L — Visor nativo privado
- CI 10K aprobado: regresión 47258333404 y Android 47258333402. Visor Android BitmapFactory/PdfRenderer, navegación de páginas, sin WebView ni exportación. HTTPS autenticado, MIME/longitud, máximo 10 MiB y render limitado. Caché privada temporal, limpieza al cerrar tras terminar tarea activa, limpieza de restos al iniciar y cierre al salir del primer plano; FLAG_SECURE. No es DRM, antivirus ni aislamiento de parser; PDF cifrado/inválido puede fallar. No garantiza revocación de bytes ya descargados.
- GET /api/files/{id}/agent-preview legacy valida rol, expediente, MIME, longitud y ubicación; pruebas de permisos y errores. No verifica hash legacy. CI nueva pendiente, falta dispositivo real e integración Core v2. Sin AWS ni cambios en main.

## Fase 10M — Transcripción sin reenvío ambiguo
- CI visor 10L aprobado (47259929338/47259929347). Backend legacy OpenAI persiste processing antes de enviar, reusa tareas completadas y activas, recupera queued en POST, marca procesamiento perdido o fallo de transporte como outcomeUnknown, conserva audio y no reenvía automáticamente. Fallos de preparación/rechazos explícitos permiten nuevo intento. Errores legacy sin clasificación se tratan conservadoramente como inciertos. Límite de admisión global 20 trabajos activos por proceso para nuevos trabajos; no es presupuesto monetario ni coordinación multiproceso. AssemblyAI mantiene comportamiento anterior. Pruebas simuladas de timeout, reinicio, reuso y errores.
- APK consulta una vez por interacción en vez de bloquear pantalla con sondeo de minutos. Recupera referencia de trabajo, muestra estado pendiente, requiere confirmación para sustituir notas/hoja y comprueba cambios antes de incorporar texto. La comparación y PATCH siguen siendo dos solicitudes legacy, no control de concurrencia atómico. No prueba real de proveedor, ni integración Core v2, ni despliegue. CI nueva pendiente; main y AWS intactos.
