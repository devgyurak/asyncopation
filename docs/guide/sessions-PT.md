<!-- i18n: source=docs/guide/sessions.md source-sha256=e41271772821 -->
# Sessões

As sessões em banco de dados do Django (`django.contrib.sessions.backends.db`) são lidas e escritas com o ORM do Django. Uma view assíncrona que as usa precisa de uma thread
e de uma segunda conexão com o banco de dados, mesmo quando todas as suas outras consultas rodam no Asyncopation. Este mecanismo as mantém nas conexões do Asyncopation:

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

`"django.contrib.sessions"` fica em `INSTALLED_APPS` e o `SessionMiddleware` do Django em `MIDDLEWARE`. A tabela, as linhas e os cookies são os do Django:
as sessões que já existem continuam, e você pode voltar ao mecanismo do Django a qualquer momento. As views síncronas e o admin leem a sessão como antes, na conexão do Django.

Com [`asyncopation.asgi.get_asgi_application()`](setup-PT.md#configuração), uma sessão modificada é salva no fim da requisição sem uma thread, também depois de uma view síncrona, a menos que
[algo do seu projeto](#quando-a-sessão-é-salva-em-uma-thread) participe disso. Com o
handler do Django o mecanismo também funciona, mas esse salvamento roda em uma thread, na conexão do Django.

## O que saber

- **Use os métodos com `a`** nas views assíncronas: `aget()`, `aset()`, `apop()`, `aset_expiry()`, `acycle_key()`, `aflush()`. `request.session["cart"]` lança
  `SynchronousOnlyOperation` quando precisa carregar a sessão, como com o mecanismo do Django.
- **O que `await request.session.asave()` escreve em um bloco pertence ao bloco**, mas um rollback não altera `request.session`. Ela mantém as suas alterações, e o fim da requisição
  as salva de novo, assim como salva o que `aset()` alterou. Se o bloco deu à sessão uma chave nova, com
  `acycle_key()` ou com o [login](authentication-PT.md) de um visitante, a linha dessa chave não existe mais, e salvá-la no fim da requisição responde com o status 400. As duas coisas também acontecem com o mecanismo
  do Django e `transaction.atomic()`: [abra a sessão de novo](#depois-de-um-rollback). Em um bloco `async_atomic()`, o mecanismo do Django lança `TransactionEscapeError` quando salva.
- **Um cliente que se desconecta** cancela a requisição e, com ela, um salvamento da sessão que ainda não foi confirmado. A linha mantém então os dados antigos. Um salvamento em uma thread continua, como com o
  mecanismo do Django.
- **Sinais.** Em `await request.session.asave()` os receptores do modelo de sessão rodam como em todo [`asave()`](writing-PT.md):
  - um síncrono de `pre_save` ou `post_save`, na conexão do Django, fora da transação do salvamento. Uma escrita com o ORM do Django lança
    `TransactionEscapeError`, e um `on_commit()` do Django não espera pela sessão. Um assíncrono que consulta o mesmo banco de dados com o Asyncopation lança `ConcurrentQueryError`.
  - `pre_init` e `post_init` são enviados enquanto a instância é criada, antes dessa transação, também quando uma sessão é lida ou excluída. Um receptor síncrono roda no event loop, onde uma consulta
    com o ORM do Django lança `SynchronousOnlyOperation`. Um assíncrono lança `NotImplementedError`: use o mecanismo do Django se o seu projeto tiver um receptor assim.
- **As mensagens e `CSRF_USE_SESSIONS`** continuam usando a sessão em uma thread, na conexão do Django.
- `await request.auser()` lê o usuário com o ORM do Django, a menos que o usuário tenha feito login com o [backend de autenticação do Asyncopation](authentication-PT.md).
- `manage.py clearsessions` funciona como antes. Em código assíncrono: `await SessionStore.aclear_expired()`.
- O mecanismo `cached_db` do Django continua como está.
- Crie uma subclasse do store para alterá-lo; não faça monkey patch nos métodos dele nem nos do Django: `asave()` não chama um `save()` alterado assim.

## Depois de um rollback

Para voltar à sessão como ela está armazenada, abra-a de novo. Isso traz de volta apenas os dados e a chave dela: depois de um login no bloco, `request.user` e `request.auser()` continuam dando
o usuário que fez login. Também se perdem as alterações anteriores ao bloco que não foram salvas: salve-as com
`await request.session.asave()` antes do bloco.

```python
key = request.session.session_key
try:
    async with async_atomic():
        await request.session.acycle_key()
        await place_order(request)
except OutOfStock:
    request.session = type(request.session)(key)
    request.session.accessed = True  # a resposta pode depender dela: `Vary: Cookie`
```

## Quando a sessão é salva em uma thread

Só é salva sem uma thread uma sessão que é do Django em todas as suas partes. Como com o mecanismo do Django, uma thread a salva quando o seu projeto tem

- um mecanismo de sessão próprio, também uma subclasse deste, um modelo de sessão próprio ou um manager próprio no `Session` do Django;
- um `SESSION_SERIALIZER` diferente do padrão do Django;
- um receptor de `pre_save`, `post_save`, `pre_init` ou `post_init` para o modelo de sessão, também um conectado para todos os modelos;
- um pacote que substitui `SessionMiddleware.process_response`, por exemplo para tracing.

Com este mecanismo ou uma subclasse dele, as leituras e `await request.session.asave()` nas suas views continuam rodando nas conexões do Asyncopation. Um serializador próprio roda ali no event loop, como com os métodos assíncronos do Django: se o
`loads()` dele falhar, por exemplo porque consulta o banco de dados, a sessão fica vazia, e um `asave()` a armazena assim.

## Um mecanismo de sessão próprio

Uma subclasse que sobrescreve um método síncrono precisa também do assíncrono correspondente:

```python
# shop/sessions.py, com SESSION_ENGINE = "shop.sessions"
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

No fim de uma requisição, os métodos síncronos salvam a sessão, [em uma thread](#quando-a-sessão-é-salva-em-uma-thread).
Os seus métodos assíncronos são usados por `await request.session.asave()` e pelas leituras. Estas partem do QuerySet do manager do modelo: um `get()` do próprio manager não é chamado, então
defina-o na classe de QuerySet ([como fazer](reading-PT.md#classes-de-queryset-com-count-ou-get-próprios)).

`create_model_instance()` e o equivalente assíncrono retornam uma instância de `self.model`, não de outra classe.

`await request.session.asave()` não usa os seus métodos síncronos, como no Django, e recusa um modelo que sobrescreve `save()` sem um [`asave()`](writing-PT.md#modelos-que-sobrescrevem-save),
ou uma etapa dele, como `save_base()`.

## Nos testes

`RollbackTestCase` também reverte as sessões. O `self.async_client` dela salva a sessão de uma requisição na transação do teste. Com `rolled_back()` use
`asyncopation.testing.AsyncClient`, porque o cliente do Django salva na conexão do Django, o que ali lança `TransactionEscapeError` ([testes](testing-PT.md)).
[O seu próprio mecanismo](#um-mecanismo-de-sessão-próprio), um modelo, um serializador ou um receptor não enviam aqui a sessão para uma thread: ela é salva com os métodos assíncronos. Algumas coisas não podem funcionar ali:

- **Código síncrono que é o primeiro a carregar uma sessão armazenada, ou que exclui uma**, lança `TransactionEscapeError`, porque a conexão do Django não vê as sessões do teste: uma view síncrona, as mensagens na
  sessão, `CSRF_USE_SESSIONS` ou `flush()`. Se o código assíncrono carregar a sessão antes, por exemplo com `await request.session.aget("cart")`, o código síncrono pode ler e alterar o que foi carregado.
  Um visitante sem sessão não é problema: o código síncrono pode iniciar uma, e ela é salva com os métodos assíncronos.
- Um mecanismo que sobrescreve um método síncrono sem o assíncrono correspondente, ou algo que não tem versão assíncrona, como `encode()`, lança `TransactionEscapeError` quando a sessão é salva.
  O mesmo acontece com um pacote que substitui `SessionMiddleware.process_response`.
- Um receptor assíncrono de `pre_init` ou `post_init` lança `NotImplementedError`.
- Um serializador próprio roda no event loop. Se o `loads()` dele precisar de uma thread, a sessão fica vazia, e um salvamento a armazena assim.

**A `TestCase` do Django não funciona com este mecanismo e views assíncronas.** A sessão que `self.client.force_login(user)` ou `self.client.session` salva está na transação
aberta da conexão do Django. Uma view assíncrona a lê na nossa e não a encontra: o usuário é anônimo. Antes de `asyncopation.configure()` a view lança
`ImproperlyConfigured`.

**Testes com login** usam [`RollbackTestCase`](authentication-PT.md#nos-testes), ou `TransactionTestCase` com `asyncopation.configure()`, `await self.async_client.aforce_login(user)` e o `pools()` da
[página de testes](testing-PT.md#com-transactiontestcase), ou o mecanismo do Django nas configurações dos testes. Com o `self.client` síncrono ninguém fecha o pool que a
view abriu, e o PostgreSQL então se recusa a excluir o banco de dados de teste.
