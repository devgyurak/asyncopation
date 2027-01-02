<!-- i18n: source=docs/guide/migration.md source-sha256=a9b9133f7e35 -->
# Como migrar do ORM assíncrono do Django

No Django, `aget()`, `acreate()`, `asave()` e `async for` executam o ORM síncrono em uma thread
(`sync_to_async`), um de cada vez por requisição. O Asyncopation executa os mesmos QuerySets em um driver assíncrono.
Os modelos, as migrações, os QuerySets e o admin continuam como estão, e as duas formas funcionam lado a lado; assim, você pode migrar
uma view por vez.

## Passos

1. Instale e envolva a aplicação ASGI ([instalação e configuração](setup-PT.md)).
2. Declare `aobjects = AsyncObjects()` nos modelos que você mais consulta, ou use `aq(...)` em volta dos
   QuerySets que já tem.
3. Altere as chamadas conforme a tabela abaixo.
4. Execute a view. Uma relação ou um campo que não foi carregado lança `FieldFetchBlocked`, e a mensagem diz qual é:
   adicione `select_related()` / `prefetch_related()` ou carregue-o com [`afetch()`](relations-PT.md).
5. Substitua por [`async_atomic`](transactions-PT.md) as funções auxiliares com `sync_to_async` em volta de `transaction.atomic()`.

## O que mudar

