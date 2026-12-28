<!-- i18n: source=docs/guide/writing.md source-sha256=6e800ed0e4ad -->
# Escrita e exclusão de dados

## Criar e salvar

```python
from asyncopation import aq, asave

book = await Book.aobjects.acreate(title="Dune", author=author)
book.title = "Dune Messiah"
await asave(book)  # book.save()
await asave(book, update_fields=["title"])
await Book.aobjects.abulk_create([Book(title="a", author=author), Book(title="b", author=author)])
await aq(author.books).acreate(title="c")  # adiciona author=author, como author.books.create()

tag, created = await Tag.aobjects.aget_or_create(name="scifi")
book, created = await Book.aobjects.aupdate_or_create({"pages": 412}, title="Dune", author=author)
await Book.aobjects.filter(author=author).aupdate(price=F("price") * 2)  # o número de linhas
await Book.aobjects.abulk_update(books, ["price"])
```

Estes são os métodos `save()`, `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()`,
`update()` e `bulk_update()` do Django, com os mesmos argumentos, resultados, instruções, erros e sinais `pre_save` / `post_save` ([ADR-0014](../adr/0014-async-writes.md)). `asave` é uma função
porque o Django já define `obj.asave()`, que salva em uma thread na conexão do próprio Django ([`AsyncModel`](#asyncmodel-a-sintaxe-do-django) o substitui). O mesmo acontece com
`QuerySet.acreate()`, `aget_or_create()` e os demais: use `aq(...)` ou `aobjects`.

> **Atenção.** Dentro de `async_atomic`, `obj.asave()`, `obj.adelete()`, `objects.acreate()` e `book.tags.aadd()` lançam
> `TransactionEscapeError`: eles escreveriam fora da transação
> ([transações](transactions-PT.md#os-métodos-do-próprio-django-não-fazem-parte-do-bloco)).

## `AsyncModel`: a sintaxe do Django

```python
from asyncopation import AsyncModel


class Book(AsyncModel, models.Model):  # AsyncModel vem primeiro
    title = models.CharField(max_length=200)


await book.asave()
await book.arefresh_from_db(fields=["title"])
await book.adelete()
```

O mixin substitui esses três métodos pelos do Asyncopation, com os argumentos do Django; assim, eles usam a conexão do Asyncopation e participam do
seu bloco `async_atomic`. Ele não adiciona nenhum campo e não precisa de migração. Os managers continuam como estão: use `aobjects` ou `aq()`
([ADR-0019](../adr/0019-async-model.md)).

- **Um modelo que sobrescreve `save()`, `delete()` ou `refresh_from_db()`** precisa também da versão `async def`, na mesma classe ou em
  uma derivada dela. Termine-a com `super()`, não com `asave(self)`, que a chamaria de novo; nenhum decorador é necessário. Cada classe que sobrescreve um deles precisa da sua própria
  versão, inclusive as classes base. Caso contrário, e também para um método desativado
  (`delete = None`), o método lança `NotImplementedError`, e `manage.py check` aponta o modelo
  (`asyncopation.W001`, `asyncopation.W002`).
- **Uma classe base que você não pode alterar** e que sobrescreve apenas `save()`: faça o trabalho dela no seu `asave()` e decore-o com
  `@async_override`. O mesmo funciona para `delete()` e `adelete()`.
- **Outros trechos de código que chamam `obj.asave()`** também mudam de conexão. Dentro do `transaction.atomic()` do Django, e portanto em uma `TestCase`, uma
  escrita dessas não faz parte daquela transação ([testes](testing-PT.md)).
- **A migração de um modelo novo** menciona `asyncopation.AsyncModel` como classe base. Edite-a quando remover o pacote.

```python
class Article(AsyncModel, models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await super().asave(*args, **kwargs)
```

## Recarregar uma instância

```python
from asyncopation import arefresh_from_db

await arefresh_from_db(book)  # book.refresh_from_db()
await arefresh_from_db(book, fields=["price"])
await arefresh_from_db(book, from_queryset=Book.objects.select_for_update())  # em async_atomic
```

Como no Django, recarrega todos os campos que não estão adiados e descarta as relações em cache. Um modelo que sobrescreve
`refresh_from_db()` ou `arefresh_from_db()` é recusado: chame o método dele.

## Modelos que sobrescrevem `save()`

Um modelo que sobrescreve `save()` é recusado com `NotImplementedError`: esse método é síncrono,
e ignorá-lo faria perder o que ele faz. Dê ao modelo o equivalente assíncrono, e `asave(obj)`, `acreate()`,
`aget_or_create()` e `aupdate_or_create()` o chamam:

```python
from asyncopation import asave_base, async_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @async_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # não super().asave(): o Django salva em uma thread
```

`manage.py check` aponta os modelos com `aobjects` ou `AsyncModel` que ainda precisam de um (`asyncopation.W001`). Um `asave()` sem o decorador é recusado, assim como um `save()` definido em uma subclasse da classe cujo
`asave()` ela herda. `AbstractBaseUser.save()` tem suporte como está. Uma classe que sobrescreve uma
etapa interna (`save_base()`, `_do_update()`, o `_update()` de um manager base, ...) também é
recusada. `delete()` funciona da mesma forma: decore um `async def adelete()` que chame `adelete_base(self)`, e `adelete(obj)` o chama. As duas funções base equivalem a `super()`: quando uma classe que vem depois da sua também tem um método
decorado, elas chamam esse método. Como no Django, `aupdate()`, `abulk_create()` e `abulk_update()` não chamam `save()` nem enviam
sinais.

## Classes de QuerySet e de manager com métodos próprios

O mesmo decorador marca a versão assíncrona dos métodos `create()`, `bulk_create()`, `update()`, `bulk_update()`,
`get_or_create()` ou `update_or_create()` próprios de um QuerySet ou de um manager, e do `delete()` de um QuerySet
([ADR-0023](../adr/0023-declared-async-overrides.md)):

```python
from asyncopation import aq, async_override


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        return self.update(deleted_at=now())

    @async_override
    async def adelete(self):
        return await aq(self).aupdate(deleted_at=now())
```

`aq(qs).adelete()` a chama. O mesmo faz toda escrita que executa o método internamente: `aclear()` de uma relação genérica; no caso de `create()`, `aget_or_create()`; no caso de `update()`, uma exclusão que altera
uma chave estrangeira. Como no Django, uma cascata não chama o `delete()` dos QuerySets que alcança.

- **`aq(self)`** equivale a `self`, e **`aq_base(self)`** equivale a `super()`: onde o método síncrono chama `super().create(...)`, chame `await aq_base(self).acreate(...)`. A chamada prossegue depois
  da classe em que está escrita, com a próxima classe que tenha uma versão assíncrona, e com o comportamento do Django quando não resta nenhuma. Uma sobrescrita síncrona no meio do caminho que não tenha versão assíncrona é recusada com `NotImplementedError`, não ignorada. `aq(self).adelete()` dentro de `adelete()` chama a si mesmo sem fim, e `super().adelete()` acaba no do Django, em uma thread.
- Para um manager, `aq_base(self)` prossegue então com a classe de QuerySet do manager, como faz `super().create()`.
- Isso vale em um método de qualquer nome. Fora das classes, indique a classe depois da qual prosseguir: `await aq_base(qs, behind=SoftDeleteQuerySet).adelete()` realmente exclui as linhas, como faz `super(SoftDeleteQuerySet, qs).delete()`.
  Sem isso, a chamada lança `NotImplementedError`, porque uma versão seria ignorada. O mesmo vale em um método sob um decorador que o esconde (um sem `functools.wraps`, ou `functools.partialmethod`). `asave_base()` e `adelete_base()` também aceitam `behind=`.
- Só a escrita em si pula a sua versão: `aq_base(self).filter(...)` é de novo um `aq()` normal.
- Uma sobrescrita sem versão assíncrona é recusada com `NotImplementedError` antes que qualquer coisa seja escrita, assim como uma versão em uma classe base da classe que sobrescreve.
- Tudo isso vale também para [os métodos de leitura](reading-PT.md#classes-de-queryset-com-count-ou-get-próprios), como `count()` e `acount()`.

## Adicionar a uma relação

`aq()` de um manager relacionado tem as formas assíncronas de `add()`, `remove()`, `clear()` e `set()` do Django
([ADR-0021](../adr/0021-related-manager-writes.md)):

```python
tags = aq(book.tags)
await tags.aadd(tag, 7)  # objetos ou chaves primárias
await tags.aremove(tag)
await tags.aset(Tag.objects.filter(name__startswith="sf"))  # um QuerySet é lido de forma assíncrona
await tags.aclear()
await tags.acreate(name="classic")  # cria a tag e a adiciona

# through_defaults: os outros campos do modelo through
await aq(person.clubs).aadd(club, through_defaults={"role": "member"})
await aq(author.books).aadd(book)  # FK reversa: um UPDATE; bulk=False salva cada livro
```

Eles executam as instruções do Django nas transações do Django, enviam `m2m_changed` e funcionam dentro de `async_atomic`. O que difere:

- `aremove()` e `aclear()` de uma chave estrangeira reversa precisam de uma chave que aceite NULL, como no Django (`AttributeError`). Em uma relação genérica, eles excluem
  os objetos.
- **Os receptores de `m2m_changed` sempre rodam dentro de uma transação**, mesmo quando você não abriu nenhuma. Um receptor síncrono que escreve com o ORM do Django lança
  `TransactionEscapeError`, um `async def` que faz consultas lança `ConcurrentQueryError`, e a escrita é revertida.
- **`acreate()`, `aget_or_create()` e `aupdate_or_create()` por meio de um manager muitos-para-muitos são duas transações**, como no Django: o objeto e depois sua relação. Um cancelamento entre as duas deixa o
  objeto sem sua relação. Coloque `async_atomic` em volta da chamada quando isso importar.
- Os callables em `through_defaults` rodam no event loop: não devem fazer consultas.
- São recusados com `NotImplementedError`, a menos que tenham [uma versão assíncrona](#classes-de-queryset-e-de-manager-com-métodos-próprios): um modelo `through` cujo
  manager padrão sobrescreve `bulk_create()` ou `delete()`, um modelo relacionado cujo manager sobrescreve `update()` ou `delete()`, e `bulk=False` para um modelo
  que `asave()` ou `adelete()` recusa.
- As chaves adiadas dos objetos passados são carregadas em uma única consulta, e o router de escrita é consultado uma vez por chamada.
- Com `bulk=False`, um receptor de save ou de delete não pode carregar de forma lazy uma relação de um objeto que `aremove()` ou `aclear()` leu: use `afetch()`.

## O que saber sobre as escritas

- **Sinais.** Dentro do seu próprio bloco `async_atomic`, nenhum receptor de `post_save` pode usar a
  transação do bloco, então o receptor comum que "cria um perfil para um usuário novo" não funciona ali. Um
  síncrono roda em uma thread na conexão do próprio Django: uma escrita lança `TransactionEscapeError`, e uma leitura não vê
  a linha não confirmada. `aget_or_create()` e `aupdate_or_create()` abrem eles mesmos um bloco assim. Um `async def` roda em uma tarefa própria, então sua consulta lança
  `ConcurrentQueryError`. Faça esse trabalho depois de `await asave(...)`, ou no `asave()` do modelo, depois de
  `asave_base()`. Fora de um bloco, escreva o receptor como um `async def` que usa o Asyncopation.
- **`Field.pre_save()` e `get_db_prep_save()` rodam no event loop**, enquanto a instrução é montada. Uma
  consulta, uma transação ou um `on_commit()` no banco de dados em que se está escrevendo lança
  `CompileOnlyConnectionError` ali. Um novo upload em um
  `FileField` é gravado no storage por `pre_save()`, o que bloqueia o loop: salve antes o arquivo em uma thread
  (`await asyncio.to_thread(obj.file.save, name, content, save=False)`).
- **Os validadores de senha** são informados da nova senha de um usuário (`password_changed()`) no event loop, depois que a
  linha é salva. Um que consulte o banco de dados lança uma exceção ali.
- **Os campos adiados** que o salvamento lê são carregados com uma consulta cada um, quando o Django os carregaria.
- **Cancelamento.** O salvamento cancelado de uma linha ainda pode ser confirmado pelo servidor, enquanto a instância
  parece não salva. Use `async_atomic` quando isso importar. O salvamento de um modelo multi-table é revertido.
- **`aget_or_create()` só é seguro contra uma criação concorrente com uma restrição de unicidade** sobre o que ele
  procura, como no Django: o `IntegrityError` da tarefa mais lenta é seguido de uma segunda leitura. Dentro do
  seu próprio bloco `async_atomic`, em uma conexão configurada para `REPEATABLE READ` ou mais estrito (o padrão do Django é
  `READ COMMITTED`), essa leitura pode não ver a linha da outra tarefa, e o `IntegrityError` é lançado.
- **`aupdate_or_create()`** bloqueia a linha que encontra até o fim da sua transação, ou do seu
  bloco `async_atomic`.
- Os objetos que esses métodos retornam lançam uma exceção no acesso lazy, como os que `aq()` carrega.

## Excluir

```python
from asyncopation import adelete, aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()  # qs.delete()
await Book.aobjects.filter(pages__lt=10).adelete()
await adelete(book)  # book.delete()
await adelete(restaurant, keep_parents=True)  # mantém a linha do modelo pai, Place
```

Os dois retornam `(total, {"app.Model": count, ...})`, seguem todas as regras `on_delete` dos modelos que alcançam, enviam `pre_delete` /
`post_delete` e limpam as pks, como no Django ([ADR-0013](../adr/0013-async-collector-and-adelete.md)). Os métodos
`QuerySet.adelete()` e `Model.adelete()` do próprio Django continuam rodando em uma thread.

Como em um manager do Django, não há `adelete()` diretamente em `Book.aobjects` ou `aq(Book.objects)`: filtre antes ou chame `.all()`.

**A exclusão é uma única transação.** Primeiro as linhas relacionadas são coletadas, o que só faz leituras; depois as linhas são excluídas em
`async_atomic(savepoint=False)`, que se junta a um bloco seu.

- O que recusa a exclusão (`ProtectedError`, `RestrictedError`, algo sem suporte) é lançado antes que qualquer coisa seja escrita.
  Quando você o captura, o seu próprio bloco continua utilizável.
- Quando a exclusão em si falha (um erro do banco de dados, uma exceção em um receptor) e você captura isso dentro do seu próprio bloco, o bloco
  lança `TransactionManagementError` no fim ([Transações](transactions-PT.md#erros-e-cancelamento)).

### Receptores de sinais de uma exclusão

- **Os receptores síncronos** rodam em uma thread na conexão do próprio Django, fora da transação da exclusão. Uma escrita ali lança
  `TransactionEscapeError`, e a exclusão falha e é revertida. Quando o receptor deve mesmo escrever por conta própria,
  [permita isso](transactions-PT.md#sair-do-bloco-de-propósito), no receptor ou em volta de `adelete()`: nesse caso, o que ele escreve
  não é revertido, e ele pode esperar por bloqueios de linha que a exclusão mantém (defina `lock_timeout` ou
  `innodb_lock_wait_timeout`). O `transaction.on_commit` do Django é executado imediatamente ali.
- **Os receptores `async def`** não podem consultar o banco de dados da exclusão por meio do Asyncopation, nem chamar `on_commit`:
  `ConcurrentQueryError`. Em outro banco de dados podem, mas todos os receptores de um sinal compartilham um contexto, então só um por vez pode
  ter um bloco `async_atomic` ali ([detalhes](transactions-PT.md#corrotinas-que-compartilham-um-contexto)).
- As instâncias que eles recebem lançam uma exceção no acesso lazy a relações: use `afetch()`. A instância que você passa a `adelete(obj)` mantém seu próprio
  fetch mode.

### O seu código em uma exclusão

**`on_delete=SET(function)`**, uma função como padrão de um campo com `SET_DEFAULT` e os seus próprios handlers de `on_delete` são chamados no event loop. Um que não
faz consultas funciona como está. Um que faz consultas precisa de uma versão assíncrona, declarada ao lado dele:

```python
from asyncopation import async_version_of


def get_sentinel_user():
    return User.objects.get_or_create(username="deleted")[0]


@async_version_of(get_sentinel_user)
async def aget_sentinel_user():
    user, _ = await User.aobjects.aget_or_create(username="deleted")
    return user


class Comment(models.Model):
    author = models.ForeignKey(User, on_delete=models.SET(get_sentinel_user))
```

O modelo e suas migrações não mudam, e o `delete()` do próprio Django continua usando a função síncrona.
Sem a declaração, a consulta lança `SynchronousOnlyOperation`, com uma nota que menciona a função; nesse caso, nada é excluído.

Um handler recebe os argumentos do Django, e sua versão assíncrona, os mesmos:

```python
def protect_published(collector, field, sub_objs, using):
    handler = models.PROTECT if any(post.published for post in sub_objs) else models.CASCADE
    handler(collector, field, sub_objs, using)
```

- `sub_objs` já está carregado. Os handlers do próprio Django podem ser chamados a partir do seu.
- `collector` apenas anota: `collect()`, `add_field_update()`, `add_restricted_objects()` e `add_dependency()` são realizados depois do seu handler. Por isso, ele não pode
  capturar um `ProtectedError` resultante deles, nem ler `collector.data` depois de chamar um deles. Todo o restante do collector do Django lança `NotImplementedError`.
- O que uma versão assíncrona escreve (o usuário sentinela) permanece quando a exclusão falha depois, como no Django. Abra `async_atomic` em volta da exclusão para desfazer os dois.
- Não capture `Exception` em volta da consulta de uma função síncrona: isso esconde a declaração que falta.

### O que é recusado

`NotImplementedError`, antes que qualquer coisa seja escrita:

- **um modelo que sobrescreve `delete()`, ou uma classe de QuerySet que sobrescreve `delete()` (um soft delete)**, sem
  [uma versão assíncrona](#classes-de-queryset-e-de-manager-com-métodos-próprios). Ignorar a sobrescrita excluiria as linhas definitivamente;
- um modelo relacionado cujo QuerySet do manager base sobrescreve `update()` sem ter uma, quando a exclusão altera a chave estrangeira dele;
- uma classe de QuerySet que sobrescreve `_raw_delete()`, inclusive de um modelo relacionado cujas linhas seriam excluídas sem serem carregadas;
- uma função de `SET()`, um padrão ou um handler que seja ele mesmo um `async def`: o Django nunca usaria `await` nele. Use `@async_version_of`;
- uma relação genérica de terceiros com seu próprio `bulk_related_objects()`.

### Diferenças em relação ao Django

- `prefetch_related()`, `.defer()` e `.only()` no QuerySet excluído são ignorados. O Django executa as consultas de prefetch e
  as descarta.
- Os pais de um filho multi-table que não foram carregados são lidos em lotes, no banco de dados da exclusão. O Django lê
  cada um no banco de dados que o router de leitura indica.
- Uma instância no modo `FETCH_RAISE` do Django pode ser excluída; o `obj.delete()` dela pode lançar `FieldFetchBlocked`.
- Um modelo relacionado que lê campos enquanto uma instância é construída (um receptor de `post_init`, uma sobrescrita de `__init__` ou de `from_db`) é carregado
  por inteiro, assim como os objetos de um `ProtectedError` ou `RestrictedError`: lê-los não executa nenhuma consulta.
- Uma linha de `ContentType` que falta lança `ContentType.DoesNotExist` antes que qualquer coisa seja excluída. O Django a cria.
