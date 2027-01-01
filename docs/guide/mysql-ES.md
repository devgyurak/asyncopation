<!-- i18n: source=docs/guide/mysql.md source-sha256=7b5632cce215 -->
# MySQL y MariaDB

> **Decide primero sobre `kill_on_cancel`.** Está desactivado por defecto. Cuando un cliente se desconecta mientras su solicitud espera un bloqueo, la
> solicitud se cancela, pero la sentencia permanece en el servidor durante un máximo de 50 segundos (`innodb_lock_wait_timeout`), junto con
> su sesión. Con `"ASYNCOPATION": {"kill_on_cancel": True}`, Asyncopation termina esa sesión de inmediato, mediante una conexión
> más por proceso; déjalo desactivado detrás de un proxy. [Sentencias canceladas](#sentencias-canceladas) explica ambos casos.

## Qué se instala y qué driver ejecuta qué

| Código | Driver | Conexiones |
|---|---|---|
| `aq()`, `aobjects`, `asave()`, `async_atomic`, ... | asyncmy | el pool de Asyncopation |
| `Model.objects`, `migrate`, el admin, las vistas síncronas, los métodos `a*` del propio Django | mysqlclient | las de Django, una por hilo |

- **mysqlclient sigue instalado**, también en producción. Con `ENGINE = "django.db.backends.mysql"`, Django
  lo carga al iniciar, antes de cualquier consulta, porque definir modelos carga el backend. Asyncopation en sí nunca lo importa.
- Hay **un solo módulo de configuración y una sola entrada de `DATABASES`** para ambos. No busques un `ENGINE` de Asyncopation:
  no existe, y una imagen sin mysqlclient no se admite
  ([ADR-0008](../adr/0008-compile-only-wrapper-reachability.md)).
- **Dos conjuntos de conexiones** llegan al servidor. Por proceso worker y base de datos, prevé el `max_size` del pool,
  la conexión de `kill_on_cancel` si lo usas, y una por cada hilo que ejecute el ORM síncrono de Django
  (`CONN_MAX_AGE` decide cuánto tiempo vive). Un proceso que solo atiende vistas asíncronas con Asyncopation
  abre pocas de estas últimas. Suelen abrirlas las sesiones y la autenticación de Django;
  con [nuestro motor de sesiones](sessions-ES.md) y [nuestro backend](authentication-ES.md) quedan pocas.
- Una sentencia cancelada puede dejar su sesión en el servidor por un tiempo, así que deja margen en
  `max_connections` ([más abajo](#sentencias-canceladas)).

## Driver y opciones

`ENGINE` es `django.db.backends.mysql` para ambos servidores, o un backend del proyecto que es una subclase de él con
`ASYNCOPATION["engine"]` que nombra el motor canónico ([un backend de tu proyecto](setup-ES.md#un-backend-de-tu-proyecto)).
`pip install "django-asyncopation[mysql]"` instala asyncmy y `cryptography`, que necesita el inicio de sesión
`caching_sha2_password` predeterminado de MySQL 8.

Las `OPTIONS` se comparten con mysqlclient y se comprueban contra `asyncmy.connect`: una clave que solo conoce mysqlclient
lanza `ImproperlyConfigured`, y también un `binary_prefix` verdadero, que asyncmy acepta pero ignora. Los valores
se decodifican igual que con mysqlclient (`TIME` como `datetime.time`, las fechas cero como `None`).

**Tiempos límite de inicio de sesión.** `OPTIONS["connect_timeout"]` (segundos, 10 por defecto) limita cada conexión que abre
`setup()` -la primera conexión de sondeo y cada una de las `min_size`, de una en una- y la apertura que desencadena la primera
consulta de un proceso sin `setup()`. Cubre la conexión TCP y el handshake TLS, el saludo del servidor, el inicio de sesión,
las consultas de sesión de asyncmy (`sql_mode`, `init_command`, autocommit) y la consulta `mysql_server_data` del sondeo.
El plazo externo añade 50 ms para que el propio plazo TCP/TLS de asyncmy pueda vencer primero y lanzar
`django.db.OperationalError` número 2003 (`Can't connect to MySQL server ...`); si no, un saludo, inicio de sesión o
consulta estancados lanzan `django.db.OperationalError` número 2013 con un mensaje `Lost connection to MySQL
server ...` (con un servidor que acepta TCP y nunca responde, la conexión de Django lanza la misma clase y número
para el paquete inicial; Django no tiene límite para estancamientos posteriores). Un
handshake TLS estancado puede dar cualquiera de los dos números. `True` y `False` como valor lanzan `ValueError`. No cuenta
el tiempo de una función `ASYNCOPATION["password"]`; lo limita el `timeout` del pool (una llamada de
`OPTIONS["password_creator"]` sí cuenta). A diferencia del `connect_timeout` de Django, el límite también cubre
`init_command` y la consulta del sondeo: un `init_command` más lento que él ahora falla donde Django lo espera. Las consultas
posteriores a `setup()` no las limita `connect_timeout`; usa límites del servidor (`max_statement_time`,
`max_execution_time`, tiempos de espera de bloqueo) o `OPTIONS["read_timeout"]`, que limita cada respuesta del servidor.
Las conexiones que un pool abre más tarde (cuando crece o reemplaza una) las limita el `timeout` del pool;
de `connect_timeout` solo quedan los límites propios de asyncmy para la conexión TCP y el handshake TLS. Un inicio de sesión de `setup()` (o de la primera consulta de un proceso sin `setup()`) que falla
o se cancela aborta su transporte al instante, también tras TLS. asyncmy cierra de forma ordenada una conexión
fallida o cancelada que un pool abre después, así que por TLS un servidor silencioso puede conservarla hasta el
tiempo de espera de cierre (30 segundos).

**TLS:** asyncmy usa TLS solo si `OPTIONS` tiene `ssl`; mysqlclient lo usa siempre que el servidor lo ofrece. Entre hosts distintos, define
`"OPTIONS": {"ssl": {"ca": "/path/to/ca.pem"}}`, que ambos drivers aceptan. asyncmy verifica entonces el certificado y el nombre
del host. Esto no funciona con el certificado que MySQL genera para sí mismo: Python 3.13 y las versiones posteriores lo rechazan incluso con su
`ca.pem`. Para un servidor así, `{"ssl": {"verify_mode": False}}` cifra sin verificar, o bien instala en el servidor un certificado
adecuado. Sin un certificado verificado, alguien que pueda modificar el tráfico entre la aplicación y el servidor puede
averiguar la contraseña y leer los datos.

**Un inicio de sesión que envía la contraseña en texto plano**, como la autenticación IAM de AWS para RDS y Aurora y algunos inicios de sesión con LDAP o
PAM, necesita `ssl` con el certificado y el nombre del host verificados: para RDS, asigna a `ca` el paquete de certificados de AWS. Un socket Unix no necesita `ssl`.
De lo contrario, falla con el error 2059.

**Un charset distinto** del predeterminado `utf8mb4` va en `OPTIONS["charset"]`. **Nunca uses `SET NAMES` para ello**, tampoco en
`init_command`: los valores se escapan para el charset que conoce el driver, y con otro en el servidor, como `gbk`,
un valor puede ejecutarse como SQL.

Las opciones propias de Asyncopation tienen una clave aparte, porque Django pasa todas las claves de `OPTIONS` a `MySQLdb.connect`:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        # NAME, USER, PASSWORD, HOST ... como antes
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
            "kill_on_cancel": False,
        },
    }
}
```

| Opción del pool | |
|---|---|
| `min_size`, `max_size` | las conexiones que se mantienen abiertas y el máximo que puede haber |
| `timeout` | los segundos que una consulta espera una conexión antes de lanzar `OperationalError` |
| `max_waiting` | cuántas pueden esperar a la vez; 0 es sin límite |
| `max_idle` | los segundos que una conexión puede estar inactiva antes de reemplazarse; no es una vida total como el `max_lifetime` de PostgreSQL |

Estos son los valores por defecto. Con `CONN_HEALTH_CHECKS` se hace un ping a la conexión cada vez que el pool la presta, así que cada consulta fuera de una
transacción hace un viaje de ida y vuelta más; Django hace un ping una vez por solicitud.

`ASYNCOPATION["password"]` recibe una [función de contraseña asíncrona](setup-ES.md#contraseñas-desde-una-función) para cada conexión del pool, la primera
conexión y `kill_on_cancel`. Gana sobre `PASSWORD` y `OPTIONS["password"]`; `OPTIONS["password_creator"]` se rechaza junto a ella.
MySQL y MariaDB codifican las contraseñas como `latin1`, así que la función debe devolver texto que quepa en `latin1`; cualquier otro resultado lanza `ValueError` que nombra la función y `latin1`, nunca el valor.
asyncmy llama a la función bajo el lock del pool, así que una función lenta detiene cada préstamo del alias, incluso cuando las conexiones están inactivas;
una caché en la función lo evita.
Con una función de contraseña, un inicio de sesión que envía la contraseña en texto plano (autenticación IAM de AWS) todavía necesita `OPTIONS["ssl"]` que verifique
el servidor y su nombre de host, como se describe arriba. En un alias de PostgreSQL, `ASYNCOPATION` recibe solo `password` y `engine`; su pool se queda en
`OPTIONS["pool"]`.

## Sentencias canceladas

Una tarea se cancela por un timeout, por un `TaskGroup` que falla o por el handler ASGI de Django cuando el cliente se desconecta. asyncmy cierra
entonces la conexión, lo que cuesta una reconexión, y **el servidor continúa con la sentencia**. Este nota que la conexión está cerrada
la próxima vez que escribe en ella, así que una escritura o la espera de un bloqueo de fila se ejecuta hasta el final:

- La **espera de un bloqueo de fila** dura hasta que se concede el bloqueo o vence `innodb_lock_wait_timeout` (50 s por defecto). En MySQL, la
  espera de un bloqueo de metadatos dura hasta `lock_wait_timeout`; MariaDB lo nota en aproximadamente 1 s. Los bloqueos que
  tomó la transacción se mantienen hasta entonces.
- **`SLEEP()`** retorna en unos 5 s y `GET_LOCK()` en aproximadamente 1 s, pero la sentencia continúa: un `SLEEP()` por fila
  se sigue ejecutando para todas las filas restantes (medido en MySQL 8.4 y MariaDB 11.8).
- Una escritura cancelada **fuera de una transacción todavía puede confirmarse**.
- La sesión permanece hasta que termina la sentencia, así que el servidor puede tener más conexiones que `max_size`.

**Para acotar estas sentencias**, define un límite en el servidor mediante `OPTIONS["init_command"]`. El `max_statement_time` de MariaDB
(en segundos: `SET SESSION max_statement_time = 30`) se aplica a todas las sentencias. El `max_execution_time` de MySQL (en milisegundos)
se aplica solo a `SELECT`, así que acota las escrituras mediante sus esperas de bloqueo
(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

**Para detenerlas**, define `"kill_on_cancel": True`. Cuando una sentencia cancelada, un stream abandonado o un stream que no se leyó
a tiempo hasta el final cierra una conexión, el driver termina su sesión en el servidor con `KILL CONNECTION`. Una única tarea en segundo plano
lo envía por una conexión propia, aparte del pool; dentro de `async_atomic` se envía cuando se sale del bloque
más externo.

- Los bloqueos quedan libres cuando el servidor ha revertido la transacción. Una escritura cancelada se confirma solo si terminó
  antes de eso.
- Un KILL que no se envió se registra como WARNING en el logger `asyncopation.drivers.mysql`.
- **Déjalo desactivado detrás de un proxy o de un balanceador de carga.** El driver compara primero la identidad del servidor y desactiva la opción cuando
  detecta un proxy, pero no puede detectarlos todos.
- El usuario de la base de datos no necesita permisos adicionales. No le des `CONNECTION_ADMIN` ni `SUPER`: podría entonces terminar sesiones
  de otros usuarios.

**Margen en `max_connections`:** `max_size` por proceso y alias, más las cancelaciones por segundo multiplicadas por los segundos que una sentencia
cancelada continúa (hasta el timeout de espera de bloqueo). Con `kill_on_cancel`: más una, más las cancelaciones por segundo
multiplicadas por el tiempo del KILL y el rollback, normalmente menos de un segundo y más en escrituras grandes
([ADR-0003](../adr/0003-driver-contract.md) tiene mediciones).

## Streams que terminan antes de tiempo

`async for` sobre `aiterator()` lee del servidor mientras recorres el bucle. El protocolo de MySQL tiene que leer un resultado hasta el final antes de que la conexión
pueda ejecutar otra cosa, así que salir del bucle antes de tiempo tiene un costo. En resumen: **acota la consulta (con un slice, `LIMIT`)
cuando un bucle pueda detenerse antes, y cierra un generador que mantiene un stream en la tarea que lo itera**
(`async with contextlib.aclosing(gen()) as rows:`).

| Cómo termina el bucle | Fuera de una transacción | Dentro de una transacción |
|---|---|---|
| `break` | el resto se lee durante 5 s como máximo; después se reemplaza la conexión | el resto se lee, sin límite de tiempo |
| un error en el cuerpo del bucle | la conexión se reemplaza de inmediato | el resto se lee, sin límite de tiempo |
| el bucle se cancela | la conexión se reemplaza de inmediato | lo mismo, así que la transacción se pierde |

- Leer un resto grande tarda lo que tarde, y se registra una vez como WARNING en `asyncopation.drivers.mysql` después de 5 s.
- **El bloque más externo se revierte** con un stream todavía abierto: el ROLLBACK cierra la conexión en lugar de leer el
  resto. El servidor revierte cuando lo nota, y la siguiente consulta abre una conexión nueva.
- **Después de un error en el cuerpo del bucle**, la transacción se pierde si el servidor termina la lectura con un error que no sea su
  límite de tiempo por sentencia o `KILL QUERY`, como un deadlock o un timeout de espera de bloqueo. El error del bucle recibe una
  nota, y la siguiente sentencia del bloque lanza `TransactionManagementError`.
- **Mientras se cancela la tarea**, un stream que se cierra dentro de una transacción se lee durante 5 s como máximo; después la
  transacción se pierde (`OperationalError`). Eso incluye el código de limpieza en `except asyncio.CancelledError:` o `finally`, y
  una tarea que se tragó una cancelación sin `Task.uncancel()`. Así, cuando `asyncio.timeout` corta un bloque anidado y el bloque externo continúa, un resto
  que tarda más de 5 s en leerse hace perder la transacción externa. PostgreSQL cierra su cursor de
  inmediato, y el bloque externo se confirma.
- **Un generador que dejas sin cerrar** lo cierra más tarde el event loop, en otra tarea. El ROLLBACK más externo no
  espera a eso. Un COMMIT o un savepoint sí: 5 s como máximo cuando la tarea se está cancelando, y después
  `TransactionManagementError`; una cancelación durante la espera revierte de inmediato.
- Un **consumidor lento** puede perder su conexión por el `net_write_timeout` del servidor.

Con **`DISABLE_SERVER_SIDE_CURSORS`** el resultado se lee cuando se ejecuta la consulta, así que una consulta única no deja nada por leer. Un `CALL` todavía
lee sus demás resultados al cerrarse; un ROLLBACK cierra primero el stream, y tanto el ROLLBACK como un COMMIT y un savepoint esperan
a un stream que otra tarea está cerrando, sin límite de tiempo.

## Estado de la sesión

El estado que tú mismo estableces permanece en la conexión del pool cuando se devuelve: un `LOCK TABLES` sin
`UNLOCK TABLES`, un `SET SESSION`. El driver no lo rastrea. Pon los ajustes que necesitan todas las conexiones en
`OPTIONS["init_command"]`.
