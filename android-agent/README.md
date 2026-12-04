# Nexo Agente — Android nativo

App Android Java con vistas nativas y MediaRecorder. Sin WebView ni navegador
embebido. Conecta únicamente con https://app.chatgo.ia.bo mediante API del CRM
existente; requiere un servidor HTTPS válido, aún no desplegado. Sesión en
memoria: inicia sesión al abrir de nuevo. El endpoint /api/auth/agent-login acepta únicamente asesores de inmobiliaria (agency); el backend conserva la autoridad sobre permisos y registros.
Gerencia trabaja desde la web del mismo servidor. PostgreSQL/S3 v2 todavía no
están integrados con estas interfaces.

## Compilar y probar
JDK 17, Gradle 8.9, SDK 35, AGP 8.7.3. Desde android-agent:
gradle :app:assembleLegacyDebug :app:lintLegacyDebug. GitHub Actions prepara un ZIP con
Nexo-Agente-piloto.apk y SHA256SUMS.txt si el build termina correctamente.
Firma debug temporal; no es distribución comercial. Usar Android 8+ y cuentas
de prueba. No enviar audio sin autorización de participantes.
No hay grabación en segundo plano: detener antes de salir. La grabación se
guarda en almacenamiento privado antes de enviar. Recuperación tras cierre del
proceso y reintento idempotente de carga aún pendientes; no desinstalar si
hay audio pendiente. Usar datos ficticios, no clientes reales. Validar permisos,
red móvil, audio, transcripción, revisión y confirmación, cambio de cuenta,
reinicio y acceso cruzado desde dos celulares. No hay modo offline completo,
ni fotografías/documentos nativos, ni todas las operaciones del CRM aún. Alta básica de cliente propio disponible.
Para producción, completar funcionalidad, recuperación, seguridad, pruebas
de dispositivo y firma release estable.

## Variante Core v2 (clientes, visitas, agenda y oportunidades)
Compilar con gradle :app:assembleCoreV2Debug :app:lintCoreV2Debug.
Artefacto independiente Nexo-Agente-CoreV2-prueba.apk, ID bo.ia.chatgo.nexo.agent.corev2.
No reemplaza el APK existente. Usa únicamente rutas /api/v2 de HTTPS en el dominio
previsto app.chatgo.ia.bo. No hay servidor Core v2 desplegado ni proxy TLS probado.
No habilitar exposición pública del servicio loopback experimental para probarlo.
Para una futura prueba controlada se requiere un entorno TLS privado autorizado y
cuentas ficticias, PostgreSQL migrado, NEXO_LAB_AGENT_AUTH=1 y permisos de lector.
La variante todavía no graba; adjunta PDF y fotografías de clientes mediante la API de media verificada, crea clientes, edita datos de contacto y crea/edita borradores de visitas sin evidencia, actividades de agenda y oportunidades, con revisión e idempotencia; no usa SQLite,
no incluye WebView y no conserva credenciales ni cartera en disco. Consulta en páginas
de 25, verifica identidad y asignación, elimina la vista al ir a segundo plano.
Los IDs de páginas no son una instantánea global: actualizar si cambian asignaciones.
Las etiquetas de visitas/operaciones son básicas hasta incorporar relaciones v2.
No instalar para trabajar con clientes reales. Ambas variantes usan firma debug.
