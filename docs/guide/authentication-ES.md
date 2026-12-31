<!-- i18n: source=docs/guide/authentication.md source-sha256=9a125bc5420b -->
# Autenticación

Django lee el usuario de una solicitud, y los permisos de un usuario, con su propio ORM. Una vista asíncrona que los pide necesita un hilo y una segunda conexión a la base de
datos, y un inicio de sesión dentro de `async_atomic()` lanza `TransactionEscapeError`. Este backend ejecuta las mismas consultas en las conexiones de Asyncopation:

```python
# settings.py
AUTHENTICATION_BACKENDS = [
    "asyncopation.auth.backends.ModelBackend",
    "django.contrib.auth.backends.ModelBackend",  # para las sesiones que ya existen, ver abajo
]
SESSION_ENGINE = "asyncopation.sessions.db"
```

El [motor de sesiones](sessions-ES.md) va con él: una solicitud lee su sesión antes que su usuario. `"asyncopation"` y `"django.contrib.auth"` están en `INSTALLED_APPS`,
y los middlewares de Django se quedan en `MIDDLEWARE`.

```python
from asyncopation.auth import alogin
from django.contrib.auth import aauthenticate, alogout


async def sign_in(request):
    user = await aauthenticate(
        request, username=request.POST["name"], password=request.POST["password"]
    )
    if user is None:
        return JsonResponse({"error": "wrong name or password"}, status=401)
    await alogin(request, user)
    return JsonResponse({"user": user.username})


async def books_to_edit(request):
    user = await request.auser()
    if not await user.ahas_perm("shop.change_book"):
        raise PermissionDenied
    return JsonResponse({"books": await Book.aobjects.acount()})


async def sign_out(request):
    await alogout(request)
    return JsonResponse({})
```

Solo `alogin()` se importa de Asyncopation. El de Django también funciona, pero escribe `last_login` en la conexión de Django. Todo lo demás son funciones de Django, que llaman al backend del setting.
Las vistas síncronas, `authenticate()` y el admin funcionan como antes.

## Las sesiones que ya existen

Una sesión indica el backend con el que se inició, y Django cierra la sesión de un usuario cuyo backend ya no está en `AUTHENTICATION_BACKENDS`. Por eso, conserva la entrada de Django detrás de la nuestra, como arriba: los nuevos inicios de sesión reciben
la nuestra, y quien ya tiene una sesión iniciada la conserva. Mientras ambas están en la lista, una contraseña incorrecta se comprueba dos veces, la segunda con el
backend de Django: en un hilo y en su conexión.

Quitar más adelante la entrada de Django cierra la sesión de los usuarios cuyo último inicio de sesión fue anterior al cambio. Una sesión se prolonga con cada guardado, así que no hay una fecha a partir de la cual no quede ninguna. Para trasladar las sesiones en su lugar,
reescribe la entrada mientras ambas están en la lista, en un middleware o en una vista que visiten todos los usuarios:

```python
async def move_session(request):
    if (
        await request.session.aget("_auth_user_backend")
        == "django.contrib.auth.backends.ModelBackend"
    ):
        await request.session.aset("_auth_user_backend", "asyncopation.auth.backends.ModelBackend")
```

Hasta entonces, una sesión conserva el backend con el que se inició: `await request.auser()` de un usuario que inició sesión con el de Django sigue ejecutándose en un hilo. El camino de vuelta es el mismo: conserva nuestra entrada detrás de la de Django.

## Qué debes saber

- **`await request.auser()`**, no `request.user`. Este último lanza `SynchronousOnlyOperation` en una vista asíncrona, también después de `auser()`: cada uno tiene su propia caché.
- **Los hashes de las contraseñas se calculan en un hilo**, porque un hash son algunas décimas de segundo de trabajo, y todas las demás solicitudes tendrían que esperarlo. Ahí no se ejecuta ninguna consulta. Un hash desactualizado también se
  vuelve a calcular en un hilo, mientras que Django bloquea el event loop.
- **`aauthenticate()` en un bloque** retiene la conexión del bloque durante el tiempo del hash. Llámalo antes de `async_atomic()`.
- **`last_login`** se escribe al final, después de los receptores de `user_logged_in`. Cuando uno de ellos lanza una excepción, no se escribe. Un receptor síncrono se ejecuta en un hilo, y lo que escribe con el ORM de Django
  no forma parte de un bloque abierto: ahí lanza [`TransactionEscapeError`](transactions-ES.md).
