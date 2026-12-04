# Nexo Agente — Android nativo

App Android Java con vistas nativas y MediaRecorder. Sin WebView ni navegador
embebido. Conecta únicamente con https://app.chatgo.ia.bo mediante API del CRM
existente; requiere un servidor HTTPS válido, aún no desplegado. Sesión en
memoria: inicia sesión al abrir de nuevo. El endpoint /api/auth/agent-login acepta únicamente asesores de inmobiliaria (agency); el backend conserva la autoridad sobre permisos y registros.
Gerencia trabaja desde la web del mismo servidor. PostgreSQL/S3 v2 todavía no
están integrados con estas interfaces.

## Compilar y probar
JDK 17, Gradle 8.9, SDK 35, AGP 8.7.3. Desde android-agent:
gradle :app:assembleDebug :app:lintDebug. GitHub Actions prepara un ZIP con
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
