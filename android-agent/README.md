# Nexo Agente — APK piloto Android

Primera carcasa Android (WebView) para reutilizar el CRM móvil por HTTPS.
No contiene servidor, claves ni datos de demostración; requiere conexión.
Origen fijo: https://app.chatgo.ia.bo (dominio previsto en deploy/LEEME.md,
no se ha verificado ni desplegado aquí). No apuntar a localhost.
La interfaz consume la API del CRM existente; no integra todavía nexo_api v2.
Los permisos se verifican en el backend. El APK no constituye un rol distinto:
usar exclusivamente cuentas de asesor en este dispositivo; una cuenta de
gerencia conservaría su rol. El panel web continúa disponible en navegador.

## Compilar
JDK 17, Gradle 8.9, Android SDK 35, Android Gradle Plugin 8.7.3.
Desde android-agent: gradle :app:assembleDebug :app:lintDebug.
GitHub Actions Nexo Agente Android genera Nexo-Agente-piloto.apk y SHA256SUMS.txt.
Descargar el artefacto ZIP de una ejecución exitosa, extraerlo e instalar
el APK en un Android 8+ de prueba. Solo debug, certificado de compilación
temporal; no publicar en Play Store ni usar con datos sensibles reales.
La firma debug puede cambiar entre runners y requerir reinstalación, que
elimina datos locales. Guardar/sincronizar audios antes de desinstalar.
Una versión comercial necesita firma de release estable y distribución
controlada. No subir el keystore ni sus contraseñas al repositorio.

## Seguridad y límites
HTTPS único, bloqueo HTTP/mixed content, validación TLS sin excepciones,
sin puente JavaScript nativo, cookies de terceros desactivadas, permisos
solo de micrófono para el origen autorizado, sin grabación en segundo
plano, sin ubicación, sin descargas nativas. Selector de documentos de
Android experimental (comprobar compatibilidad con WebView y content URI);
usar Chrome si no funciona. No se ha comprobado en dispositivo real.
WebView depende de su versión para MediaRecorder, IndexedDB y Service Worker.
No prometer grabación en segundo plano, notificaciones push ni modo offline
completo. La pantalla se mantiene encendida durante uso.
El APK debug se utiliza con usuarios y grabaciones consentidas de prueba.
No cargar datos reales hasta validar privacidad, consentimiento, seguridad,
recuperación, segregación de usuarios y firma de distribución.

## Prueba de aceptación
1. Configurar DNS y HTTPS del piloto en AWS, confirmar dominio y certificado.
2. Crear cuentas reales de prueba (no contraseñas demo) en servidor.
3. Instalar APK en dos Android, iniciar con diferentes cuentas de asesor.
4. Validar permisos, clientes, inmuebles, agenda y acceso denegado entre asesores.
5. Grabar 30–60 s de audio consentido, guardar, transcribir con proveedor
   configurado y generar hoja; revisar y confirmar. Probar rechazo de micrófono
   y pérdida de conectividad, recuperación en primer plano.
6. Gerencia en Chrome/PC confirma la visita y su trazabilidad.
7. Probar salida/login, reinicio, subida de documento, teclado, rotación y
   certificado incorrecto. Si una función WebView falla, usar web móvil
   como contingencia, no desactivar seguridad.
