<!-- i18n: source=docs/guide/relations.md source-sha256=44b1a394eb56 -->
# 관계 로드하기: `afetch()`

`aq()` / `aobjects`가 로드하지 않은 관계나 지연된 필드를 읽으면 `FieldFetchBlocked`가 난다. `afetch()`로 로드하면
그 뒤에는 일반 속성 접근이 동작한다([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)).

```python
from asyncopation import AFETCH_ONE, AsyncFetch, AsyncObjects, afetch


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()  # 선택: `await book.afetch("author")`
    author = models.ForeignKey(Author, on_delete=models.CASCADE)


books = await Book.aobjects.filter(published=True).alist()
author = await afetch(books[0], "author")  # `books`의 모든 책의 저자: 쿼리 한 번
books[1].author  # 이미 로드됨: 쿼리도 오류도 없다
profile = await afetch(author, "profile", mode=AFETCH_ONE)  # 이 저자만
AsyncFetch.attach(User)  # 수정할 수 없는 모델에서 `await user.afetch(...)`

books = await Book.aobjects.only("id").alist()
title = await afetch(books[0], "title")  # 모든 책의 제목: 쿼리 한 번
author = await afetch(books[0], "author")  # 지연된 `author_id`를 먼저 로드한다: 쿼리 두 번
```

## 한 번의 쿼리로 모두

`await afetch(instance, name)`은 Django의 fetch mode에서 `instance.<name>`이 돌려주거나 내는 것을 그대로 돌려주거나 낸다.

| `mode` | Django의 것 | |
|---|---|---|
| `AFETCH_PEERS` (기본값) | `FETCH_PEERS` | 아직 관계가 없는 모든 *peer*의 관계를 쿼리 한 번으로 로드한다 |
| `AFETCH_ONE` | `FETCH_ONE` | 이 인스턴스만 로드한다 |

**peer**는 한 쿼리가 로드했고 아직 살아 있는 인스턴스들이다. 한 `alist()`, 한 `select_related` 단계, 앞선 `afetch()` 한 번의
결과이거나, 동기 ORM이 `FETCH_PEERS`로 로드한 인스턴스다. peer가 없는 인스턴스(`aget()`의 결과, unpickle한 것, 자식에서 만든
MTI 부모)는 자기 것만 로드한다.

`afetch()`가 로드한 것도 지연 접근 시 예외를 내고, 서로 peer가 된다. 그래서 그 객체들에 대한 다음 `afetch()`도 쿼리 한 번이다.

## 무엇을 로드하는가

| `name` | 쿼리 수 |
|---|---|
| 외래 키, 양방향의 일대일 관계 | 1 |
| `GenericForeignKey` | peer들의 content type마다 1, Django의 캐시에 없는 `ContentType` 행마다 1 |
| 지연된 필드. 이름이나 attname(`"title"`, `"author_id"`) | 1 |
| 키 컬럼이 지연된 관계 | 2. 키를 먼저, 그다음 관계 |
| 이미 로드했거나 대입한 것 | 0 |

역방향 외래 키, 다대다, `GenericRelation`은 `TypeError`를 낸다. `aq(instance.<name>)`을 평가한다.

## 행이 사라졌을 때

Django와 같다.

- **외래 키:** 혼자이면 `DoesNotExist`. peer가 있으면 관계가 None으로 캐시되어, 그 읽기와 다음
  읽기가 모두 `RelatedObjectDoesNotExist`를 낸다. null을 허용하는 외래 키이면 None을 돌려준다.
- **generic foreign key:** None이며 `DoesNotExist`를 내지 않는다. `ContentType` 행이 없으면 `ContentType.DoesNotExist`를
  내고, 만들지는 않는다.
- **지연된 필드:** `DoesNotExist`. 행이 사라진 peer는 지연된 채로 남는다.
- **저장하지 않은 인스턴스**의 지연된 필드는 Django의 `AttributeError`를 낸다.

## 세부 사항

- **키를 혼자 다시 로드하면** Django의 `refresh_from_db(fields=[...])`처럼 그 키에 속한 캐시된 관계를 버린다. `author_id`를
  다시 로드한 책에 캐시된 저자가 그렇다.
- **`ContentType.objects.clear_cache()`** 뒤에는 로드한 generic foreign key를 읽을 때 다시 쿼리해야 하므로 코루틴에서
  `SynchronousOnlyOperation`이 난다. `afetch()`를 다시 호출한다.
- **다른 태스크.** 쿼리가 실행되는 동안 다른 태스크가 캐시한 관계나 쓴 필드 값은 유지되고 반환된다. 그 사이 인스턴스의 키가
  바뀌면 `afetch()`는 새 키로 다시 실행된다. (필드를 인스턴스 하나로 다시 로드하면 Django처럼 그 필드에 딸린 관계 캐시가
  갱신된다. 정확한 규칙은 ADR-0010 Decision 2에 있다.)
- **취소된 `afetch()`**는 관계와 필드를 그대로 둔다. 이미 로드한 키 컬럼은 로드된 채로 남는다.
- **모델에 직접 쓴 코드.** `refresh_from_db()` 오버라이드는 호출하지 않는다. `super().from_db()` 뒤에서 다른 지연된 필드를
  읽는 `from_db()` 오버라이드는 `FieldFetchBlocked`를 받고, 그렇게 하는 `__init__`이나 `post_init` 핸들러는
  [`aq()`](reading-KO.md)와 마찬가지로 `SynchronousOnlyOperation`을 받는다.

## 지원하지 않는 것

다음은 `NotImplementedError`를 낸다.

- 기본 매니저가 select for update를 하는 관계 모델을 쿼리로 로드할 때, 그리고 그런 모델의 지연된 필드
- `get_object`, `fetch_one`, `fetch_many`, `get_prefetch_querysets`를 오버라이드한 Django 관계 디스크립터의 서브클래스. 그
  밖의 서브클래스는 기반 클래스처럼 동작하며 자체 `__get__`은 쓰지 않는다
- `fetch_one`, `fetch_many`, `_check_parent_chain`을 오버라이드한 `DeferredAttribute`의 서브클래스. `FileDescriptor`처럼
  `__get__`이나 `__set__`을 오버라이드한 것은 그대로 쓴다
- 직접 만든 디스크립터 클래스로 읽는 지연된 키
- `width_field` / `height_field`가 있는 지연된 `ImageField`. 그 핸들러가 크기를 동기로 읽는다
