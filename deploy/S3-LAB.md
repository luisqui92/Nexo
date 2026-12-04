# S3 privado — laboratorio Nexo

No ejecutar contra datos de clientes. No se crea ningún recurso desde el código.
Usar un bucket general purpose dedicado, en una cuenta/región autorizada, con
Block Public Access (las cuatro opciones), Object Ownership Bucket owner enforced,
cifrado SSE-S3, HTTPS obligatorio y sin reglas de expiración sobre private/.
No activar hosting web, ACL públicas ni URLs prefirmadas.
Mantener bucket y backend fijos por base de datos; cambiar de backend necesita
una migración de bytes verificada, no solo cambiar variables.

## Permisos del rol de aplicación

Ejemplo de política IAM, sustituir NOMBRE-BUCKET:

```json
{
 "Version":"2012-10-17",
 "Statement":[{
  "Effect":"Allow",
  "Action":["s3:PutObject","s3:GetObject"],
  "Resource":"arn:aws:s3:::NOMBRE-BUCKET/private/*"
 }]
}
```

No conceder DeleteObject, DeleteObjectVersion, ListBucket, cambios de políticas
ni configuración del bucket. HeadObject utiliza GetObject. Configurar además
una política de bucket que deniegue escrituras sin If-None-Match: *, sin SSE-S3,
y tráfico no TLS. Impedir escrituras no condicionadas y borrado por otros roles
operativos; administradores de infraestructura siguen siendo una frontera de
confianza. Revisar política con IAM Access Analyzer antes del piloto.
Documentación oficial: https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html
y https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html

## Ejecución explícita

Instalar requirements-api.txt, requirements-postgres-migration.txt y
requirements-storage.txt. Configurar credenciales AWS temporales por rol de
instancia o cadena estándar; no guardar claves en código ni en navegador.
NEXO_LAB_POSTGRES_DSN (BD exclusiva de laboratorio, migraciones hasta 0019),
NEXO_LAB_CLIENT_WRITES=1, NEXO_LAB_S3_ENABLE=1,
NEXO_LAB_S3_BUCKET, NEXO_LAB_S3_OWNER (12 dígitos), NEXO_LAB_S3_REGION.
Ejecutar python -m nexo_api (solo loopback). No usar NEXO_DEPLOYMENT=1.

El adaptador realiza PutObject único con checksum SHA-256 y IfNoneMatch=*,
seguido por HeadObject con ChecksumMode=ENABLED, comprueba longitud/checksum/SSE.
Un 412 requiere comprobar el objeto existente; cualquier otro error falla sin
reintento automático del SDK. No crea URLs públicas ni descarga a usuarios.
La pérdida de conexión puede dejar un objeto privado huérfano; no borrar
automáticamente. No hay cuota acumulada, reconciliación ni antivirus.
Los timeouts del SDK son de conexión/lectura, no un deadline total de transferencia.
No se ha hecho una prueba AWS real; los tests Stubber verifican contrato SDK.
