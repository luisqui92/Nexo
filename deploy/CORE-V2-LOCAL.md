# Nexo Core v2 en localhost (Windows o Linux)

No usa AWS, S3, OpenAI ni el Compose de SQLite. Docker Compose v2 debe estar instalado y abierto. Python 3.12 y Git en la PC. Usar el repositorio nexo-v2, no main.

## Windows CMD

```bat
git clone -b nexo-v2 https://github.com/luisqui92/Nexo.git
cd Nexo
py -3.12 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements-api.txt -r requirements-postgres-migration.txt
python scripts/local_core.py setup
python scripts/local_core.py start
```

Si ya tenés un checkout actualizado de la rama, no volver a clonar. Si hay cambios propios, no sobrescribirlos. En Linux usar python3.12 y source .venv/bin/activate.

Setup genera tres claves aleatorias en .env.nexo-local, ignorado por Git. No compartir ese archivo; en Windows proteger la carpeta con permisos NTFS de tu usuario. PostgreSQL escucha solo en 127.0.0.1:55432; API en 127.0.0.1:8081. La primera agencia se crea interactivamente, con 20 asesores y 10.000 clientes/inmuebles de prueba; sin IA, audio de pago, S3 ni marketplace. No son planes comerciales. No reutilizar datos sensibles reales.

Comprobar desde otra terminal:
```bat
curl http://127.0.0.1:8081/healthz
curl http://127.0.0.1:8081/readyz
```

Ambos deben responder {"ok":true}. No hay interfaz Gerencia Core v2 todavía. La API privada requiere Basic y sesión; no enviar claves por chat. No redirigir el dominio a localhost, ni abrir puertos. La APK actual sigue con URL HTTPS de producción y no se conecta a este localhost del PC; su variante de pruebas se hará por separado.

Parar API con Ctrl+C. Para parar base sin borrar datos: python scripts/local_core.py stop-db. Para volver a arrancar base y revisar migraciones, con API detenida, ejecutar setup otra vez y después start. El volumen persistente se conserva. No ejecutar down -v ni borrar .env.nexo-local. El bootstrap rechaza esquemas no registrados. Si falla tras crear agencia pero antes de habilitar cupos, revisar el plan con operador local: no cambiar cupos de una agencia existente automáticamente.

Docker descarga imagen oficial y pip dependencias; se necesita Internet para la instalación inicial. No requiere créditos ni recursos de nube.
