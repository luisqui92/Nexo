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
