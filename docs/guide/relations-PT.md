<!-- i18n: source=docs/guide/relations.md source-sha256=44b1a394eb56 -->
# Carregamento de relações: `afetch()`

Ler uma relação ou um campo adiado que `aq()` / `aobjects` não carregou lança
`FieldFetchBlocked`. Carregue-o com `afetch()`; depois disso, o acesso normal ao atributo funciona
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)):

```python
from asyncopation import AFETCH_ONE, AsyncFetch, AsyncObjects, afetch


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()  # opcional: `await book.afetch("author")`
    author = models.ForeignKey(Author, on_delete=models.CASCADE)


books = await Book.aobjects.filter(published=True).alist()
author = await afetch(books[0], "author")  # os autores de todos os livros em `books`: uma consulta
books[1].author  # já carregado: nenhuma consulta, nenhum erro
profile = await afetch(author, "profile", mode=AFETCH_ONE)  # somente este autor
AsyncFetch.attach(User)  # `await user.afetch(...)` em um modelo que você não pode editar

books = await Book.aobjects.only("id").alist()
title = await afetch(books[0], "title")  # o título de todos os livros: uma consulta
author = await afetch(books[0], "author")  # carrega primeiro o `author_id` adiado: duas consultas
```

## Uma consulta para todas

`await afetch(instance, name)` retorna, ou lança, o mesmo que `instance.<name>` nos fetch modes do Django:

| `mode` | O do Django | |
|---|---|---|
| `AFETCH_PEERS` (padrão) | `FETCH_PEERS` | carrega a relação de cada *peer* que não a tem, em uma única consulta |
| `AFETCH_ONE` | `FETCH_ONE` | carrega-a somente para esta instância |

**Peers** são as instâncias que uma mesma consulta carregou e que ainda estão vivas: as de um `alist()`, as de um nível de
`select_related`, as de um `afetch()` anterior ou as que o ORM síncrono carregou em `FETCH_PEERS`. Uma
instância sem peers (o resultado de um `aget()`, uma desserializada com pickle, um pai de MTI construído a partir do filho) carrega a sua.

O que `afetch()` carrega também lança uma exceção no acesso lazy e volta a formar um grupo de peers, então o próximo `afetch()` nesses objetos também
usa uma única consulta.

## O que é carregado

| `name` | Consultas |
|---|---|
| uma chave estrangeira, ou uma relação um-para-um em qualquer dos dois sentidos | uma |
| uma `GenericForeignKey` | uma por content type entre os peers, e uma por linha de `ContentType` que o cache do Django não tem |
| um campo adiado, por nome ou attname (`"title"`, `"author_id"`) | uma |
| uma relação cuja coluna de chave está adiada | duas: a chave e depois a relação |
| qualquer coisa já carregada ou atribuída | nenhuma |

Chaves estrangeiras reversas, muitos-para-muitos e `GenericRelation` lançam `TypeError`: avalie `aq(instance.<name>)` em vez disso.

## Quando a linha não existe mais

Como no Django:

- **Uma chave estrangeira:** sozinha, `DoesNotExist`. Com peers, a relação é guardada no cache como None: essa
  leitura e as seguintes lançam `RelatedObjectDoesNotExist`, ou dão None se a chave estrangeira aceita NULL.
- **Uma chave estrangeira genérica:** None, nunca `DoesNotExist`. Se falta a linha de `ContentType`, é lançada `ContentType.DoesNotExist`; a linha
  não é criada.
- **Um campo adiado:** `DoesNotExist`. Um peer cuja linha não existe mais continua adiado.
- **Uma instância não salva** lança, para um campo adiado, o `AttributeError` do Django.

## Detalhes

- **Recarregar apenas uma chave** descarta uma relação em cache que pertence a ela, como faz `refresh_from_db(fields=[...])`
  do Django: o autor em cache em um livro cujo `author_id` é recarregado.
- **`ContentType.objects.clear_cache()`** faz com que a próxima leitura de uma chave estrangeira genérica carregada consulte de novo, o que
  lança `SynchronousOnlyOperation` em uma corrotina: chame `afetch()` de novo.
- **Outras tarefas.** Uma relação que outra tarefa guarda no cache, ou um valor de campo que ela escreve, enquanto a consulta é executada, é mantida e retornada.
  Se a chave da instância mudar nesse meio-tempo, `afetch()` é executado de novo para a nova chave. (Um campo recarregado para uma
  instância atualiza os caches de relação que dependem dele, como no Django; as regras exatas estão no ADR-0010,
  Decisão 2.)
- **Um `afetch()` cancelado** deixa as relações e os campos como estavam. Uma coluna de chave que ele já tinha carregado continua carregada.
- **O seu próprio código no modelo.** Uma sobrescrita de `refresh_from_db()` não é chamada. Uma sobrescrita de `from_db()` que lê outro
  campo adiado depois de `super().from_db()` recebe `FieldFetchBlocked`; um `__init__` ou um handler de `post_init` que
  faz isso recebe `SynchronousOnlyOperation`, como com [`aq()`](reading-PT.md).

## Sem suporte

Estes casos lançam `NotImplementedError`:

- um modelo relacionado cujo manager base usa select for update, quando uma consulta o carregaria, e um campo adiado de um modelo assim;
- uma subclasse dos descritores de relação do Django que sobrescreve `get_object`, `fetch_one`, `fetch_many` ou
  `get_prefetch_querysets`. Outra subclasse funciona como sua classe base, sem o seu próprio `__get__`;
- uma subclasse de `DeferredAttribute` que sobrescreve `fetch_one`, `fetch_many` ou `_check_parent_chain`. Uma que sobrescreve
  `__get__` ou `__set__`, como faz `FileDescriptor`, é usada como está;
- uma chave adiada que é lida por meio de uma classe de descritor sua;
- um `ImageField` adiado com `width_field` / `height_field`: seu handler lê as dimensões de forma síncrona.
