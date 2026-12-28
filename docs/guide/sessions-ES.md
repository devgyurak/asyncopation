<!-- i18n: source=docs/guide/sessions.md source-sha256=e41271772821 -->
# Sesiones

Las sesiones en base de datos de Django (`django.contrib.sessions.backends.db`) se leen y se escriben con el ORM de Django. Una vista asíncrona que las usa necesita un hilo
y una segunda conexión a la base de datos, incluso cuando todas sus demás consultas se ejecutan en Asyncopation. Este motor las mantiene en las conexiones de Asyncopation:

```python
# settings.py
SESSION_ENGINE = "asyncopation.sessions.db"
```

```python
async def add_to_cart(request, pk):
    cart = await request.session.aget("cart", [])
    await request.session.aset("cart", [*cart, pk])
    return JsonResponse({"items": len(cart) + 1})
```

`"django.contrib.sessions"` se queda en `INSTALLED_APPS` y el `SessionMiddleware` de Django en `MIDDLEWARE`. La tabla, las filas y las cookies son las de Django:
las sesiones que ya existen continúan, y puedes volver al motor de Django en cualquier momento. Las vistas síncronas y el admin leen la sesión como antes, en la conexión de Django.

Con [`asyncopation.asgi.get_asgi_application()`](setup-ES.md#configuración), una sesión modificada se guarda al final de la solicitud sin un hilo, también después de una vista síncrona, salvo que
[algo de tu proyecto](#cuándo-se-guarda-la-sesión-en-un-hilo) participe en ello. Con el
handler de Django el motor también funciona, pero ese guardado se ejecuta en un hilo, en la conexión de Django.

## Qué debes saber

- **Usa los métodos con `a`** en las vistas asíncronas: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]` lanza
  `SynchronousOnlyOperation` cuando tiene que cargar la sesión, igual que con el motor de Django.
- **Lo que `await request.session.asave()` escribe en un bloque pertenece al bloque**, pero revertirlo no cambia `request.session`. Conserva tus cambios, y el final de la solicitud
  los guarda de nuevo, igual que guarda lo que cambió `aset()`. Si el bloque le dio a la sesión una clave nueva, con
  `acycle_key()` o con el [inicio de sesión](authentication-ES.md) de un visitante, la fila de esa clave ya no existe, y guardarla al final de la solicitud responde con el estado 400. Ambas cosas ocurren también con el motor
  de Django y `transaction.atomic()`: [abre la sesión de nuevo](#después-de-revertir). En un bloque `async_atomic()`, el motor de Django lanza `TransactionEscapeError` cuando guarda.
- **Un cliente que se desconecta** cancela la solicitud y, con ella, un guardado de la sesión que todavía no se confirmó. La fila conserva entonces sus datos anteriores. Un guardado en un hilo continúa, igual que con el
  motor de Django.
- **Señales.** En `await request.session.asave()` los receptores del modelo de sesión se ejecutan como en cualquier [`asave()`](writing-ES.md):
  - uno síncrono de `pre_save` o `post_save`, en la conexión de Django, fuera de la transacción del guardado. Una escritura con el ORM de Django lanza
    `TransactionEscapeError`, y un `on_commit()` de Django no espera a la sesión. Uno asíncrono que consulta la misma base de datos con Asyncopation lanza `ConcurrentQueryError`.
  - `pre_init` y `post_init` se envían mientras se crea la instancia, antes de esa transacción, también cuando se lee o se elimina una sesión. Un receptor síncrono se ejecuta en el event loop, donde una consulta
    con el ORM de Django lanza `SynchronousOnlyOperation`. Uno asíncrono lanza `NotImplementedError`: usa el motor de Django si tu proyecto tiene un receptor así.
- **Los mensajes y `CSRF_USE_SESSIONS`** siguen usando la sesión en un hilo, en la conexión de Django.
- `await request.auser()` lee al usuario con el ORM de Django, salvo que el usuario haya iniciado sesión con el [backend de autenticación de Asyncopation](authentication-ES.md).
- `manage.py clearsessions` funciona como antes. En código asíncrono: `await SessionStore.aclear_expired()`.
- El motor `cached_db` de Django queda como está.
- Crea una subclase del store para cambiarlo; no apliques parches a sus métodos ni a los de Django: `asave()` no llama a un `save()` parcheado.

## Después de revertir

Para volver a la sesión tal como está guardada, ábrela de nuevo. Eso recupera solo sus datos y su clave: después de un inicio de sesión en el bloque, `request.user` y `request.auser()` siguen dando
el usuario que inició sesión. También se pierden los cambios anteriores al bloque que no se guardaron: guárdalos con
`await request.session.asave()` antes del bloque.

```python
key = request.session.session_key
try:
    async with async_atomic():
        await request.session.acycle_key()
        await place_order(request)
except OutOfStock:
    request.session = type(request.session)(key)
    request.session.accessed = True  # la respuesta puede depender de ella: `Vary: Cookie`
```

## Cuándo se guarda la sesión en un hilo

Solo se guarda sin un hilo una sesión que es de Django en todas sus partes. Igual que con el motor de Django, la guarda un hilo cuando tu proyecto tiene

- un motor de sesiones propio, también una subclase de este, un modelo de sesión propio o un manager propio en el `Session` de Django;
- un `SESSION_SERIALIZER` distinto del predeterminado de Django;
- un receptor de `pre_save`, `post_save`, `pre_init` o `post_init` para el modelo de sesión, también uno conectado para todos los modelos;
- un paquete que reemplaza `SessionMiddleware.process_response`, por ejemplo para trazarlo.

Con este motor o una subclase de él, las lecturas y `await request.session.asave()` en tus vistas siguen ejecutándose en las conexiones de Asyncopation. Un serializador propio se ejecuta ahí en el event loop, igual que con los métodos asíncronos de Django: si su
`loads()` falla, por ejemplo porque consulta la base de datos, la sesión queda vacía, y un `asave()` la guarda así.

## Un motor de sesiones propio

Una subclase que sobrescribe un método síncrono necesita también el asíncrono correspondiente:

```python
# shop/sessions.py, con SESSION_ENGINE = "shop.sessions"
from asyncopation.sessions.db import SessionStore as DatabaseSession


class SessionStore(DatabaseSession):
    @classmethod
    def get_model_class(cls):
        from shop.models import ShopSession

        return ShopSession

    def create_model_instance(self, data):
        return self.with_account(super().create_model_instance(data), data)

    async def acreate_model_instance(self, data):
        return self.with_account(await super().acreate_model_instance(data), data)

    def with_account(self, obj, data):
        obj.account_id = data.get("_auth_user_id")
        return obj
```

Al final de una solicitud, los métodos síncronos guardan la sesión, [en un hilo](#cuándo-se-guarda-la-sesión-en-un-hilo).
Tus métodos asíncronos los usan `await request.session.asave()` y las lecturas. Estas parten del QuerySet del manager del modelo: no se llama a un `get()` del propio manager, así que
defínelo en la clase QuerySet ([cómo hacerlo](reading-ES.md#clases-queryset-con-su-propio-count-o-get)).

`create_model_instance()` y su equivalente asíncrono devuelven una instancia de `self.model`, no de otra clase.

`await request.session.asave()` no usa tus métodos síncronos, igual que en Django, y rechaza un modelo que sobrescribe `save()` sin un [`asave()`](writing-ES.md#modelos-que-sobrescriben-save),
o un paso de él como `save_base()`.

## En las pruebas

`RollbackTestCase` también revierte las sesiones. Su `self.async_client` guarda la sesión de una solicitud en la transacción de la prueba. Con `rolled_back()` usa
`asyncopation.testing.AsyncClient`, porque el cliente de Django guarda en la conexión de Django, lo que ahí lanza `TransactionEscapeError` ([pruebas](testing-ES.md)).
[Tu propio motor](#un-motor-de-sesiones-propio), un modelo, un serializador o un receptor no envían aquí la sesión a un hilo: se guarda con los métodos asíncronos. Hay algunas cosas que no pueden funcionar ahí:

- **El código síncrono que es el primero en cargar una sesión guardada, o que elimina una**, lanza `TransactionEscapeError`, porque la conexión de Django no ve las sesiones de la prueba: una vista síncrona, los mensajes en la
  sesión, `CSRF_USE_SESSIONS` o `flush()`. Si el código asíncrono carga antes la sesión, por ejemplo con `await request.session.aget("cart")`, el código síncrono puede leer y cambiar lo que se cargó.
  Un visitante sin sesión no es un problema: el código síncrono puede iniciar una, y se guarda con los métodos asíncronos.
- Un motor que sobrescribe un método síncrono sin el asíncrono correspondiente, o algo que no tiene versión asíncrona, como `encode()`, lanza `TransactionEscapeError` cuando se guarda la sesión.
  Lo mismo ocurre con un paquete que reemplaza `SessionMiddleware.process_response`.
- Un receptor asíncrono de `pre_init` o `post_init` lanza `NotImplementedError`.
- Un serializador propio se ejecuta en el event loop. Si su `loads()` necesita un hilo, la sesión queda vacía, y al guardarla se guarda así.

**El `TestCase` de Django no funciona con este motor y vistas asíncronas.** La sesión que guardan `self.client.force_login(user)` o `self.client.session` está en la transacción
abierta de la conexión de Django. Una vista asíncrona la lee en la nuestra y no la encuentra: el usuario es anónimo. Antes de `asyncopation.configure()` la vista lanza
`ImproperlyConfigured`.

**Las pruebas con un inicio de sesión** usan [`RollbackTestCase`](authentication-ES.md#en-las-pruebas), o `TransactionTestCase` con `asyncopation.configure()`, `await self.async_client.aforce_login(user)` y el `pools()` de la
[página de pruebas](testing-ES.md#con-transactiontestcase), o el motor de Django en los settings de las pruebas. Con el `self.client` síncrono nadie cierra el pool que
abrió la vista, y PostgreSQL se niega entonces a eliminar la base de datos de prueba.
