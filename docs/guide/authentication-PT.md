<!-- i18n: source=docs/guide/authentication.md source-sha256=9a125bc5420b -->
# Autenticação

O Django lê o usuário de uma requisição, e as permissões de um usuário, com o próprio ORM. Uma view assíncrona que os solicita precisa de uma thread e de uma segunda conexão com o banco de
dados, e um login dentro de `async_atomic()` lança `TransactionEscapeError`. Este backend executa as mesmas consultas nas conexões do Asyncopation:

```python
# settings.py
AUTHENTICATION_BACKENDS = [
    "asyncopation.auth.backends.ModelBackend",
    "django.contrib.auth.backends.ModelBackend",  # para as sessões que já existem, veja abaixo
]
SESSION_ENGINE = "asyncopation.sessions.db"
```

O [mecanismo de sessão](sessions-PT.md) faz parte disso: uma requisição lê a sessão antes do usuário. `"asyncopation"` e `"django.contrib.auth"` estão em `INSTALLED_APPS`,
e os middlewares do Django ficam em `MIDDLEWARE`.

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

Somente `alogin()` é importado do Asyncopation. O do Django também funciona, mas escreve `last_login` na conexão do Django. Todo o resto são funções do Django, que chamam o backend da configuração.
As views síncronas, `authenticate()` e o admin funcionam como antes.

## As sessões que já existem

Uma sessão registra o backend do seu login, e o Django desconecta um usuário cujo backend não está mais em `AUTHENTICATION_BACKENDS`. Por isso, mantenha a entrada do Django atrás da nossa, como acima: os novos logins recebem
a nossa, e quem está conectado continua conectado. Enquanto as duas estão na lista, uma senha errada é verificada duas vezes, a segunda pelo
backend do Django: em uma thread e na conexão dele.

Remover a entrada do Django mais tarde desconecta os usuários cujo último login foi antes da troca. Uma sessão se prolonga a cada salvamento, então não há uma data a partir da qual não reste nenhuma. Para migrar as sessões em vez disso,
reescreva a entrada enquanto as duas estão na lista, em um middleware ou em uma view que todos os usuários visitem:

```python
async def move_session(request):
    if (
        await request.session.aget("_auth_user_backend")
        == "django.contrib.auth.backends.ModelBackend"
    ):
        await request.session.aset("_auth_user_backend", "asyncopation.auth.backends.ModelBackend")
```

Até lá, uma sessão mantém o backend do seu login: `await request.auser()` de um usuário que fez login com o do Django continua rodando em uma thread. O caminho de volta é o mesmo: mantenha a nossa entrada atrás da do Django.

## O que saber

- **`await request.auser()`**, não `request.user`. Este último lança `SynchronousOnlyOperation` em uma view assíncrona, também depois de `auser()`: cada um tem o próprio cache.
- **Os hashes das senhas são calculados em uma thread**, porque um hash representa alguns décimos de segundo de trabalho, e todas as outras requisições teriam que esperar por ele. Nenhuma consulta roda ali. Um hash desatualizado também é
  refeito em uma thread, ao passo que o Django o refaz no event loop e o bloqueia.
- **`aauthenticate()` em um bloco** retém a conexão do bloco durante o tempo do hash. Chame-o antes de `async_atomic()`.
- **`last_login`** é escrito por último, depois dos receptores de `user_logged_in`. Quando um deles lança uma exceção, ele não é escrito. Um receptor síncrono roda em uma thread, e o que ele escreve com o ORM do Django
  não faz parte de um bloco aberto: ali ele lança [`TransactionEscapeError`](transactions-PT.md).
- **Um login em um bloco que sofre rollback** é desfeito, mas `request.session` ainda tem a chave dele: [abra a sessão de novo](sessions-PT.md#depois-de-um-rollback).
- **`@login_required` e `@user_passes_test` com uma função síncrona** chamam o teste deles em uma thread, também em uma view assíncrona. `@permission_required` não. Em vez disso, use `await request.auser()` na view.
- **Uma chave estrangeira do usuário** não é carregada no acesso, como em todo objeto que o Asyncopation carrega: `await afetch(user, "company")`.
- `RemoteUserBackend`, `with_perm()` e `acreate_user()` continuam sendo os do Django. `await aq(backend.with_perm("shop.change_book")).alist()` executa o segundo na nossa conexão.

## Um modelo de usuário ou backend próprio

- O usuário é buscado com o manager padrão de `AUTH_USER_MODEL`. Um `aget_by_natural_key()` do seu manager é chamado, assim como um `acheck_password()` do seu modelo de usuário. Quando este chama `super()`, o Django
  refaz um hash desatualizado no event loop. Ele o salva na própria conexão, o que lança `TransactionEscapeError` em um bloco, a menos que o modelo seja um
  [`AsyncModel`](writing-PT.md#asyncmodel-a-sintaxe-do-django) ou tenha um `asave()` próprio. Em vez disso, coloque esse código [no backend](#código-em-torno-da-verificação-de-uma-senha).
- Um modelo de usuário que sobrescreve `save()` sem um [`asave()`](writing-PT.md#modelos-que-sobrescrevem-save) é recusado por `aauthenticate()` e `alogin()`, porque um login salva o usuário. `manage.py check` avisa sobre isso
  (`asyncopation.W003`).
- O Django relata um `USERNAME_FIELD` que não é único como erro somente com o próprio backend. Com o nosso, sozinho ou com o do Django, é o mesmo erro (`auth.E003`), ao lado do aviso do Django (`auth.W004`). Com uma subclasse ou outro backend na lista há apenas o aviso.
- Crie uma subclasse do backend para alterar `user_can_authenticate()`, `_get_user_permissions()` ou `_get_group_permissions()`; os dois últimos retornam um QuerySet.
- **Um backend que recusa usuários fica sozinho na lista.** O Django pergunta ao próximo backend quando um diz não, então um `ModelBackend` atrás de `MembersOnly` deixa entrar quem `MembersOnly` recusa. Uma subclasse tem um caminho
  próprio, então as sessões da classe que ela substitui terminam.

```python
# shop/auth.py
from asyncopation.auth.backends import ModelBackend


class MembersOnly(ModelBackend):
    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and user.is_member
```

### Código em torno da verificação de uma senha

Para contar os logins que falharam, por exemplo, sobrescreva `aauthenticate()` em uma subclasse do backend, não `acheck_password()` no modelo de usuário. Assim o hash continua em uma thread e é salvo na conexão do Asyncopation:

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

O admin e as views síncronas chamam `authenticate()`: sobrescreva-o também se eles devem contar.

## Nos testes

Em uma `RollbackTestCase`, e com `asyncopation.testing.AsyncClient` em `rolled_back()`, um login também é revertido:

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

`acreate_user()` escreve na conexão do Django e ali lança `TransactionEscapeError`. Para um usuário com senha: `acreate(username="ann", password=make_password("secret"))`, e
`await self.async_client.alogin(username="ann", password="secret")`.

Nas configurações desses testes, coloque somente o nosso backend na lista. Depois de uma senha errada, o Django pergunta também ao próprio backend, que não vê os usuários do teste e emite um
`TransactionEscapeWarning`.
