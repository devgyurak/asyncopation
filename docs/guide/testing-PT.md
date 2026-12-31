<!-- i18n: source=docs/guide/testing.md source-sha256=087f42ba261c -->
# Testes

## Testes com rollback

O Asyncopation tem suas próprias conexões, então a `TestCase` do Django não funciona com ele: as linhas que um teste cria na conexão do Django não
são confirmadas, e o Asyncopation não as vê; as linhas que o Asyncopation escreve são confirmadas e permanecem. Use `RollbackTestCase`:

```python
from asyncopation.testing import RollbackTestCase


class RenameTests(RollbackTestCase):
    async def asyncSetUp(self):
        self.book = await Book.aobjects.acreate(title="old")

    async def test_the_new_title_is_saved(self):
        await rename(self.book.pk, "new")
        self.assertEqual((await Book.aobjects.aget()).title, "new")
```

`asyncSetUp()`, o teste e `asyncTearDown()` rodam em uma única transação, que é revertida no fim. Funciona com o executor de testes do Django, também
com `--parallel`, e com o pytest-django.

> [!IMPORTANT]
> **Crie os dados de teste com o Asyncopation, em `asyncSetUp()`.** A conexão do Django é outra sessão, então uma factory baseada no ORM do Django (factory_boy),
> `setUpTestData()`, `fixtures` e `Book.objects.create()` lançam `TransactionEscapeError`: o teste não veria as linhas deles. Os testes que precisam deles
> continuam com [`TransactionTestCase`](#com-transactiontestcase). Uma consulta do Asyncopation em `setUp()` ou `tearDown()`, por meio de `async_to_sync()`,
> lança `RuntimeError`: a transação só está aberta de `asyncSetUp()` até `asyncTearDown()`.

O código testado se comporta como em produção: `async_atomic(durable=True)` funciona, os hooks de `on_commit()` rodam quando o bloco mais externo termina (sem
`captureOnCommitCallbacks()`), e uma requisição por meio de `AsyncClient` vê as linhas do teste. Para as [sessões](sessions-PT.md#nos-testes) use `self.async_client` ou
`asyncopation.testing.AsyncClient`. Algumas coisas diferem:

- **Todas as tarefas compartilham uma conexão.** As consultas de um `gather()` são executadas uma após a outra, então um teste não revela nenhuma condição de corrida nem deadlock entre duas conexões. Uma tarefa
  que espera dentro de um bloco por outra tarefa que precisa da conexão recebe um `RuntimeError` depois de 5 segundos (`rollback_timeout` da classe, ou `rolled_back(timeout=...)`).
- **Uma instrução cancelada encerra o teste** com um erro, porque sua conexão é perdida. Isso afeta, por exemplo, `asyncio.timeout()` em volta de uma consulta.
- **O que confirma por conta própria também o encerra:** `CREATE TABLE`, `TRUNCATE` e similares no MySQL, MariaDB e Oracle, e um `COMMIT` em SQL puro.
  Se for possível que linhas tenham permanecido no banco de dados, o erro informa isso.
- **Um stream é lido por inteiro quando é aberto.**
- **As tarefas em segundo plano terminam com o teste.** `RollbackTestCase` cancela as que ainda estão em execução. Com `rolled_back()`, uma tarefa que ainda executa uma consulta quando
  o teste termina é um erro: aguarde-a com `await` ou cancele-a no teste.
- Todo método de teste é `async`. Coloque o código síncrono em uma `TestCase` do Django.
- Um teste usa os bancos de dados em `databases`, por padrão somente `"default"`. Uma consulta em outro lança uma exceção.

O [ADR-0025](../adr/0025-test-rollback.md) traz os detalhes.

### Com fixtures do pytest

`rolled_back()` faz o mesmo como gerenciador de contexto. É possível entrar e sair dele em tarefas diferentes, então uma fixture pode mantê-lo:

```python
# conftest.py
import asyncopation
import pytest
import pytest_asyncio
from asyncopation.testing import rolled_back


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):  # depois que o pytest-django criou os bancos de teste
    asyncopation.configure()


@pytest_asyncio.fixture
async def rollback(db):
    async with rolled_back():
        yield


@pytest_asyncio.fixture
async def book(rollback):
    return await Book.aobjects.acreate(title="old")
```

Com o anyio, use `@pytest.fixture` em vez de `@pytest_asyncio.fixture`, marque os testes com `@pytest.mark.anyio` e selecione o asyncio, o único backend em que
o Asyncopation funciona:

```python
@pytest.fixture
def anyio_backend():
    return "asyncio"
```

Com mais de um banco de dados, indique-os duas vezes: `rolled_back("default", "reports")` na fixture e `@pytest.mark.django_db(databases=["default", "reports"])` nos
testes. A fixture `db` sozinha cria apenas o banco de dados de teste de `default`, e os outros seriam os seus bancos reais.

## Bancos de dados de teste

- **O executor de testes renomeia o banco de dados** depois que `AppConfig.ready()` leu `DATABASES`. `RollbackTestCase` cuida disso. Nos demais casos, chame
  `asyncopation.configure()` assim que os bancos de dados de teste existirem, por exemplo em uma fixture de sessão como acima. Até lá, abrir
  um driver falha com `ImproperlyConfigured` em vez de conectar ao seu banco de dados real.
- **Um pool pertence ao event loop que o abriu.** Quando cada teste tem um loop próprio, feche os pools no fim do
  teste com `await asyncopation.close()`; a próxima consulta os abre de novo. `RollbackTestCase` também faz isso.

### Com `TransactionTestCase`

Para testes com factories no ORM do Django, ou com duas sessões reais (bloqueios de linha, deadlocks). O Django esvazia as tabelas depois de cada teste, o que é mais lento.

```python
import contextlib

import asyncopation
from django.test import TransactionTestCase


@contextlib.asynccontextmanager
async def pools():
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()  # cada teste assíncrono tem um event loop próprio


class RenameTests(TransactionTestCase):
    def setUp(self):  # não há setUpTestData() aqui
        asyncopation.configure()  # agora o banco de dados de teste já tem seu nome
        self.book = Book.objects.create(title="old")

    async def test_the_new_title_is_saved(self):
        async with pools():
            await rename(self.book.pk, "new")
            self.assertEqual((await Book.aobjects.aget()).title, "new")
```

Com o pytest-django, o equivalente é uma fixture:

```python
# conftest.py
import asyncopation
import pytest_asyncio


@pytest_asyncio.fixture
async def pools(transactional_db):  # as tabelas são esvaziadas depois do teste
    await asyncopation.setup()
    yield
    await asyncopation.close()
```

## Contar consultas

`asyncopation.testing.capture_queries()` e `assert_num_queries(n)` são os equivalentes assíncronos de
`CaptureQueriesContext` e `assertNumQueries` do Django, construídos sobre os observadores. Os dois funcionam com
`with` e com `async with`. Eles contam o que o Django 6.1 conta: cada instrução e stream, cada
SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT e cada BEGIN / COMMIT / ROLLBACK,
inclusive uma consulta que falhou e uma que um interceptador respondeu. `assert_num_queries` lança
`AssertionError` com o texto que `assertNumQueries` do Django lança (`"2 != 1 : 2 queries executed,
1 expected\nCaptured queries were:\n1. ..."`), a menos que o bloco tenha lançado uma exceção; nesse caso, é a exceção
do bloco que se propaga. Em uma corrotina que compartilha seu contexto com outras (um receptor assíncrono de sinal), uma tarefa
iniciada logo depois que uma delas gravou seu contexto de volta só é contada depois que a própria corrotina do bloco tiver
executado uma consulta.

```python
from asyncopation.testing import assert_num_queries, capture_queries


async def test_book_list_runs_one_query():
    async with assert_num_queries(1):
        books = await Book.aobjects.filter(published=True).alist()

    with capture_queries(params=True) as captured:  # using="default"
        await Book.aobjects.aget(pk=books[0].pk)
    assert len(captured) == 1
    assert captured[0].params is not None
```

Cada entrada é um `CapturedQuery` imutável (`sql`, `params`, `many`, `rowcount`, `error`, `time`).
Diferenças em relação ao Django:

- O escopo é a árvore de tarefas do bloco, não uma conexão: as consultas das filhas de `gather` são
  capturadas, e uma captura dentro de uma filha vê somente essa filha. Em um contexto que corrotinas compartilham
  (os receptores assíncronos de um sinal), uma captura também vê as consultas das outras.
- Somente as consultas que o asyncopation executa são capturadas. O ORM síncrono e o ORM assíncrono do Django (`aget()` em um
  QuerySet comum executa o ORM síncrono em uma thread) não são.
- `sql` é a instrução com seus placeholders, e o controle de transações tem um texto descritivo
  (`SAVEPOINT s1`). Compare com o Django as contagens, não o texto do SQL.
- `params` é `None`, a menos que você passe `params=True` (ou que `settings.DEBUG` seja verdadeiro).
- Uma instrução (ou uma chamada de stream / savepoint) que `async_atomic` recusa porque a transação precisa de
  um rollback (por exemplo, o `TransactionManagementError` depois de um erro em um bloco aninhado
  sem savepoint) não é contada: ela é recusada antes de ser executada. O Django registra uma instrução
  dessas, então `assertNumQueries` a conta.
- Quando uma instrução, um stream ou uma chamada de savepoint dentro de `async_atomic` perde a conexão ou é
  cancelada durante a execução, a transação está quebrada e o servidor a reverte por conta própria: nenhum
  COMMIT, ROLLBACK ou chamada de savepoint vem depois nem é contado, e uma chamada posterior no bloco é recusada
  e não é contada. Quando o COMMIT ou ROLLBACK mais externo é a primeira chamada a descobrir que a conexão
  foi perdida, essa chamada é contada uma vez (ela falhou). O Django conta o ROLLBACK que ainda tenta depois de uma
  conexão perdida, ou o COMMIT e depois o ROLLBACK quando o bloco termina sem uma exceção e
  não está marcado para rollback (e, no MySQL / MariaDB, as chamadas posteriores no bloco e a instrução de
  preparação da reconexão que ele faz quando o bloco termina). Para um bloco que executou uma consulta antes
  de a conexão ser perdida: 4 consultas no Django no PostgreSQL (5 no MySQL / MariaDB) e 3 aqui quando
  uma instrução ou um stream descobre a perda, 5 (6) e 3 quando o bloco capturou o erro, 5 (7) e 4
  quando o RELEASE SAVEPOINT de um bloco aninhado a descobre, 4 (5) e 3 quando é o COMMIT, 3 (4) e 3
  quando é o ROLLBACK.
- No MySQL / MariaDB, um ROLLBACK que encerra a transação fechando a conexão (um stream ainda estava
  aberto, consulte [MySQL / MariaDB](mysql-PT.md)) ainda é contado uma vez, como o do Django.
- Dentro da `TestCase` do Django, o `atomic()` síncrono é um savepoint da transação do teste, enquanto
  `async_atomic` executa sua própria transação em sua própria conexão, fora da transação do teste: um
  bloco que é revertido conta 4 consultas no Django (SAVEPOINT, a consulta, ROLLBACK TO SAVEPOINT,
  RELEASE SAVEPOINT) e 3 aqui (BEGIN, a consulta, ROLLBACK). Um bloco que confirma conta o mesmo.
- A captura é congelada quando o bloco termina, mesmo que ele tenha lançado uma exceção. Um stream ainda aberto na saída
  conta uma vez, e `time` e `rowcount` ficam como `None`.
- Uma captura é de uso único (entrar nela de novo lança `RuntimeError`). Um alias que não está em
  `DATABASES` lança `ConnectionDoesNotExist`. `using` só pode ser passado por nome em `assert_num_queries`,
  e a forma com callable `assertNumQueries(n, func)` não é oferecida.

## Testar as camadas superiores sem banco de dados

`asyncopation.testing.RecordingDriver` implementa o protocolo `AsyncDriver` em memória: enfileire os
resultados de que um teste precisa, execute o código testado e depois inspecione o registro de instruções. `Capabilities` e
`ExecResult` são reexportados por `asyncopation.testing`. `Capabilities.rollback_discards_open_streams`
(por padrão `False`) informa ao executor com conexão fixada que o `rollback()` do driver encerra uma transação com
streams ainda abertos sem lê-los.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, um por instrução
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

A resposta de uma consulta `raw()` precisa dos nomes de suas colunas: `ExecResult(rowcount=1, rows=[(1, "a")], columns=("id", "name"))`.
