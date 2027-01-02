<!-- i18n: source=docs/guide/reading.md source-sha256=590cfdb5a048 -->
<!-- i18n: source=docs/guide/reading.md source-sha256=3cb4f6789f24 -->
# Leitura de dados

`aq()` envolve qualquer QuerySet ou manager. Encadeie-o como de costume e use `await` na avaliação: o Django gera o SQL e um
driver assíncrono nativo o executa.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # com `aobjects = AsyncObjects()` no modelo
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

Os métodos são `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`,
`acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` e `async for`, com
`select_related()` e `prefetch_related()`. Os [managers relacionados](#managers-relacionados-e-relações-genéricas) também funcionam.

## O que lança uma exceção em vez de consultar

- **Uma relação ou um campo que não foi carregado** lança `FieldFetchBlocked` quando você o lê, com a mensagem do Django e uma
  nota que menciona `afetch()`. Carregue-o com a consulta (`select_related()`, `prefetch_related()`) ou
  depois, com [`afetch()`](relations-PT.md).
- **Uma avaliação síncrona** (`list(aq(qs))`, `aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, um slice com passo
  como `aq(qs)[::2]`) lança `asyncopation.SyncEvaluationError`.
- **Um método `a*` que uma versão posterior do Django adicione** lança `NotImplementedError` até que o Asyncopation o tenha.

## Como `aq()` trata o seu QuerySet

- Ele envolve um **clone**, então `alist()` nunca preenche o cache do QuerySet que você passa: um QuerySet guardado em um atributo de
  classe não devolve linhas desatualizadas a requisições posteriores. As combinações seguem a mesma regra
  (`aq(Book.objects.none()) | qs`, `.union(qs)`, em que o Django devolve o próprio `qs`). O QuerySet novo que o próprio manager cria é usado diretamente; `Manager.get_queryset()`
  e os seus métodos encadeáveis precisam retornar um QuerySet novo, como fazem os do Django.
- Um QuerySet cujo cache de resultados **já está preenchido** (um manager relacionado com prefetch, um que foi avaliado de forma síncrona) é apenas
  lido. Suas instâncias mantêm o fetch mode com que foram carregadas, que pode carregar de forma lazy e síncrona.
- Mantenha o wrapper **à esquerda** de `|`, `&` e `^`. `QuerySet | aq(...)` executa o operador do Django e retorna um
  QuerySet comum, sem o modo que lança exceções.
- Um wrapper **dentro de um argumento** (`Prefetch(queryset=aq(...))`, uma lista, um `Q`) não tem suporte: passe o `.queryset` dele.
- Um QuerySet que não pode ter resultados (`.none()`, `pk__in=[]`) não executa nenhuma instrução, mas abre o pool do banco de dados na primeira
  vez.

## O fetch mode das instâncias

`aq()` e `aobjects` usam o `FETCH_RAISE` do Django, estendido para lembrar quais instâncias uma mesma consulta carregou
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)). É assim que `afetch()` carrega uma relação para todas elas em uma única
consulta. Um QuerySet que você passa no modo `FETCH_RAISE` do Django também recebe esse modo.

- Uma instância só tem o modo **depois de construída**. Código em `__init__`, em um handler de `pre_init` / `post_init` ou em uma
  sobrescrita de `from_db()` antes do retorno de `super().from_db()` vê o padrão do Django; por isso, um acesso lazy ali lança
  `SynchronousOnlyOperation` no event loop, onde o ORM síncrono faria uma consulta.
- Uma **sobrescrita de `from_db()`** que aceita `fetch_mode` precisa repassá-lo a `super().from_db()`; caso contrário, suas instâncias
  mantêm `FETCH_ONE`, como no Django. Uma que não o aceita ainda assim recebe aqui instâncias no modo que lança exceções (o ORM síncrono as deixa em
  `FETCH_ONE`), o que substitui um modo que a própria sobrescrita defina.
- Instâncias serializadas com **pickle** se referem ao modo pelo caminho de importação, então desserializá-las exige que o Asyncopation esteja instalado.

## Ler muitas linhas: `aiterator()`

`async for` sobre um QuerySet de `aq()` carrega primeiro todas as linhas e as mantém, como faz o Django. `aiterator()`
lê do servidor `chunk_size` linhas por vez e não mantém nenhuma:

```python
import contextlib

async with contextlib.aclosing(aq(Book.objects.all()).aiterator(chunk_size=500)) as books:
    async for book in books:
        ...
```

- Ele retém uma conexão até o fim da iteração. `aclosing` a libera imediatamente quando você sai
  do loop antes do fim; sem ele, o event loop fecha o gerador algum tempo depois.
- Uma consulta dentro do loop pega uma segunda conexão do pool. Em um pool em que todas as conexões estão retidas por
  loops assim, essas consultas esperam até o timeout do pool: mantenha `max_size` acima do número de
  loops que rodam ao mesmo tempo.
- Dentro de `async_atomic` só existe a conexão da transação, então uma consulta no loop lança
  `ConcurrentQueryError`. Com `prefetch_related()` ali, `aiterator()` busca todas as linhas
  antes do primeiro lote e as mantém até o fim (as instâncias ainda são construídas um lote por
  vez), e outras consultas podem ser executadas no loop. Um bloco aninhado que termina fecha um stream iniciado
  nele; as linhas buscadas para `prefetch_related()` ainda podem ser lidas no bloco externo.
- `prefetch_related()` e `afetch()` carregam as relações de um lote por vez.

## Páginas: o `AsyncPaginator` do Django

`django.core.paginator.AsyncPaginator` aceita um QuerySet de `aobjects` ou de `aq()` do jeito que está:

```python
from django.core.paginator import AsyncPaginator
from django.http import JsonResponse


async def book_list(request):
    paginator = AsyncPaginator(Book.aobjects.order_by("title", "pk"), per_page=25)
    page = await paginator.aget_page(request.GET.get("page"))
    books = await page.aget_object_list()
    return JsonResponse(
        {
            "books": [book.title for book in books],
            "page": page.number,
            "pages": await paginator.anum_pages(),
        }
    )
```

São duas consultas, a contagem e as linhas, mais as de `prefetch_related()`, se houver. Sem nenhuma linha, no máximo a contagem. Uma página do mesmo paginador lida depois não conta de novo. Todos os métodos do paginador e das suas páginas funcionam, e também `async for` sobre ambos; `len(page)` e `page[0]` só funcionam depois de `aget_object_list()`.

- Passe um QuerySet, não o manager: `AsyncPaginator(Book.aobjects, 25)` lança `TypeError` ao ler uma página, porque um manager não aceita slices.
  `Book.aobjects.order_by("pk")` é um QuerySet. Sem uma ordem, de `order_by()` ou do `Meta.ordering` do modelo, o Django avisa (`UnorderedObjectListWarning`), porque então linhas podem faltar ou aparecer duas vezes.
- Um template não pode usar `await`, então leia na view o que ele precisa e passe para ele. Depois de `aget_object_list()`, um template pode percorrer a própria página, mas `page.has_next` e similares não existem ali: com a configuração padrão do Django, não mostram nada, sem erro.
- O `Paginator` do Django é síncrono e lança `SyncEvaluationError` com esses QuerySets. Com um QuerySet de `Book.objects`, o `AsyncPaginator` consulta em uma thread, na conexão do Django.
- Os frameworks de API têm paginadores próprios: veja [frameworks de API](api-frameworks-PT.md).

## Consultas executadas com frequência: `declare()`

O Django monta e compila uma consulta de novo a cada avaliação. Para uma que toda requisição executa, declare-a uma única vez, com
um `Param` para cada valor que muda:

```python
from asyncopation import Param, declare

book_by_pk = declare(Book.objects.select_related("author").filter(pk=Param("pk")))
recent = declare(
    Book.objects.filter(author=Param("author"), pages__gte=Param("pages")).order_by("-pk")[:20]
)

book = await book_by_pk.aget(pk=1)
books = await recent.alist(author=1, pages=100)
```

`alist()`, `aget()` e `afirst()` dão o mesmo que dariam para o QuerySet com esses valores, com o SQL do Django, e gastam
cerca de metade do tempo de CPU nesta biblioteca. `prefetch_related()`, `values()`, `only()` e slices funcionam como de costume.

- Um `Param` pode ser comparado com uma coluna por `=`, `__gt`, `__gte`, `__lt` e `__lte`. Em uma lista (`__in`), um padrão de busca, um campo booleano ou
  JSON, um transform (`__year`), uma expressão, uma união ou um `Prefetch`, ele lança `NotImplementedError`.
- `None` lança `ValueError`: `filter(field__isnull=True)` é outra consulta. Para uma relação, passe a chave, e não o objeto.
- Tudo, exceto os `Param`s, fica fixo quando `declare()` é executado. Um manager que filtra pelo tenant atual ou um
  `timezone.now()` no QuerySet é avaliado uma única vez, na importação: transforme esse valor em um `Param`.
- Com uma função de fuso horário (`TruncDate`, `__date`), uma subconsulta, uma união, um filtro sobre uma função de janela, uma classe própria de expressão, relação ou
  consulta, ou uma classe de campo própria em uma constante ou em uma expressão, o resultado está certo, mas a consulta é
  compilada todas as vezes. Um campo desses que é apenas selecionado, usado na ordenação ou comparado com um `Param` não faz diferença, a menos que tenha um `select_format()`.

## `ain_bulk()`

`ain_bulk(field_name=...)` seleciona, junto com as linhas, um `field_name` que `defer()` / `only()` deixou de fora,
enquanto o Django o carrega com uma consulta por objeto. Uma relação usada como chave (`author`)
não é carregada para você (`FieldFetchBlocked`): adicione `select_related("author")` ou use a coluna dela (`author_id`).

## `prefetch_related()`

`prefetch_related()` aceita o mesmo que o do Django: nomes, lookups aninhados, objetos `Prefetch` com um
QuerySet (inclusive com slice) e `to_attr`, `GenericPrefetch` e todas as relações (chaves estrangeiras e
um-para-um nos dois sentidos, muitos-para-muitos, chaves estrangeiras genéricas e relações genéricas), e executa as instruções
do Django:

```python
authors = await Author.aobjects.prefetch_related(
    "books__tags",
    Prefetch("books", Book.objects.filter(published=True), to_attr="published"),
).alist()
[book.title for book in authors[0].published]  # nenhuma consulta
```

O que difere do ORM síncrono: as chaves adiadas com `only()` / `defer()` são carregadas com uma única consulta para
todas as linhas, em vez de uma por linha; os objetos carregados lançam uma exceção no acesso lazy, como qualquer outro objeto que o
Asyncopation carrega (`await obj.afetch(...)`), seja qual for o `fetch_mode()` que o QuerySet do `Prefetch`
peça; e, quando o prefetch falha ou é cancelado, o próximo `alist()` executa o QuerySet inteiro de novo. Um
prefetcher seu (um atributo com um método `get_prefetch_querysets`) e uma subclasse dos
descritores de relação do Django que sobrescreve o que constrói seu manager lançam `NotImplementedError`.

Para objetos que você já tem, `aprefetch_related_objects()` aceita os mesmos lookups. É o `prefetch_related_objects()` do Django:

```python
from asyncopation import aprefetch_related_objects

await aprefetch_related_objects(authors, "books__tags")
```

Os objetos podem vir de `aq()` ou do ORM do próprio Django e precisam ser de um único modelo. O que já está carregado não é
carregado de novo, e o que a função carrega lança uma exceção no acesso lazy. Duas diferenças em relação ao Django:

- Passe objetos carregados, como a lista que `alist()` retornou. Um QuerySet lança `SyncEvaluationError`, a menos que seja um
  do Django que já tenha suas linhas.
- Os seus próprios objetos mantêm o fetch mode deles. O que é lido deles no caminho de um lookup lança uma exceção quando não está carregado, onde o
  Django executa uma consulta: uma relação lida por uma property sua, ou uma chave estrangeira genérica cujo objeto está carregado mas cuja chave
  mudou desde então.

## Classes de QuerySet com `count()` ou `get()` próprios

O `acount()` do Django chama o `count()` da sua classe de QuerySet em uma thread. `aq(qs).acount()` não pode fazer isso, então lança `NotImplementedError` até que a classe diga qual é a versão assíncrona:

```python
from asyncopation import aq_base, async_override


class BookQuerySet(models.QuerySet):
    def count(self):
        return cache.get("books") or super().count()

    @async_override
    async def acount(self):
        return await cache.aget("books") or await aq_base(self).acount()
```

- `aq_base(self).acount()` equivale a `super().count()`; `super().acount()` executaria o do Django, em uma thread. As outras regras são as [das escritas](writing-PT.md#classes-de-queryset-e-de-manager-com-métodos-próprios).
- Isso vale para `get`, `first`, `last`, `earliest`, `latest`, `count`, `exists`, `contains`, `aggregate`, `in_bulk` e `explain`, e também onde o Django chama um deles internamente: `acontains()` executa o seu `aexists()`;
  `aearliest()`, `alatest()`, `aget_or_create()` e `aupdate_or_create()` executam o seu `aget()`. `afetch()` faz isso com o manager base do modelo que carrega; `arefresh_from_db()`, com o do modelo do objeto ou com o QuerySet em `from_queryset=`.
- Um prefetch, uma exclusão ou uma escrita que precisa carregar uma chave que você adiou (`only()`, `defer()`) faz isso com uma única consulta para todos os objetos. Um manager base com um `get()` próprio ou um `aget()` próprio marcado é recusado nesse caso: selecione a chave ou carregue-a antes com `afetch(obj, "author_id")`.
- Um `count()` que só uma classe de **manager** sobrescreve não é chamado, como no `acount()` do Django. Um `acount()` marcado de uma classe de manager é chamado.
- Uma [consulta declarada](#consultas-executadas-com-frequência-declare) recusa `aget()` e `afirst()` quando a classe tem os seus próprios: use `aq(qs)` nesse caso.

## Classes que mudam as linhas durante a leitura

Algumas classes de QuerySet sobrescrevem `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` ou `__aiter__()` para mudar as linhas que o Django leu.
O Asyncopation não chama esses métodos para as linhas de uma consulta, e não lança erro, porque alguns não mudam nada ou só mudam em certos casos. As linhas podem então ser diferentes das do Django.
`manage.py check` avisa sobre eles (`asyncopation.W004`), e também sobre uma classe de manager com um `aiterator()` próprio, com o nome do modelo, da classe e do método:

- Veja o que o método faz. O que o SQL pode fazer vai em `get_queryset()` ou `annotate()`, que são aplicados. Se não, faça depois de `alist()`, ou leia com o QuerySet do Django.
- Se a sobrescrita não afeta o que você lê, silencie o aviso nos settings. O Django o silencia para todos os modelos:

```python
SILENCED_SYSTEM_CHECKS = ["asyncopation.W004"]
```

- A verificação olha os managers dos modelos com `aobjects` e dos `AsyncModel`, e chama o `get_queryset()` que eles sobrescrevem. Se ele consulta o banco, também o faz aqui.
  Um erro nele é ignorado. Se mais tarde ele retorna outra classe, por exemplo em uma requisição, a verificação não a viu.
- Ela não vê código que só usa `aq()` com outros modelos, um modelo relacionado sem `aobjects` que um prefetch lê, um manager que um descritor cria ao ser lido (`history` do django-simple-history),
  um método definido em uma instância de QuerySet nem um pacote que altera a própria classe `QuerySet` do Django.

## SQL puro: `raw()`

```python
books = await aq(Book.objects).raw("SELECT * FROM catalog_book WHERE pages > %s", [300]).alist()

async for book in Book.aobjects.raw("SELECT id, title, pages * 2 AS twice FROM catalog_book"):
    print(book.title, book.twice)
```

Ele recebe os argumentos do `raw()` do Django e devolve os mesmos objetos ([ADR-0022](../adr/0022-raw-queries.md)). Uma coluna que não é um campo se torna um atributo. Um campo que a
instrução deixa de fora lança uma exceção quando você o lê, até que `afetch()` o carregue. `prefetch_related()` e `using()` funcionam, e `aq()` também aceita um
`RawQuerySet` que você já tenha. Como no Django, passe os valores como parâmetros, nunca no texto do SQL.

- Todas as linhas são carregadas de uma vez, também com `async for`. Para um resultado grande, use o [`aiterator()`](#ler-muitas-linhas-aiterator) de uma consulta normal.
- Em um lookup, passe as linhas: `filter(author__in=await authors.alist())`. A consulta raw em si lança `SyncEvaluationError` ali.
- Uma instrução que não retorna linhas é executada e depois lança `TypeError`.
- Uma instrução que escreve e retorna linhas (`UPDATE ... RETURNING`) é executada duas vezes quando duas chamadas de `alist()` rodam ao mesmo tempo. Uma segunda chamada feita depois que a primeira obteve suas
  linhas, mesmo após um `prefetch_related()` que falhou, não escreve de novo.
- Uma subclasse de `RawQuerySet` lança `NotImplementedError`.

## `aobjects`: o nível do manager

Um modelo que declara `aobjects = AsyncObjects()` (um de terceiros o recebe com
`AsyncObjects.attach(Model)`) tem um objeto no nível do manager ao lado de `objects` (ADR-0009). Ele não é um
`Manager` do Django e nunca substitui `objects`. Está vinculado ao manager padrão do modelo e
se comporta como ele:

- Os métodos de QuerySet retornam um `AsyncQuerySet` (`Book.aobjects.filter(...)`, os métodos de um QuerySet
  personalizado), assim como os métodos definidos apenas no manager (`Book.aobjects.published()`).
  `Book.aobjects.all()` segue a sobrescrita de `all()` do manager, como faz `Book.objects.all()`.
- Os métodos de avaliação estão disponíveis: `await Book.aobjects.aget(pk=1)`, `alist()`, `afirst()`, `acount()`,
  `aexists()`. Cada chamada executa sua própria consulta, como em um manager.
- O que um manager não consegue fazer exige `.all()` antes: slices (`Book.aobjects.all()[:20]`), `|` / `&` /
  `^`, `.queryset` e `async for`.
- `Book.aobjects.db_manager("replica")` mantém a sua subclasse, e `aq(Book.aobjects)` é um
  `AsyncQuerySet` novo.
- Corrotinas e geradores assíncronos que um manager do Django define (`UserManager.acreate_user`,
  `aget_by_natural_key`) lançam `NotImplementedError`, porque rodam sobre `sync_to_async` (uma
  thread). O mesmo vale para um método de manager que retorna uma corrotina ou um gerador assíncrono.
- Métodos de manager ou de QuerySet que consultam de forma síncrona (`create_user`, `get_by_natural_key`,
  `return self.first().title`) continuam lançando `SynchronousOnlyOperation`.

Escreva a lógica assíncrona do manager em uma subclasse. Ela acessa a API de QuerySet por meio de `self` e faz seu
I/O com os métodos de avaliação, então não há passagem por uma thread:

```python
from asyncopation import AsyncObjects


class BookAsyncObjects(AsyncObjects):
    async def apublished_by(self, author):
        return await self.filter(author=author, published=True).alist()

    async def aget(self, *args, **kwargs):  # os métodos de avaliação podem ser sobrescritos
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # modelo de terceiros: BookAsyncObjects.attach(Book)
```

O que saber sobre as subclasses:

- `self.model` é a classe da qual o objeto foi lido (um modelo filho ou proxy vincula o seu próprio), e
  `model` e `name` não podem ser redefinidos (`TypeError`).
- Nomes que começam com `_asyncopation_` são reservados para o mecanismo de vinculação. Isso não é
  verificado, então não defina nomes assim em uma subclasse.
- `super()` alcança apenas o que `AsyncObjects` define (os métodos de avaliação). Não alcança nomes
  repassados ao manager. Chame o método do próprio manager com `super().__getattr__("published")(...)`, ou um método
  de QuerySet com `aq(self).filter(...)`.
- A sobrescrita de um método de avaliação vale apenas para a chamada no nível do manager. `Book.aobjects.filter(...).aget()`
  e `aq(Book.aobjects).aget()` vão para o `AsyncQuerySet` e não passam por ela, assim como sobrescrever
  `Manager.get` não muda `Book.objects.filter().get()`. Uma sobrescrita usada para controle de acesso
  precisa cobrir também os métodos encadeáveis.

Um `create_user` assíncrono é um método de subclasse como
`return await self.acreate(username=username, password=make_password(password))`. `make_password`
calcula o hash no event loop e o bloqueia durante o tempo de CPU do hash.

`aobjects` não recusa um modelo que foi trocado por outro (swapped); vincule-o ao modelo em uso.

## Managers relacionados e relações genéricas

`aq()` aceita um manager relacionado como aceita um QuerySet: chaves estrangeiras reversas, muitos-para-muitos nos dois
sentidos, chaves estrangeiras reversas com chave primária composta e relações genéricas, com todos os métodos de avaliação e qualquer
encadeamento. Um manager com prefetch é lido do seu cache de prefetch, sem nenhuma instrução, como o manager
síncrono o lê.

```python
books = await aq(author.books.filter(published=True)).alist()
tags = await aq(book.tags).acount()
has_editions = await aq(book.editions).aexists()  # FK reversa com chave primária composta
```

Uma relação genérica (`GenericRelation`, como `author.comments`) precisa do seu ContentType antes que
`aq()` seja executado: o descritor do Django o procura quando `author.comments` é lido, e com o cache de
ContentType vazio essa busca é uma consulta síncrona; por isso, em uma corrotina ela lança
`SynchronousOnlyOperation`. Preencha antes o cache do Django com `aprime_content_types()`, que executa a
busca no driver do próprio Asyncopation (ADR-0012):

```python
import asyncopation

# uma vez, na inicialização (p. ex., após `await asyncopation.setup()` no seu handler de lifespan):
# todas as linhas de ContentType do banco de dados padrão, uma consulta
await asyncopation.aprime_content_types()

# ou por modelo; um modelo que já está no cache não custa nenhuma consulta
await asyncopation.aprime_content_types(Author, Book)

# por banco de dados: o cache é por alias, e o descritor lê o alias de onde a instância veio
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # author lido de "replica"
```

- Sem argumentos (também com uma lista vazia desempacotada, `aprime_content_types(*[])`), ela carrega as linhas do
  alias, mas **não consegue informar que falta uma linha**: um modelo sem uma
  linha de ContentType ainda faz a consulta (e lança `SynchronousOnlyOperation`) quando sua relação genérica
  é lida. Passe os modelos para que isso seja informado: um modelo sem linha lança
  `ContentType.DoesNotExist` depois que as linhas encontradas são guardadas no cache. A função nunca cria linhas
  (a busca do próprio Django criaria); execute `migrate`.
- Passar uma instância não preenche o cache do alias de onde ela veio: passe `using=instance._state.db`.
- `using=None` preenche o cache do alias que o router escolhe para ContentType, que é também o alias que um join
  por meio de uma relação genérica (`Book.objects.filter(comments__body=...)`) lê enquanto o Django gera
  o SQL; com o cache vazio, esse join lança `CompileOnlyConnectionError`.
- O cache é global no processo, e o Django o esvazia em `ContentType.objects.clear_cache()`
  (`flush`, `TransactionTestCase`, `remove_stale_contenttypes`): preencha-o de novo depois disso.
- É necessário ter `django.contrib.contenttypes` em `INSTALLED_APPS` (caso contrário, `ImproperlyConfigured`);
  `import asyncopation` nunca o importa.

## Os avisos de descontinuação do Django

Alguns deles apontam para um arquivo do Asyncopation em vez da sua linha: `select_related()` sem argumentos, um `%` em um
alias de coluna, `exact=None` de JSONField e uma sobrescrita de `from_db()` sem `fetch_mode`. (Nos dois primeiros, um
método seu de QuerySet ou de manager que faz a chamada descontinuada é informado corretamente.) Por isso, com os avisos ativados
(`-W default`, `python -X dev`), um aviso desses é mostrado uma vez por processo, ou uma vez por modelo no caso de `from_db()`, e uma
regra de `filterwarnings` para o seu módulo não corresponde a ele. Filtre por mensagem ou categoria, e execute com `-W error`
para obter um traceback que inclua a sua linha. Esta é uma limitação conhecida
([ADR-0006](../adr/0006-public-api-attachment.md), Decisão 2, #84).
