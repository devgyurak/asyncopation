<!-- i18n: source=docs/guide/transactions.md source-sha256=af55ba17fd59 -->
# Concorrência e transações

Fora de uma transação, cada instrução pega emprestada sua própria conexão do pool, então as instruções executadas com
`asyncio.gather` rodam em paralelo. `async_atomic` é o `transaction.atomic` assíncrono
([ADR-0011](../adr/0011-async-atomic.md)): blocos aninhados usam savepoints, `savepoint=False` e
`durable=True` se comportam como no Django, e uma exceção reverte o bloco.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, uma conexão fixada
        ...  # as leituras de aq() / aobjects veem as escritas do próprio bloco
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # callable síncrono ou assíncrono; é obrigatório usar await


@async_atomic  # ou @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

Um bloco agrupa as leituras de `aq()` / `aobjects`, as escritas (`asave(obj)`, `acreate()`, `aupdate()`, ...), as
exclusões e os hooks de commit. Cada banco de dados tem seu próprio bloco, independente. `@async_atomic` decora
somente funções de corrotina (caso contrário, `TypeError`), e cada chamada é um bloco próprio.

## Os métodos do próprio Django não fazem parte do bloco

`obj.asave()`, `obj.adelete()` e os métodos `a*` de `objects` e dos managers relacionados (`book.tags.aadd()`, `aset()`,
`aremove()`, `aclear()`) são do Django (os dois primeiros, exceto em um [`AsyncModel`](writing-PT.md#asyncmodel-a-sintaxe-do-django)). Eles rodam em uma thread na conexão do próprio Django e confirmam por conta própria. Um rollback
do bloco deixaria o que eles escreveram, e eles esperariam para sempre por uma linha que o bloco bloqueou. Por isso,
dentro de um bloco aberto, o Asyncopation verifica a conexão do Django com o mesmo banco de dados
([ADR-0016](../adr/0016-django-connection-guard.md)):

| Dentro do bloco | |
|---|---|
| `await asave(obj)`, `await Tag.aobjects.acreate(...)`, `await adelete(obj)` | fazem parte do bloco |
| `await obj.asave()`, `await Tag.objects.acreate(...)`, `await obj.adelete()`, `await book.tags.aadd(tag)` | lançam `TransactionEscapeError`, nada é escrito |
| `Book.objects.select_for_update()` executado pelo Django | lança `TransactionEscapeError` |
| `await Tag.objects.aget(...)`, `await request.auser()` sem o [backend do Asyncopation](authentication-PT.md) | são executados com um `TransactionEscapeWarning`: não veem o que o bloco escreveu |

- **Funções auxiliares com `sync_to_async`, receptores síncronos de sinais e código de terceiros** também são verificados, inclusive em tarefas filhas do
  bloco; a verificação acaba quando o bloco termina.
- **Não são verificados**, e portanto ainda podem sair do bloco silenciosamente: código que não carrega o contexto (`loop.run_in_executor()`, uma
  `threading.Thread` que você inicia), `cursor.callproc()` e o cursor do próprio driver, uma conexão que o Django abriu antes que
  o app `asyncopation` estivesse pronto e outro alias do mesmo banco de dados.
- **Algumas chamadas só escrevem às vezes.** `request.auser()` renova uma sessão depois de uma mudança de `SECRET_KEY` (na conexão do bloco com o
  [mecanismo de sessão do Asyncopation](sessions-PT.md)), uma leitura do
  cache em banco de dados exclui entradas expiradas, `ContentType.objects.get_for_model()` insere uma linha que falta. Faça-as
  antes do bloco ou permita-as.
- **As transações dos métodos do próprio Asyncopation contam**: `adelete()`, `aget_or_create()` e `aupdate_or_create()` abrem uma, então um
  receptor síncrono que escreve faz com que eles falhem e sejam revertidos.
- **As escritas muitos-para-muitos** fazem parte do bloco por meio de `aq()`: `await aq(book.tags).aadd(tag)`
  ([adicionar a uma relação](writing-PT.md#adicionar-a-uma-relação)).

### Sair do bloco de propósito

O que precisa permanecer quando o bloco é revertido, como uma linha de auditoria, declara isso explicitamente:

```python
from asyncopation import allow_django_connection, asave, async_atomic


async def pay(order):
    async with async_atomic():
        with allow_django_connection():
            await AuditEntry.objects.acreate(text="payment started")  # confirmado imediatamente
        order.paid = True
        await asave(order)
```

É um gerenciador de contexto, não um decorador. Ele cobre o código do seu bloco `with`, as tarefas criadas ali e as threads de
`sync_to_async` e `asyncio.to_thread`, até terminar. Para um receptor que você
não pode editar, envolva a chamada que envia o sinal: `with allow_django_connection(): await adelete(obj)`. Ele
desativa a verificação e nada mais: a chamada continua sem ver as escritas do bloco e continua esperando para sempre
quando toca em uma linha que o bloco bloqueou (MySQL e MariaDB desistem depois de 50 segundos).

### Encontrá-los antes que sejam executados

Um teste que executa o código encontra uma escrita. Para encontrar também as leituras, transforme o aviso em erro nos seus testes; ele é então
lançado no `await` que o causou, que o aviso em si não consegue apontar:

```python
import warnings

import asyncopation

warnings.filterwarnings("error", category=asyncopation.TransactionEscapeWarning)
```

É fácil confundir `asave(obj)` com `obj.asave()`. No código que você migra para o Asyncopation, procure-os:

```bash
grep -rnE "\.a(save|delete|create[a-z_]*|update[a-z_]*|bulk_[a-z]+|get_or_create|add|set|remove|clear)\(" --include="*.py" .
```

Um resultado é do Asyncopation quando é chamado em `aq(...)`, em `aobjects` ou no módulo (`asyncopation.asave(obj)`), ou quando é
um método de uma classe de modelo, QuerySet ou manager decorado com `@async_override`, ou um método de um `AsyncModel`. Qualquer outra chamada em um modelo, manager ou QuerySet é do Django.

## Uma tarefa por vez

Um bloco fixa uma conexão à tarefa que o abriu. `asyncopation.ConcurrentQueryError` é lançado quando

- outra tarefa a usa: uma filha de `gather` ou de um `TaskGroup`, ou qualquer tarefa criada dentro do bloco;
- a mesma tarefa a usa enquanto uma instrução ou um stream ainda está em andamento;
- ela é usada depois que o bloco terminou.

Execute o trabalho concorrente fora da transação. O erro é um `RuntimeError`, não um `DatabaseError`, para que os loops de retry não
o engulam.

## Depois do commit: `on_commit`

`await on_commit(fn, using=None, robust=False)` executa `fn` assim que o bloco mais externo é confirmado, ou imediatamente quando não há
bloco.

- **É obrigatório usar `await`.** Sem `await`, nada é registrado; o Python apenas avisa que a corrotina nunca
  foi aguardada.
- Os hooks rodam um de cada vez, na ordem em que foram registrados, depois que a conexão voltou ao pool. Um
  resultado awaitable é aguardado com `await`. Os hooks de um savepoint que foi revertido são descartados.
- Um hook que falha propaga a exceção para fora do bloco, cujos dados já estão confirmados, e os demais não rodam. Com `robust=True`,
  sua `Exception` é registrada no logger `django.db.backends.base` e o próximo hook roda.
- Um hook roda no máximo uma vez: um cancelamento depois do COMMIT descarta os que ainda não rodaram.

## Erros e cancelamento

- **Uma falha escondida lança uma exceção.** Suponha que um `async_atomic(savepoint=False)` interno falhe e você capture a exceção, ou que uma
  instrução seja cancelada e você continue. A transação é então marcada para rollback, e as consultas lançam
  `TransactionManagementError`, como no Django. Quando um bloco assim termina sem uma exceção, ele é revertido e
  lança `TransactionManagementError`. **O Django faz rollback silenciosamente nesse caso.** (Depois de uma conexão perdida em um bloco que não está
  marcado, é o COMMIT do Django que falha, e o bloco termina com o `OperationalError` dele.)
- **Um cancelamento** reverte o bloco e devolve ou descarta a conexão. Ele nunca é engolido.

## Geradores assíncronos que mantêm um bloco

Feche um gerador desses na tarefa que o itera, e itere-o em uma única tarefa:

```python
async with contextlib.aclosing(rows_in_a_transaction()) as rows:
    async for row in rows:
        ...
```

- **`break` não fecha um gerador.** Um que fica suspenso dentro do seu bloco faz com que o bloco que o envolve seja revertido e lance
  `RuntimeError`. Um que o event loop finaliza em outra tarefa sai do seu bloco sem confirmar.
- **O bloco do gerador é para o seu próprio corpo.** Enquanto ele está suspenso, também no corpo do `async for`, as suas consultas, blocos
  e chamadas de `on_commit` nesse banco de dados lançam `ConcurrentQueryError` (diferente do Django síncrono). Para usar o
  banco de dados ali, envolva o loop em um bloco `async_atomic()` próprio: o bloco do gerador se torna um savepoint dele.
- **Um passo executado por outra tarefa** (`create_task(anext(gen))`, uma fixture finalizada em outra tarefa) lança
  `ConcurrentQueryError`.
- **Um `@asynccontextmanager`** pode manter um bloco: o corpo do `async with` pode usá-lo. Só o código depois do
  `yield` precisa rodar na tarefa que entrou nele.
- **Uma instância compartilhada** (um `async_atomic()` no nível do módulo que várias requisições usam): não é possível sair dela a partir de outra tarefa, nem mesmo
  fechando o gerador dessa tarefa: isso lança `RuntimeError`, e a conexão volta quando a tarefa que abriu o
  bloco terminar.

## Corrotinas que compartilham um contexto

Isto diz respeito aos receptores assíncronos de um mesmo sinal (`Signal.asend`) e às tarefas que você cria com `context=`.

- Cada receptor ou tarefa mantém seu próprio bloco. Um segundo bloco no mesmo banco de dados nesse contexto lança `ConcurrentQueryError`.
- Código que copia o contexto e o grava de volta - um sinal aninhado, `sync_to_async`, os métodos `acreate()` ou `aget()` do próprio Django -
  tem dois efeitos. Uma tarefa criada entre um `await` desses e a próxima consulta não herda o bloco. E um bloco
  que já terminou pode voltar: a próxima consulta nesse banco de dados lança então `ConcurrentQueryError`; ela nunca
  é executada fora de uma transação.
- `aq(qs).adelete()` e `asave()` fazem a limpeza depois dos sinais que enviam. Depois de um `Signal.asend` que você aguarda com `await`, ou de um do próprio Django, não há essa
  limpeza. O handler ASGI aguarda `request_started.asend` antes da requisição, então um bloco que um dos receptores dele deixou
  para trás faz com que as consultas dessa requisição lancem uma exceção até que a própria requisição abra um bloco.

Portanto, evite `async_atomic` em receptores de sinais que o Asyncopation não envia.
