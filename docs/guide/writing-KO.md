<!-- i18n: source=docs/guide/writing.md source-sha256=6e800ed0e4ad -->
# 쓰기와 삭제

## 만들고 저장하기

```python
from asyncopation import aq, asave

book = await Book.aobjects.acreate(title="Dune", author=author)
book.title = "Dune Messiah"
await asave(book)  # book.save()
await asave(book, update_fields=["title"])
await Book.aobjects.abulk_create([Book(title="a", author=author), Book(title="b", author=author)])
await aq(author.books).acreate(title="c")  # author.books.create()처럼 author=author를 더한다

tag, created = await Tag.aobjects.aget_or_create(name="scifi")
book, created = await Book.aobjects.aupdate_or_create({"pages": 412}, title="Dune", author=author)
await Book.aobjects.filter(author=author).aupdate(price=F("price") * 2)  # 행의 수
await Book.aobjects.abulk_update(books, ["price"])
```

Django의 `save()`, `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()`, `update()`,
`bulk_update()`와 인자, 결과, SQL 문, 에러, `pre_save` / `post_save` 시그널이 같다([ADR-0014](../adr/0014-async-writes.md)). Django가 이미 `obj.asave()`를 정의하고 있어서 `asave`는
함수로 제공한다. Django의 `obj.asave()`는 스레드에서 Django 자체 연결로 저장한다([`AsyncModel`](#asyncmodel-django의-이름-그대로)이 이것을 바꾼다). Django의
`QuerySet.acreate()`, `aget_or_create()` 등도 그러므로 `aq(...)`나 `aobjects`를 쓰라.

> **주의.** `async_atomic` 안에서 `obj.asave()`, `obj.adelete()`, `objects.acreate()`, `book.tags.aadd()`는 `TransactionEscapeError`를 낸다.
> 트랜잭션 밖에서 쓰게 되기 때문이다([트랜잭션](transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다)).

## `AsyncModel`: Django의 이름 그대로

```python
from asyncopation import AsyncModel


class Book(AsyncModel, models.Model):  # AsyncModel을 앞에 둔다
    title = models.CharField(max_length=200)


await book.asave()
await book.arefresh_from_db(fields=["title"])
await book.adelete()
```

이 믹스인은 세 메서드를 Asyncopation의 것으로 바꾼다. 인자는 Django와 같고, Asyncopation의 연결을 쓰므로 직접 연 `async_atomic`
블록에 들어간다. 필드를 더하지 않아 마이그레이션이 필요 없다. 매니저는 그대로이므로 `aobjects`나 `aq()`를 쓴다
([ADR-0019](../adr/0019-async-model.md)).

- **`save()`, `delete()`, `refresh_from_db()`를 오버라이드한 모델**에는 같은 클래스나 그 하위 클래스에 `async def` 버전도 있어야 한다. 끝에서
  `super()`를 부른다. `asave(self)`를 부르면 자기 자신을 다시 호출하게 된다. 데코레이터는 필요 없다. 기반 클래스까지 포함해,
  오버라이드한 클래스마다 하나씩 필요하다. 빠진 것이 있거나 메서드를 막아 두었으면(`delete = None`) 메서드가 `NotImplementedError`를 내고, `manage.py check`가 그 모델을
  알려 준다(`asyncopation.W001`, `asyncopation.W002`).
- **고칠 수 없는 기반 클래스**가 `save()`만 오버라이드했다면, 그 일을 직접 만든 `asave()`에서 하고 `@async_override`를 붙인다.
  `delete()`와 `adelete()`도 마찬가지다.
- **`obj.asave()`를 부르는 다른 코드**도 연결이 바뀐다. Django의 `transaction.atomic()` 안에서, 따라서 `TestCase` 안에서 이렇게 쓴 것은
  그 트랜잭션에 들어가지 않는다([테스트](testing-KO.md)).
- **새 모델의 마이그레이션**에는 `asyncopation.AsyncModel`이 기반 클래스로 적힌다. 패키지를 제거할 때 고쳐야 한다.

```python
class Article(AsyncModel, models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await super().asave(*args, **kwargs)
```

## 인스턴스를 다시 읽기

```python
from asyncopation import arefresh_from_db

await arefresh_from_db(book)  # book.refresh_from_db()
await arefresh_from_db(book, fields=["price"])
await arefresh_from_db(book, from_queryset=Book.objects.select_for_update())  # async_atomic 안에서
```

Django와 같이 지연되지 않은 필드를 모두 다시 읽고 캐시된 관계를 버린다. `refresh_from_db()`나 `arefresh_from_db()`를 오버라이드한
모델은 거부된다. 모델 자신의 메서드를 부른다.

## `save()`를 오버라이드한 모델

`save()`를 오버라이드한 모델은 `NotImplementedError`로 거부된다. 그 메서드는 동기 코드이고, 건너뛰면
그 메서드가 하는 일이 사라지기 때문이다. 모델에 async 짝을 만들어 두면 `asave(obj)`, `acreate()`, `aget_or_create()`,
`aupdate_or_create()`가 그것을 호출한다.

```python
from asyncopation import asave_base, async_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @async_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # super().asave()는 스레드에서 저장한다
```

`manage.py check`가 `aobjects`나 `AsyncModel`이 있으면서 아직 짝이 없는 모델을 알려 준다(`asyncopation.W001`). 데코레이터가 없는 `asave()`는 거부된다. 상속받은 `asave()`를 정의한 클래스보다 아래에서 `save()`를 다시
정의한 모델도 거부된다. `AbstractBaseUser.save()`는 그대로 지원한다. 내부 단계(`save_base()`,
`_do_update()`, base manager의 `_update()` 등)를 오버라이드한 클래스도 거부된다. `delete()`도 방식이 같다.
`adelete_base(self)`를 부르는 `async def adelete()`에 데코레이터를 붙이면 `adelete(obj)`가 그것을 호출한다. 두 base 함수는
`super()`에 해당한다. 뒤쪽 클래스에도 데코레이터를 붙인 메서드가 있으면 그것을 호출한다. Django와
마찬가지로 `aupdate()`, `abulk_create()`, `abulk_update()`는 `save()`를 호출하지 않고 시그널도 보내지
않는다.

## 메서드를 오버라이드한 QuerySet과 매니저 클래스

같은 데코레이터로 QuerySet이나 매니저가 직접 정의한 `create()`, `bulk_create()`, `update()`, `bulk_update()`, `get_or_create()`,
`update_or_create()`와 QuerySet의 `delete()`에도 async 버전을 표시한다([ADR-0023](../adr/0023-declared-async-overrides.md)).

```python
from asyncopation import aq, async_override


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        return self.update(deleted_at=now())

    @async_override
    async def adelete(self):
        return await aq(self).aupdate(deleted_at=now())
```

`aq(qs).adelete()`가 이것을 호출한다. 그 메서드를 안에서 실행하는 쓰기도 마찬가지다. generic relation의 `aclear()`, `create()`를 부르는 `aget_or_create()`,
외래 키를 바꾸며 `update()`를 부르는 삭제가 그렇다. Django에서처럼 cascade는 닿는 QuerySet의 `delete()`를 호출하지 않는다.

- **`aq(self)`**는 `self`, **`aq_base(self)`**는 `super()`에 해당한다. 동기 메서드가 `super().create(...)`를 부르는 자리에서 `await aq_base(self).acreate(...)`를 부른다. 그 호출이 적힌
  클래스의 뒤에서 async 버전이 있는 다음 클래스의 것을 실행하고, 남은 버전이 없으면 Django 본래의 동작을 실행한다. 그 사이에 async 버전이 없는 동기 오버라이드가 있으면 건너뛰지 않고 `NotImplementedError`로 거부한다. `adelete()` 안에서 `aq(self).adelete()`를 부르면 자기 자신을 끝없이 호출하고, `super().adelete()`는 결국 Django의 것을 스레드에서 실행한다.
- 매니저에서 `aq_base(self)`는 `super().create()`처럼 그다음에 매니저의 QuerySet 클래스로 이어진다.
- 메서드 이름이 무엇이든 마찬가지다. 클래스 밖에서는 어느 클래스 뒤로 갈지 적는다. `await aq_base(qs, behind=SoftDeleteQuerySet).adelete()`는 `super(SoftDeleteQuerySet, qs).delete()`처럼 행을 실제로 삭제한다.
  적지 않으면 버전을 건너뛰게 되므로 `NotImplementedError`가 난다. 메서드를 가리는 데코레이터(`functools.wraps`가 없는 것, `functools.partialmethod`) 아래의 메서드에서도 마찬가지다. `asave_base()`와 `adelete_base()`도 `behind=`를 받는다.
- 직접 만든 버전을 건너뛰는 것은 그 쓰기뿐이다. `aq_base(self).filter(...)`는 다시 보통의 `aq()`다.
- 버전이 없는 오버라이드는 아무것도 쓰기 전에 `NotImplementedError`로 거부된다. 오버라이드한 클래스보다 위의 기반 클래스에만 버전이 있어도 그렇다.
- `count()`와 `acount()` 같은 [읽기 메서드](reading-KO.md#count나-get을-오버라이드한-queryset-클래스)에도 모두 똑같이 적용된다.

## 관계에 넣고 빼기

related manager를 `aq()`로 감싸면 Django의 `add()`, `remove()`, `clear()`, `set()`를 async로 쓸 수 있다
([ADR-0021](../adr/0021-related-manager-writes.md)).

```python
tags = aq(book.tags)
await tags.aadd(tag, 7)  # 객체나 기본 키
await tags.aremove(tag)
await tags.aset(Tag.objects.filter(name__startswith="sf"))  # QuerySet은 비동기로 읽는다
await tags.aclear()
await tags.acreate(name="classic")  # 태그를 만들고 관계에 넣는다

# through_defaults: through 모델의 나머지 필드
await aq(person.clubs).aadd(club, through_defaults={"role": "member"})
await aq(author.books).aadd(book)  # 역방향 외래 키: UPDATE 하나. bulk=False면 책을 하나씩 저장한다
```

Django와 같은 SQL 문을 같은 트랜잭션에서 실행하고, `m2m_changed`를 보내며, `async_atomic` 안에서도 동작한다. 알아둘 점은 다음과 같다.

- 역방향 외래 키의 `aremove()`와 `aclear()`는 Django에서처럼 키가 nullable일 때만 있다(아니면 `AttributeError`). generic relation에서는
  객체를 삭제한다.
- **`m2m_changed` 리시버는 항상 트랜잭션 안에서 실행된다.** 직접 트랜잭션을 열지 않았어도 그렇다. Django ORM으로 쓰는 동기 리시버는
  `TransactionEscapeError`를, 쿼리하는 `async def` 리시버는 `ConcurrentQueryError`를 내고 쓰기는 롤백된다.
- **다대다 매니저를 거친 `acreate()`, `aget_or_create()`, `aupdate_or_create()`는** Django에서처럼 **트랜잭션이 두 개다.** 객체를 먼저 만들고 관계를 추가한다. 그 사이에 취소되면
  관계가 없는 객체가 남는다. 이것이 중요하면 호출을 `async_atomic`으로 감싸라.
- `through_defaults`에 넣은 callable은 이벤트 루프에서 실행되므로 쿼리하면 안 된다.
- 다음은 [async 버전](#메서드를-오버라이드한-queryset과-매니저-클래스)이 없으면 `NotImplementedError`로 거부한다. 기본 매니저가 `bulk_create()`나 `delete()`를 오버라이드한 `through` 모델, 매니저가 `update()`나
  `delete()`를 오버라이드한 관련 모델, `asave()`나 `adelete()`가 거부하는 모델에 쓰는 `bulk=False`.
- 넘긴 객체의 키가 지연된 필드면 쿼리 하나로 모아 로드한다. 쓰기 라우터는 호출마다 한 번만 묻는다.
- `bulk=False`일 때 저장·삭제 리시버는 `aremove()`나 `aclear()`가 읽은 객체의 관계를 지연 로드할 수 없다. `afetch()`를 써라.

## 쓰기에서 알아 둘 것

- **시그널.** 직접 연 `async_atomic` 블록 안에서는 어떤 `post_save` 리시버도 그 블록의 트랜잭션을 쓸 수
  없다. "새 사용자의 프로필 만들기" 같은 흔한 리시버가 거기서는 동작하지 않는다. 동기 리시버는 스레드에서
  Django 자체 연결로 실행된다. 쓰면 `TransactionEscapeError`가 나고, 읽어도 아직 커밋되지 않은 행은 보이지
  않는다. `aget_or_create()`와 `aupdate_or_create()`는 스스로 그런 블록을 연다. `async def` 리시버는 별도 태스크에서 실행되므로 쿼리하면 `ConcurrentQueryError`가 난다. 이런
  작업은 `await asave(...)` 다음에 하거나, 모델의 `asave()`에서 `asave_base()` 다음에 하라. 블록
  밖에서는 Asyncopation을 쓰는 `async def` 리시버로 작성하라.
- **`Field.pre_save()`와 `get_db_prep_save()`는** SQL 문을 만드는 동안 **이벤트 루프에서 실행된다**.
  거기서 쓰는 중인 데이터베이스에 쿼리, 트랜잭션, `on_commit()`을 쓰면 `CompileOnlyConnectionError`가 난다. `FileField`에 새로
  올린 파일은 `pre_save()`가 스토리지에 쓰므로 루프를 막는다. 먼저 스레드에서 파일을 저장하라
  (`await asyncio.to_thread(obj.file.save, name, content, save=False)`).
- **비밀번호 검증기**는 행을 저장한 뒤 이벤트 루프에서 새 비밀번호를 전달받는다(`password_changed()`).
  거기서 데이터베이스에 쿼리하면 예외가 난다.
- 저장이 읽는 **지연된 필드**는 Django가 로드하는 시점에 필드마다 쿼리 하나로 로드한다.
- **취소.** 행 하나를 저장하다 취소되면, 인스턴스는 저장되지 않은 것처럼 보여도 서버가 커밋했을 수 있다.
  이것이 중요하면 `async_atomic`을 쓰라. 다중 테이블 저장은 롤백된다.
- **`aget_or_create()`는** Django에서처럼 조회 조건에 **유니크 제약이 있을 때만 동시 생성에 안전하다.**
  늦은 태스크의 `IntegrityError` 다음에 한 번 더 읽는다. 연결을 `REPEATABLE READ` 이상으로
  설정했고(Django의 기본값은 `READ COMMITTED`) 직접 연 `async_atomic` 블록 안이라면, 그 읽기가 다른
  태스크의 행을 보지 못할 수 있고 그때는 `IntegrityError`가 그대로 난다.
- **`aupdate_or_create()`는** 찾은 행을 자기 트랜잭션이 끝날 때까지, `async_atomic` 블록 안이라면 그 블록이
  끝날 때까지 잠근다.
- 이 메서드들이 돌려준 객체는 `aq()`로 로드한 객체처럼 지연 접근 시 예외를 낸다.

## 삭제하기

```python
from asyncopation import adelete, aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()  # qs.delete()
await Book.aobjects.filter(pages__lt=10).adelete()
await adelete(book)  # book.delete()
await adelete(restaurant, keep_parents=True)  # 부모 모델 Place의 행은 남긴다
```

둘 다 Django처럼 `(total, {"app.Model": count, ...})`를 돌려주고, 닿는 모델의 `on_delete` 규칙을 모두 따르며, `pre_delete` /
`post_delete`를 보내고 pk를 초기화한다([ADR-0013](../adr/0013-async-collector-and-adelete.md)). Django 자체의
`QuerySet.adelete()`와 `Model.adelete()`는 여전히 스레드에서 실행된다.

Django 매니저처럼 `Book.aobjects`나 `aq(Book.objects)` 자체에는 `adelete()`가 없다. 먼저 필터링하거나 `.all()`을 호출한다.

**삭제는 트랜잭션 하나다.** 먼저 관련 행을 수집하고(읽기만 한다), 그다음 `async_atomic(savepoint=False)`에서 행을 지운다. 이
블록은 직접 연 블록에 합류한다.

- 삭제를 거부하는 것(`ProtectedError`, `RestrictedError`, 지원하지 않는 것)은 아무것도 쓰기 전에 난다. 그것을 잡으면 직접 연
  블록은 계속 쓸 수 있다.
- 삭제 자체가 실패했는데(데이터베이스 오류, 리시버의 예외) 직접 연 블록 안에서 잡으면, 블록이 끝날 때
  `TransactionManagementError`가 난다([트랜잭션](transactions-KO.md#오류와-취소)).

### 삭제의 시그널 리시버

- **동기 리시버**는 Django 자체 연결로 스레드에서 실행되며 삭제의 트랜잭션 밖에 있다. 거기서 쓰면 `TransactionEscapeError`가
  나고 삭제는 실패해 롤백된다. 따로 쓰는 것이 의도라면 리시버 안이나 `adelete()` 바깥에서
  [허용한다](transactions-KO.md#일부러-블록을-벗어나기). 그러면 쓴 것은 함께 롤백되지 않고, 삭제가 쥔 행 락을 기다릴 수
  있다(`lock_timeout`이나 `innodb_lock_wait_timeout`을 설정한다). Django의 `transaction.on_commit`은 거기서 즉시 실행된다.
- **`async def` 리시버**는 Asyncopation으로 삭제 중인 데이터베이스를 조회하거나 `on_commit`을 호출할 수 없다
  (`ConcurrentQueryError`). 다른 데이터베이스는 쓸 수 있지만, 한 시그널의 리시버는 모두 컨텍스트를 공유하므로 거기서
  `async_atomic` 블록은 한 번에 하나만 가질 수 있다([자세히](transactions-KO.md#컨텍스트를-공유하는-코루틴)).
- 리시버가 받는 인스턴스는 지연 관계 접근 시 예외를 낸다. `afetch()`를 쓴다. `adelete(obj)`에 넘긴 인스턴스는 자기 fetch
  mode를 유지한다.

### 삭제에서 실행되는 직접 만든 코드

**`on_delete=SET(함수)`**, `SET_DEFAULT` 필드의 기본값 함수, 직접 만든 `on_delete` 핸들러는 이벤트 루프에서 호출된다. 쿼리하지 않는 것은 그대로 동작한다.
쿼리하는 것은 async 버전이 필요하고, 함수 옆에 선언한다.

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

모델과 마이그레이션은 바뀌지 않고, Django 자체의 `delete()`는 계속 동기 함수를 쓴다. 선언이 없으면 쿼리가 `SynchronousOnlyOperation`을 내며, 함수 이름을 적은
설명이 붙는다. 이때 아무것도 삭제되지 않는다.

핸들러는 Django와 같은 인자를 받고, 그 async 버전도 같다.

```python
def protect_published(collector, field, sub_objs, using):
    handler = models.PROTECT if any(post.published for post in sub_objs) else models.CASCADE
    handler(collector, field, sub_objs, using)
```

- `sub_objs`는 이미 로드되어 있다. 핸들러 안에서 Django의 핸들러를 부를 수 있다.
- `collector`는 기록만 한다. `collect()`, `add_field_update()`, `add_restricted_objects()`, `add_dependency()`는 핸들러가 끝난 뒤에 처리된다. 그래서 그 결과로 나는
  `ProtectedError`를 핸들러에서 잡을 수 없고, 이 중 하나를 부른 뒤에는 `collector.data`를 읽을 수 없다. Django collector의 나머지는 모두 `NotImplementedError`를 낸다.
- async 버전이 쓴 것(대체 사용자)은 Django에서처럼 뒤이어 삭제가 실패해도 남는다. 둘 다 되돌리려면 삭제를 `async_atomic`으로 감싼다.
- 동기 함수의 쿼리를 `except Exception`으로 감싸지 않는다. 선언이 빠진 것이 가려진다.

### 거부하는 것

아무것도 쓰기 전에 `NotImplementedError`를 낸다.

- **`delete()`를 오버라이드한 모델이나 QuerySet 클래스**(소프트 삭제)에 [async 버전](#메서드를-오버라이드한-queryset과-매니저-클래스)이 없는 것. 오버라이드를 건너뛰면 행이 정말로
  지워지기 때문이다
- 삭제가 외래 키를 바꿔야 하는데 base manager의 QuerySet이 `update()`를 오버라이드했고 async 버전이 없는 관련 모델
- `_raw_delete()`를 오버라이드한 QuerySet 클래스. 행을 로드하지 않고 지우게 되는 관련 모델의 것도 해당한다
- 그 자체가 `async def`인 `SET()` 함수, 기본값, 핸들러. Django는 그것을 await하지 않는다. `@async_version_of`를 쓴다
- 자체 `bulk_related_objects()`를 가진 서드파티 generic relation

### Django와 다른 점

- 삭제되는 QuerySet의 `prefetch_related()`, `.defer()`, `.only()`는 무시한다. Django는 prefetch 쿼리를 실행한 뒤 버린다.
- 다중 테이블 자식의 로드되지 않은 부모는 삭제하는 데이터베이스에서 배치로 읽는다. Django는 read 라우터가 고른 데이터베이스에서
  하나씩 읽는다.
- Django의 `FETCH_RAISE` 모드인 인스턴스도 삭제할 수 있다. 그 `obj.delete()`는 `FieldFetchBlocked`를 낼 수 있다.
- 인스턴스를 만드는 동안 필드를 읽는 관련 모델(`post_init` 리시버, `__init__`이나 `from_db` 오버라이드)은 통째로 로드한다.
  `ProtectedError`와 `RestrictedError`의 객체도 그렇다. 그래서 그 객체를 읽어도 쿼리하지 않는다.
- `ContentType` 행이 없으면 아무것도 지우기 전에 `ContentType.DoesNotExist`를 낸다. Django는 그 행을 만든다.