- **Un inicio de sesión en un bloque que se revierte** se deshace, pero `request.session` conserva su clave: [abre la sesión de nuevo](sessions-ES.md#después-de-revertir).
- **`@login_required` y `@user_passes_test` con una función síncrona** llaman a su comprobación en un hilo, también en una vista asíncrona. `@permission_required` no. En su lugar, usa `await request.auser()` en la vista.
- **Una clave foránea del usuario** no se carga al acceder a ella, como en todo objeto que carga Asyncopation: `await afetch(user, "company")`.
- `RemoteUserBackend`, `with_perm()` y `acreate_user()` siguen siendo los de Django. `await aq(backend.with_perm("shop.change_book")).alist()` ejecuta el segundo en nuestra conexión.

## Un modelo de usuario o un backend propio

- El usuario se busca con el manager predeterminado de `AUTH_USER_MODEL`. Se llama a un `aget_by_natural_key()` de tu manager, y también a un `acheck_password()` de tu modelo de usuario. Cuando este llama a `super()`, Django
  vuelve a calcular un hash desactualizado en el event loop. Lo guarda en su propia conexión, lo que lanza `TransactionEscapeError` en un bloque, salvo que el modelo sea un
  [`AsyncModel`](writing-ES.md#asyncmodel-los-nombres-de-django) o tenga un `asave()` propio. Pon ese código [en el backend](#código-alrededor-de-la-comprobación-de-una-contraseña).
- `aauthenticate()` y `alogin()` rechazan un modelo de usuario que sobrescribe `save()` sin un [`asave()`](writing-ES.md#modelos-que-sobrescriben-save), porque un inicio de sesión guarda el usuario. `manage.py check` lo indica
  (`asyncopation.W003`).
- Django informa de un `USERNAME_FIELD` que no es único como error solo con su propio backend. Con el nuestro, solo o con el de Django, es el mismo error (`auth.E003`), junto a la advertencia de Django (`auth.W004`). Con una subclase u otro backend en la lista solo aparece la advertencia.
- Crea una subclase del backend para cambiar `user_can_authenticate()`, `_get_user_permissions()` o `_get_group_permissions()`; los dos últimos devuelven un QuerySet.
- **Un backend que rechaza usuarios va solo en la lista.** Django pregunta al siguiente backend cuando uno dice que no, así que un `ModelBackend` detrás de `MembersOnly` deja entrar a quien `MembersOnly` rechaza. Una subclase tiene su propia
  ruta, así que las sesiones de la clase a la que reemplaza terminan.

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend


class MembersOnly(ModelBackend):
    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and user.is_member
```

### Código alrededor de la comprobación de una contraseña

Para contar los inicios de sesión fallidos, por ejemplo, sobrescribe `aauthenticate()` en una subclase del backend, no `acheck_password()` en el modelo de usuario. Así el hash sigue calculándose en un hilo y se guarda en la conexión de Asyncopation:

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend
from django.contrib.auth import get_user_model
from django.views.decorators.debug import sensitive_variables


class CountsFailures(ModelBackend):
    @sensitive_variables("password")
    async def aauthenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(get_user_model().USERNAME_FIELD)
        user = await super().aauthenticate(request, username=username, password=password, **kwargs)
        if user is None and username is not None and password is not None:
            await LoginFailure.aobjects.acreate(username=username)
        return user
```

El admin y las vistas síncronas llaman a `authenticate()`: sobrescríbelo también si deben contar.

## En las pruebas

En un `RollbackTestCase`, y con `asyncopation.testing.AsyncClient` en `rolled_back()`, un inicio de sesión también se revierte:

```python
from asyncopation import aq
from asyncopation.testing import RollbackTestCase
from django.contrib.auth import get_user_model


class EditTests(RollbackTestCase):
    async def test_only_with_permission(self):
        user = await aq(get_user_model().objects).acreate(username="ann")
        await self.async_client.aforce_login(user)
        response = await self.async_client.get("/books/edit/")
        self.assertEqual(response.status_code, 403)
```

`acreate_user()` escribe en la conexión de Django y ahí lanza `TransactionEscapeError`. Para un usuario con contraseña: `acreate(username="ann", password=make_password("secret"))`, y
`await self.async_client.alogin(username="ann", password="secret")`.

En los settings de estas pruebas, pon solo nuestro backend en la lista. Después de una contraseña incorrecta, Django pregunta también a su propio backend, que no ve los usuarios de la prueba y emite una
`TransactionEscapeWarning`.