| Django | Asyncopation |
|---|---|
| `[b async for b in qs]` | `await aq(qs).alist()` |
| `async for b in qs` | `async for b in aq(qs)` |
| `qs.aiterator()` | `aq(qs).aiterator()`, fechado com `contextlib.aclosing` |
| `await Book.objects.aget(pk=1)` | `await Book.aobjects.aget(pk=1)` |
| `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()` | o mesmo nome em `aq(qs)` ou `aobjects` |
| `await sync_to_async(lambda: book.author)()` | `await afetch(book, "author")` |
| `await aprefetch_related_objects(books, "tags")` | o mesmo, com `from asyncopation import aprefetch_related_objects`; passe uma lista, não um QuerySet |
| `await Book.objects.acreate(...)` | `await Book.aobjects.acreate(...)` |
| `abulk_create()`, `abulk_update()`, `aupdate()`, `aget_or_create()`, `aupdate_or_create()` | o mesmo nome em `aq(qs)` ou `aobjects` |
| `await book.asave()` | `await asave(book)`, ou sem alteração em um [`AsyncModel`](writing-PT.md#asyncmodel-a-sintaxe-do-django) |
| `await qs.adelete()` | `await aq(qs).adelete()` |
| `await book.adelete()` | `await adelete(book)`, ou sem alteração em um `AsyncModel` |
| `await book.arefresh_from_db(fields=["price"])` | `await arefresh_from_db(book, fields=["price"])`, ou sem alteração em um `AsyncModel` |
| `async for book in Book.objects.raw(sql)` | `async for book in aq(Book.objects).raw(sql)` |
| `await author.books.acreate(...)` | `await aq(author.books).acreate(...)` |
| `await book.tags.aadd(tag)`, `aset()`, `aremove()`, `aclear()` | os mesmos nomes em `aq(book.tags)` |
| `sync_to_async` em volta de `transaction.atomic()` | `async with async_atomic():` |
| `transaction.on_commit(fn)` | `await on_commit(fn)` |
| `CaptureQueriesContext`, `assertNumQueries` | [`capture_queries()`, `assert_num_queries()`](testing-PT.md) |

**Os nomes em `objects` continuam rodando em uma thread.** `await Book.objects.aget(pk=1)` não lança nenhuma exceção e não
usa o Asyncopation; ao migrar, procure os métodos `a*` em `objects`, nos managers relacionados (`aadd()`, `aset()`, ...) e nas instâncias. Dentro de um
bloco `async_atomic`, as escritas deles lançam `TransactionEscapeError` e as leituras emitem um aviso
([transações](transactions-PT.md#os-métodos-do-próprio-django-não-fazem-parte-do-bloco) traz uma busca para encontrá-los).

## O que se comporta de forma diferente

- **O acesso lazy lança uma exceção.** Em objetos que o Asyncopation carregou, `book.author` lança `FieldFetchBlocked` em vez de
  `SynchronousOnlyOperation`, também em código síncrono. Um objeto que você passa para código que depende do carregamento
  lazy (um template, um serializer) precisa ter suas relações carregadas antes.
- **As consultas podem realmente ser executadas ao mesmo tempo.** `asyncio.gather()` com dez consultas usa até dez conexões
  do pool, enquanto o Django as executa uma após a outra em uma só. Dimensione o pool para isso ([instalação e configuração](setup-PT.md)).
- **A conexão do próprio Django é outra sessão.** O que `transaction.atomic()` escreveu e não confirmou é invisível para o
  Asyncopation, e vice-versa. Não misture os dois em uma mesma unidade de trabalho: receptores síncronos de
  sinais, funções auxiliares com `sync_to_async` e código de terceiros dentro de um bloco `async_atomic` trabalham fora da
  transação dele, então uma escrita ali lança `TransactionEscapeError`, a menos que você
  [a permita](transactions-PT.md#sair-do-bloco-de-propósito).
- **Um bloco que esconde uma falha lança uma exceção.** `async_atomic` lança `TransactionManagementError` onde o
  Django faz rollback silenciosamente ([transações](transactions-PT.md)).
- **Os seus próprios `save()`, `delete()` e métodos de QuerySet e de manager** são síncronos. Uma chamada que ignoraria um deles é recusada até que você diga qual é a
  versão assíncrona (`@async_override`), inclusive uma leitura como `acount()`. `on_delete=SET(function)` com uma função que faz consultas precisa de `@async_version_of` ([escrita](writing-PT.md)).
- **Testes.** A `TestCase` do Django envolve um teste em uma transação na conexão do Django. O Asyncopation não vê
  o que o teste criou ali, e o que ele escreve não é revertido. Use `RollbackTestCase` e crie as linhas com `aobjects`
  ([testes](testing-PT.md)). Testes com factories baseadas no ORM do Django continuam com `TransactionTestCase`.

## O que continua com o Django

As migrações, o admin, os formulários e as views
síncronas continuam usando a conexão do Django, em uma thread quando são chamados de código assíncrono. As sessões e a autenticação (`request.auser()`, `aauthenticate()`) também, até você escolher o
[mecanismo de sessão](sessions-PT.md) e o [backend de autenticação](authentication-PT.md) do Asyncopation. Isso é seguro ao lado do Asyncopation. Nem no próprio Django `ATOMIC_REQUESTS` funciona com views assíncronas: use `@async_atomic` na view.

## Limitações conhecidas

- Bancos de dados: PostgreSQL, MySQL, MariaDB e Oracle. O SQLite não tem suporte. O Oracle funciona somente no Thin mode do python-oracledb e tem
  [diferenças próprias](oracle-PT.md#o-que-é-diferente-no-oracle).
- Somente Django 6.1: o Asyncopation usa partes internas do ORM, então cada versão minor do Django precisa de uma versão própria.
- Somente ASGI (ou o servidor do [django-bolt](api-frameworks-PT.md#django-bolt)): um pool pertence a um event loop, e sob WSGI cada view assíncrona roda em um loop próprio.
- Recusados com `NotImplementedError`, porque a versão assíncrona ignoraria o seu código: sobrescritas de `save()` e `delete()`, e dos métodos de leitura e de escrita de uma classe de QuerySet ou
  de manager, sem uma [versão assíncrona declarada](writing-PT.md#classes-de-queryset-e-de-manager-com-métodos-próprios); sobrescritas das etapas internas `_insert()`, `_batched_insert()`, `_raw_delete()` e `_earliest()`; e descritores de
  relação seus.
- Não são chamados, sem que haja erro: um `count()` ou outro método de leitura sobrescrito por uma classe de **manager**, e um `iterator()`: `acount()` e `aiterator()` do Django também não
  os chamam. Outros três não são chamados para as linhas de uma consulta, embora **o Django os chame**: uma sobrescrita de `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` ou `__aiter__()` ([`manage.py check` aponta muitas delas](reading-PT.md#classes-que-mudam-as-linhas-durante-a-leitura)), um método definido em uma instância de QuerySet e um método que um pacote injeta (monkey patch) na própria classe `QuerySet` do Django. Verifique se os pacotes que você usa contêm algo assim. `get_queryset()` e os seus métodos encadeáveis são respeitados.
- Um handler de `on_delete` personalizado recebe um collector que apenas registra e tem [uma parte dos métodos do collector do Django](writing-PT.md#o-seu-código-em-uma-exclusão).
- Uma instrução cancelada no MySQL e no MariaDB continua sendo executada no servidor, a menos que você ative
  `kill_on_cancel` ([MySQL](mysql-PT.md)). No Oracle, uma instrução que espera por um bloqueio também continua ([Oracle](oracle-PT.md#instruções-canceladas)).
- **Tempos limite de login no MySQL e no MariaDB.** `OPTIONS["connect_timeout"]` também limita `init_command` e a consulta de
  sondagem de `setup()` (e da primeira consulta); um `init_command` mais lento que ele falha com `OperationalError` 2013
  onde o `connect_timeout` do Django não o cobre ([MySQL](mysql-PT.md#driver-e-opções)).
- Os avisos de descontinuação do Django podem apontar para um arquivo do Asyncopation em vez do seu
  ([leitura](reading-PT.md)).
- Senhas que mudam: `DATABASES[alias]["ASYNCOPATION"]["password"]` recebe uma função assíncrona para
  as conexões do Asyncopation; as conexões do próprio Django precisam de uma subclasse de backend em `ENGINE` e
  `ASYNCOPATION["engine"]`. Pacotes que leem as próprias chaves de `OPTIONS`, como o
  django-iam-dbauth, não podem ser usados no mesmo alias, e o exemplo de IAM não foi testado contra uma
  instância real da RDS ([instalação e configuração](setup-PT.md#senhas-de-uma-função)).
