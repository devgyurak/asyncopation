<!-- i18n: source=docs/guide/observing.md source-sha256=0dc889658c5b -->
# Observação de consultas

## Observadores

`asyncopation.observe(fn)` chama uma função síncrona para cada consulta que o bloco executa:

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

O bloco cobre a tarefa atual e as tarefas que ela inicia, como as filhas de `gather`; uma tarefa que sobrevive ao
bloco deixa de informar. Para o processo inteiro, use `asyncopation.connection.add_observer(fn)` e
`remove_observer(fn)`.

Cada instrução, stream e BEGIN / COMMIT / ROLLBACK gera dois eventos: `query_started`, logo antes da chamada ao driver,
e `query_finished`, quando ela retornou, falhou ou foi cancelada (em um stream: quando foi fechado).

| Campo | |
|---|---|
| `name` | `query_started` ou `query_finished` |
| `alias` | o banco de dados |
| `kind` | `query`, ou `transaction` para o controle de transações |
| `sql`, `many` | a instrução com seus placeholders; `many` para um `execute_many` |
| `params` | somente com `observe(fn, params=True)`, ou para todos os observadores enquanto `settings.DEBUG` é verdadeiro |
| `rowcount`, `error` | o resultado; um `execute_many` informa a soma |
| `queue_time`, `query_time`, `total_time` | segundos: espera por uma conexão, a consulta, os dois |

- **Um observador não deve bloquear**: ele roda no event loop a cada consulta. Para escrever em um arquivo ou na rede, registre um
  `asyncopation.connection.QueueObserver(maxsize=1000)`, criado dentro do loop em execução, e leia-o em uma tarefa
  própria com `await queue.get()` ou `async for`. Quando ele está cheio, os novos eventos são descartados e contados em `dropped`.
- Uma `Exception` que um observador lança é registrada no log e nunca faz a consulta falhar. Uma `BaseException` (um cancelamento,
  `KeyboardInterrupt`, `pytest.fail`) se propaga depois que os outros observadores receberam o evento.
- As instruções que um driver envia por conta própria não são informadas (no MySQL e no MariaDB, a atualização de status `DO 0`, a
  troca com `SET autocommit` e as partes de um `execute_many`).

O [ADR-0005](../adr/0005-instrumentation-hooks.md) traz os motivos.

## Interceptadores

`asyncopation.intercept(fn)` envolve cada instrução do bloco em uma função assíncrona com o formato do
`execute_wrapper` do Django. Chame `execute` para prosseguir, ou retorne um resultado sem chamá-lo para substituir a consulta:

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all" or sql.lstrip().upper().startswith("SELECT"):
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # finge que nenhuma escrita afetou linhas


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

`context` é `{"alias", "method", "pinned"}`. Uma consulta substituída retorna uma lista de linhas para `fetch_all`, e um `ExecResult`
para `execute` e `execute_many`. Uma consulta de [`raw()`](reading-PT.md#sql-puro-raw) é executada como `execute`; para substituir uma, defina `rows` e `columns` do resultado. Para o processo inteiro, use `asyncopation.connection.add_interceptor(fn)` e
`remove_interceptor(fn)`.

- Os streams e o controle de transações não são interceptados. Os observadores continuam vendo uma consulta substituída, com o SQL
  original.
- A conexão é obtida antes que o interceptador rode, então um que usa `await` a retém.
- Um erro do próprio interceptador vai para quem fez a chamada. Dentro de uma transação, ele não quebra a transação, a menos que a
  própria chamada ao driver tenha falhado.
- Um interceptador que executa uma consulta também é chamado para ela: proteja-se contra a recursão. Fora de uma transação, ele
  pega uma segunda conexão enquanto retém a primeira.

## Números do pool

`asyncopation.connection.pool_stats(alias="default")` diz quão ocupado um pool está neste momento. Não é uma corrotina: lê
contadores, não abre nada e não envia nada ao banco de dados.

**Os números são os de um processo e um event loop**, não os de toda a sua implantação: cada processo worker tem o seu próprio
pool. Some os números de todos os workers onde você os coleta.

| Campo | |
|---|---|
| `in_use` | conexões emprestadas, ou que estão sendo abertas, verificadas ou substituídas |
| `idle` | conexões abertas que ninguém tem |
| `waiting` | tarefas que pediram uma conexão e ainda não a têm |

Com o seu [próprio handler de lifespan](setup-PT.md#configuração), uma tarefa pode gravá-los em um log ou nas suas métricas:

```python
import asyncio
import logging
from contextlib import asynccontextmanager

import asyncopation
from asyncopation.connection import pool_stats

logger = logging.getLogger("myproject.pool")


async def log_pool(every=10):
    while True:
        stats = pool_stats()
        logger.info("in_use=%s idle=%s waiting=%s", stats.in_use, stats.idle, stats.waiting)
        await asyncio.sleep(every)


@asynccontextmanager
async def lifespan(app):
    await asyncopation.setup()
    task = asyncio.create_task(log_pool())
    try:
        yield
    finally:
        task.cancel()
        await asyncopation.close()
```

Um `waiting` que permanece acima de 0 enquanto `in_use` está em `max_size` significa que há consultas esperando por uma conexão: veja como
[escolher `max_size`](setup-PT.md#pools-de-conexões). Um `waiting` breve é normal, por exemplo enquanto o pool abre uma conexão.

- Os três são 0 enquanto o pool não está aberto, e assim que `close()` o fecha.
- Chame-a no event loop que executa as consultas. Outro event loop tem o seu próprio pool e os seus próprios números, ou zeros se não tiver nenhum, e uma thread
  sem event loop recebe um `RuntimeError`. Se a sua biblioteca de métricas coleta em uma thread própria, deixe uma tarefa como a de cima guardar os números para ela.
- Com `CONN_HEALTH_CHECKS` no PostgreSQL, uma tarefa não está em `waiting` enquanto a sua conexão é verificada, nem na pausa antes da próxima
  tentativa quando as verificações falham. Por isso, depois de um failover, o pool pode parecer livre por alguns segundos enquanto há consultas esperando.
- Uma conexão que o servidor fechou continua em `idle` até que uma consulta esteja prestes a recebê-la. No MySQL, MariaDB e Oracle, também uma que ficou sem uso por mais tempo que `max_idle`.
- Um alias que não está em `DATABASES`, ou cujo banco de dados o Asyncopation não pode usar, lança `ImproperlyConfigured`.
- Dentro de [`rolled_back()`](testing-PT.md) você vê o pool real: o teste retém uma conexão, e uma tarefa do teste que espera a sua vez
  nessa conexão não conta em `waiting`.
- Leia os campos pelo nome. Versões posteriores podem adicionar outros.
