# Core v2 — instalación privada de piloto

La configuración anterior `deploy/compose.yaml` usa SQLite. No usarla para Core v2.
Este procedimiento prepara PostgreSQL y la primera agencia, **no habilita producción**.

- Instancia Linux dedicada o entorno aislado; PostgreSQL 16 en red privada/loopback. No abrir 5432 ni 8081 a Internet.
- Instalar dependencias fijadas de requirements-api.txt y requirements-postgres-migration.txt en venv.
- Base nueva dedicada (por ejemplo nexo_core) y cluster dedicado sin roles Nexo previos. Crear base desde el operador local de PostgreSQL. Mantener API/workers apagados.
- NEXO_MAINTENANCE_DSN debe existir únicamente en entorno privado del operador. No escribir contraseña en historial, repositorio o chat.
- Ejecutar `python scripts/bootstrap_core.py migrate --database nexo_core --confirm-stopped`. Registra hashes de migraciones y rechaza bases existentes sin historial. No restaura ni importa SQLite. Para importaciones previas diseñar procedimiento de adopción verificada por separado.
- Ejecutar `python scripts/bootstrap_core.py first-agency --database nexo_core --confirm-stopped`. Pide clave en terminal. Agencia restringida y sin IA hasta configurar límites reales por operador.

## Rol de API

En psql del operador del cluster dedicado, crear un login separado:
```sql
CREATE ROLE nexo_api_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT nexo_client_writer, nexo_authenticator TO nexo_api_runtime;
```
Usar el comando interactivo de psql `\password nexo_api_runtime` para definir su contraseña; restringir CONNECT de la base a roles autorizados según la configuración local. No usar el login propietario en API. No conceder nexo_market_public ni roles workers hasta habilitar sus servicios y revisar permisos.

## Verificación privada

Configurar NEXO_LAB_POSTGRES_DSN para el login de API; NEXO_LAB_CLIENT_WRITES=1, NEXO_LAB_AGENT_AUTH=1, NEXO_LAB_MANAGER_AUTH=1. Ejecutar python -m nexo_api en loopback. Comprobar /healthz y /readyz localmente. Core v2 aún no admite NEXO_DEPLOYMENT=1 ni tráfico externo; **no quitar esa protección ni redirigir el dominio todavía**.

Pendientes: configuración de runtime productivo, servicio systemd, HTTPS y host permitido, frontend gerencia y APK, control de abuso, restauración de medios y claves, prueba integral. El operador debe aprobar cupos antes de habilitar escritura comercial. No activar OpenAI ni almacenamiento de pago hasta validar sus límites. No ejecutar migraciones sobre una base activa sin respaldo y ventana de mantenimiento.

## Servicio privado persistente (systemd)

Usar el checkout de nexo-v2 en /opt/nexo-core, propiedad de un operador (no editable por el servicio). Crear usuario de sistema sin shell `nexo-core` y venv en esa ruta. Con el servicio detenido, ejecutar bootstrap otra vez para conceder lectura del historial de migraciones al rol lector. No usar el entorno del operador en systemd.

```sh
sudo install -d -m 0700 /etc/nexo-core
sudo install -m 0600 deploy/core-private.env.example /etc/nexo-core/private.env
sudoedit /etc/nexo-core/private.env
sudo install -m 0644 deploy/nexo-core-private.service /etc/systemd/system/nexo-core-private.service
sudo systemctl daemon-reload
sudo systemctl enable --now nexo-core-private
sudo systemctl status nexo-core-private --no-pager
curl --fail --max-time 5 http://127.0.0.1:8081/healthz
curl --fail --max-time 5 http://127.0.0.1:8081/readyz
```

Completar DSN con el login limitado y generar clave privada aleatoria (por ejemplo `openssl rand -hex 32`, no compartirla). No abrir el puerto. Para pruebas remotas, túnel SSH local: `ssh -N -L 8081:127.0.0.1:8081 ubuntu@IP_REAL`. El endpoint CRM requiere Basic más sesión; la APK y el frontend definitivo no están conectados a este entorno. Las cookies Secure requieren HTTPS para uso normal de navegador. Health/ready son comprobaciones locales, no una prueba completa de login.

La unidad aplica reinicio ante fallos y límites del proceso; preflight verifica destino, privilegios y hashes. No inicia workers, marketplace ni S3. No es un servicio público. Para migrar: detener unidad, respaldo, actualizar código y dependencias, ejecutar bootstrap como operador, reiniciar y verificar salud. No ejecutar `install` del ejemplo de entorno sobre un archivo ya configurado (conservar secretos).
