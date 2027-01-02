<!-- i18n: source=docs/guide/reference.md source-sha256=0a216283f1e1 -->
# Referência da API

Todos os nomes públicos, com a página que explica cada um. Todo o resto, e todo módulo ou atributo que começa
com um sublinhado, é interno e pode mudar sem aviso prévio.

## `asyncopation`

| Nome | O que faz |
|---|---|
| `aq(queryset_or_manager)` | um [`AsyncQuerySet`](reading-PT.md) em volta de um QuerySet, um manager ou um manager relacionado |
| `AsyncObjects()` | [`aobjects = AsyncObjects()`](reading-PT.md#aobjects-o-nível-do-manager) em um modelo; `AsyncObjects.attach(Model)` para um que você não pode editar; crie uma subclasse para os seus próprios métodos assíncronos de manager. `manage.py check` avisa sobre [classes que mudam as linhas durante a leitura](reading-PT.md#classes-que-mudam-as-linhas-durante-a-leitura) (`asyncopation.W004`) |
| `AsyncQuerySet` | o tipo que `aq()` retorna; nunca criado à mão |
| `declare(queryset)` | uma [consulta compilada uma única vez](reading-PT.md#consultas-executadas-com-frequência-declare) e avaliada com outros valores |
| `Param(name)` | o lugar de um valor nela |
| `DeclaredQuery` | o que `declare()` retorna: `await q.alist(**values)`, `q.aget(**values)`, `q.afirst(**values)` |
| `AsyncRawQuerySet` | o tipo que [`raw()`](reading-PT.md#sql-puro-raw) retorna, e `aq()` para um `RawQuerySet` |
| `await afetch(instance, name, *, mode=AFETCH_PEERS)` | carrega uma [relação ou um campo adiado](relations-PT.md) e o retorna |
| `await aprefetch_related_objects(instances, *lookups)` | [`prefetch_related()`](reading-PT.md#prefetch_related) para objetos que já estão carregados |
| `AFETCH_PEERS`, `AFETCH_ONE` | carregar para todos os objetos da mesma consulta, ou somente para este |
| `AsyncFetch()` | `afetch = AsyncFetch()` em um modelo oferece `await obj.afetch(name)`; `AsyncFetch.attach(Model)` |
| `await asave(obj, *, force_insert, force_update, using, update_fields)` | [`obj.save()`](writing-PT.md) |
| `await asave_base(obj, ..., behind=None)` | o que o `asave()` próprio de um modelo chama em vez de `super().save()` |
| `await adelete_base(obj, ..., behind=None)` | o que o `adelete()` próprio de um modelo chama em vez de `super().delete()` |
| `aq_base(queryset_or_manager, *, behind=None)` | o que a versão assíncrona de um [método de QuerySet ou de manager](writing-PT.md#classes-de-queryset-e-de-manager-com-métodos-próprios) usa em vez de `super()` |
| `@async_version_of(function)` | declara a versão assíncrona de uma [função de `SET()`, um padrão ou um handler de `on_delete`](writing-PT.md#o-seu-código-em-uma-exclusão) |
| `@async_override` | marca um `async def a<name>()` de uma classe de modelo, QuerySet ou manager como a versão assíncrona do seu `<name>()`; para `save()`, [`manage.py check`](writing-PT.md#modelos-que-sobrescrevem-save) informa como `asyncopation.W001` um modelo que não a tem |
| `await arefresh_from_db(obj, *, using=None, fields=None, from_queryset=None)` | [`obj.refresh_from_db()`](writing-PT.md#recarregar-uma-instância) |
| `AsyncModel` | um mixin, `class Book(AsyncModel, models.Model)`: [`obj.asave()`, `obj.adelete()` e `obj.arefresh_from_db()`](writing-PT.md#asyncmodel-a-sintaxe-do-django) na conexão do Asyncopation; `manage.py check` informa como `asyncopation.W001` e `asyncopation.W002` as sobrescritas sem uma versão `async def` |
| `await adelete(obj, *, using=None, keep_parents=False)` | [`obj.delete()`](writing-PT.md#excluir) |
| `async_atomic(using=None, savepoint=True, durable=False)` | [`transaction.atomic`](transactions-PT.md): `async with`, ou um decorador para funções de corrotina |
| `await on_commit(func, using=None, robust=False)` | executa `func` depois que o bloco mais externo confirma |
| `await aprime_content_types(*models, using=None, for_concrete_models=True)` | preenche o cache de ContentType do Django para [relações genéricas](reading-PT.md#managers-relacionados-e-relações-genéricas) |
| `await setup(aliases=None)` | abre os pools do event loop em execução ([instalação e configuração](setup-PT.md)) |
| `await close(timeout=None)` | fecha-os; 10 segundos por padrão |
| `configure()` | lê `DATABASES` de novo; `AppConfig.ready()` faz isso na inicialização |
| `observe(fn, *, params=False)` | `with observe(fn):` informa [cada consulta](observing-PT.md) a uma função |
| `intercept(fn)` | `with intercept(fn):` envolve cada instrução em uma função assíncrona |
| `allow_django_connection()` | `with allow_django_connection():` permite que [a conexão do próprio Django](transactions-PT.md#sair-do-bloco-de-propósito) escreva dentro de um bloco aberto |
| `ConcurrentQueryError` | uma conexão que pertence a uma tarefa foi usada por outra, ou enquanto estava ocupada |
| `SyncEvaluationError` | uma avaliação síncrona (`list()`, `len()`, `get()`) de um QuerySet de `aq()`, ou um QuerySet passado a `aprefetch_related_objects()` |
| `TransactionEscapeError` | a conexão do próprio Django estava prestes a [escrever dentro de um bloco aberto](transactions-PT.md#os-métodos-do-próprio-django-não-fazem-parte-do-bloco) ou, em um teste com rollback, a [carregar ou excluir uma sessão armazenada](sessions-PT.md#nos-testes) |
| `TransactionEscapeWarning` | ela leu ali; um `RuntimeWarning` |

## `AsyncQuerySet` e `AsyncObjects`

| | Métodos |
|---|---|
| Leitura | `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` |
| SQL puro | [`raw()`](reading-PT.md#sql-puro-raw), um `AsyncRawQuerySet` com `alist()`, `async for`, `prefetch_related()`, `using()` |
| Escrita | `acreate()`, `abulk_create()`, `aget_or_create()`, `aupdate_or_create()`, `aupdate()`, `abulk_update()` |
| Somente managers relacionados | [`aadd()`, `aremove()`, `aclear()`, `aset()`](writing-PT.md#adicionar-a-uma-relação) em `aq(book.tags)` |
| Somente `AsyncQuerySet` | `adelete()`, `async for`, slices, `\|`, `&`, `^`, `.queryset` (o QuerySet do Django que há dentro) |

Exceto `alist()`, que retorna as linhas como uma lista, cada um tem os argumentos e o resultado do
método do Django de mesmo nome. Todo o resto (`filter()`, `order_by()`, os seus próprios métodos de QuerySet e de
manager) é do Django, e um QuerySet que ele retorna é envolvido de novo.

## `asyncopation.connection`

| Nome | O que faz |
|---|---|
| `asyncopation.asgi.get_asgi_application()` | a do Django, com um handler que inicia uma thread somente para uma requisição que precisa de uma ([instalação e configuração](setup-PT.md)) |
| `asyncopation.connection.asgi.LifespanApp(app)` | abre os pools na inicialização do servidor e os fecha no encerramento |
| `add_observer(fn, *, params=False)`, `remove_observer(fn)` | observadores para o processo inteiro |
| `add_interceptor(fn)`, `remove_interceptor(fn)` | interceptadores para o processo inteiro |
| `QueueObserver(maxsize=1000)` | entrega os eventos a um consumidor assíncrono |
| `QueryEvent` | o que um observador recebe |
| `pool_stats(alias="default")` | conexões em uso, livres e esperadas no pool deste event loop, como um `PoolStats` ([observação](observing-PT.md#números-do-pool)) |

`setup`, `close`, `configure`, `observe` e `intercept` também estão aqui.

## `asyncopation.testing`

| Nome | O que faz |
|---|---|
| `capture_queries(using="default", *, params=False)` | as consultas de um bloco ([testes](testing-PT.md)); retorna um `QueryCapture` de `CapturedQuery` |
| `assert_num_queries(n, *, using="default")` | falha quando um bloco executa outro número de consultas |
| `rolled_back(*aliases, timeout=5.0)` | um gerenciador de contexto assíncrono: reverte o que o teste escreve ([testes](testing-PT.md#testes-com-rollback)) |
| `AsyncClient()` | o `AsyncClient` do Django, para testes com rollback: salva a [sessão](sessions-PT.md#nos-testes) de uma requisição, e um [login](authentication-PT.md#nos-testes), na transação do teste. `RollbackTestCase.async_client` é um deles |
| `RollbackTestCase` | uma `TestCase` do Django cujos testes assíncronos são revertidos, com `asyncSetUp()`, `asyncTearDown()` e o atributo `rollback_timeout` (5.0) |
| `RecordingDriver(capabilities=None)` | um driver sem banco de dados: entram resultados enfileirados, sai um registro de `Statement`s; suas conexões são `RecordingConnection`s |
| `ExecResult`, `Capabilities` | o resultado de uma instrução, e o que um driver consegue fazer |
| `NoQueuedResult` | uma instrução foi executada e nenhum resultado havia sido enfileirado para ela |

## `asyncopation.auth`

| Nome | O que faz |
|---|---|
| `await alogin(request, user, backend=None)` | [`django.contrib.auth.alogin()`](authentication-PT.md) que escreve `last_login` na conexão do Asyncopation |
| `backends.ModelBackend` | o `ModelBackend` do Django com métodos assíncronos nas conexões do Asyncopation, para `AUTHENTICATION_BACKENDS`; [crie uma subclasse](authentication-PT.md#um-modelo-de-usuário-ou-backend-próprio) para alterar quem pode fazer login |

## Configurações

| Configuração | Banco de dados | |
|---|---|---|
| `DATABASES[alias]["OPTIONS"]["pool"]` | PostgreSQL | opções de `psycopg_pool.AsyncConnectionPool` ([instalação e configuração](setup-PT.md)) |
| `DATABASES[alias]["OPTIONS"]["connect_timeout"]` | MySQL, MariaDB | segundos para cada login de `setup()` / abertura sob demanda, 10 por padrão; cobre `init_command` e a consulta de sondagem ([MySQL](mysql-PT.md#driver-e-opções)) |
| `DATABASES[alias]["ASYNCOPATION"]["pool"]` | MySQL, MariaDB, Oracle | `min_size`, `max_size`, `timeout`, `max_waiting`, `max_idle` ([MySQL](mysql-PT.md), [Oracle](oracle-PT.md)) |
| `DATABASES[alias]["ASYNCOPATION"]["kill_on_cancel"]` | MySQL, MariaDB | interrompe no servidor a instrução de uma tarefa cancelada |
| `DATABASES[alias]["ASYNCOPATION"]["password"]` | todos | função assíncrona chamada para cada conexão; retorna um `str` ([instalação e configuração](setup-PT.md#senhas-de-uma-função)) |
| `DATABASES[alias]["ASYNCOPATION"]["engine"]` | todos | engine canônico ao lado de um backend do projeto em `ENGINE` ([instalação e configuração](setup-PT.md#um-backend-do-seu-projeto)) |
| `DATABASES[alias]["CONN_HEALTH_CHECKS"]` | todos | verifica uma conexão a cada empréstimo, mais uma ida e volta ao servidor ([instalação e configuração](setup-PT.md#pools-de-conexões)) |
| `DATABASES[alias]["DISABLE_SERVER_SIDE_CURSORS"]` | todos | como no Django; necessário [atrás de alguns poolers](proxies-PT.md) |
| `SESSION_ENGINE = "asyncopation.sessions.db"` | todos | [sessões em banco de dados](sessions-PT.md) nas conexões do Asyncopation |
| `AUTHENTICATION_BACKENDS = ["asyncopation.auth.backends.ModelBackend", ...]` | todos | [usuários e permissões](authentication-PT.md) nas conexões do Asyncopation |
