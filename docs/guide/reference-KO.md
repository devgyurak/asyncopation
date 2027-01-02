<!-- i18n: source=docs/guide/reference.md source-sha256=0a216283f1e1 -->
# API 참조

공개 이름 전부와 그것을 설명하는 쪽이다. 그 밖의 것과 밑줄로 시작하는 모듈, 속성은 내부용이며 예고 없이 바뀔 수 있다.

## `asyncopation`

| 이름 | 하는 일 |
|---|---|
| `aq(queryset_or_manager)` | QuerySet, 매니저, related manager를 감싼 [`AsyncQuerySet`](reading-KO.md) |
| `AsyncObjects()` | 모델의 [`aobjects = AsyncObjects()`](reading-KO.md#aobjects-매니저-수준). 고칠 수 없는 모델은 `AsyncObjects.attach(Model)`. 직접 만드는 async 매니저 메서드는 서브클래스에 둔다. `manage.py check`가 [읽는 동안 행을 바꾸는 클래스](reading-KO.md#읽는-동안-행을-바꾸는-클래스)를 경고한다(`asyncopation.W004`) |
| `AsyncQuerySet` | `aq()`가 돌려주는 타입. 직접 만들지 않는다 |
| `declare(queryset)` | [한 번 컴파일해](reading-KO.md#자주-실행하는-쿼리-declare) 다른 값으로 평가하는 쿼리 |
| `Param(name)` | 그 안에서 값이 들어갈 자리 |
| `DeclaredQuery` | `declare()`가 돌려주는 것. `await q.alist(**values)`, `q.aget(**values)`, `q.afirst(**values)` |
| `AsyncRawQuerySet` | [`raw()`](reading-KO.md#직접-쓴-sql-raw)가 돌려주는 타입. `RawQuerySet`을 받은 `aq()`도 이것을 돌려준다 |
| `await afetch(instance, name, *, mode=AFETCH_PEERS)` | [관계나 지연 필드](relations-KO.md)를 로드해 돌려준다 |
| `await aprefetch_related_objects(instances, *lookups)` | 이미 로드된 객체에 쓰는 [`prefetch_related()`](reading-KO.md#prefetch_related) |
| `AFETCH_PEERS`, `AFETCH_ONE` | 같은 쿼리가 로드한 모든 객체에 대해 로드하거나, 이 객체만 로드한다 |
| `AsyncFetch()` | 모델에 `afetch = AsyncFetch()`를 두면 `await obj.afetch(name)`을 쓸 수 있다. `AsyncFetch.attach(Model)` |
| `await asave(obj, *, force_insert, force_update, using, update_fields)` | [`obj.save()`](writing-KO.md) |
| `await asave_base(obj, ..., behind=None)` | 모델 자신의 `asave()`가 `super().save()` 대신 부르는 것 |
| `await adelete_base(obj, ..., behind=None)` | 모델 자신의 `adelete()`가 `super().delete()` 대신 부르는 것 |
| `aq_base(queryset_or_manager, *, behind=None)` | [QuerySet이나 매니저 메서드](writing-KO.md#메서드를-오버라이드한-queryset과-매니저-클래스)의 async 버전이 `super()` 대신 쓰는 것 |
| `@async_version_of(function)` | [`SET()` 함수, 기본값, `on_delete` 핸들러](writing-KO.md#삭제에서-실행되는-직접-만든-코드)의 async 버전을 선언한다 |
| `@async_override` | 모델, QuerySet, 매니저 클래스의 `async def a<이름>()`을 그 `<이름>()`의 async 버전으로 표시한다. `save()`에 짝이 없는 모델은 [`manage.py check`](writing-KO.md#save를-오버라이드한-모델)가 `asyncopation.W001`로 알려 준다 |
| `await arefresh_from_db(obj, *, using=None, fields=None, from_queryset=None)` | [`obj.refresh_from_db()`](writing-KO.md#인스턴스를-다시-읽기) |
| `AsyncModel` | 믹스인. `class Book(AsyncModel, models.Model)`이면 [`obj.asave()`, `obj.adelete()`, `obj.arefresh_from_db()`](writing-KO.md#asyncmodel-django의-이름-그대로)가 Asyncopation의 연결을 쓴다. `async def` 버전이 없는 오버라이드는 `manage.py check`가 `asyncopation.W001`, `asyncopation.W002`로 알려 준다 |
| `await adelete(obj, *, using=None, keep_parents=False)` | [`obj.delete()`](writing-KO.md#삭제하기) |
| `async_atomic(using=None, savepoint=True, durable=False)` | [`transaction.atomic`](transactions-KO.md). `async with`로 쓰거나 코루틴 함수의 데코레이터로 쓴다 |
| `await on_commit(func, using=None, robust=False)` | 가장 바깥 블록이 커밋한 뒤 `func`를 실행한다 |
| `await aprime_content_types(*models, using=None, for_concrete_models=True)` | [generic relation](reading-KO.md#related-manager와-generic-relation)을 위해 Django의 ContentType 캐시를 채운다 |
| `await setup(aliases=None)` | 실행 중인 이벤트 루프의 풀을 연다([설정](setup-KO.md)) |
| `await close(timeout=None)` | 풀을 닫는다. 기본 10초 |
| `configure()` | `DATABASES`를 다시 읽는다. 시작할 때는 `AppConfig.ready()`가 한다 |
| `observe(fn, *, params=False)` | `with observe(fn):`이 [모든 쿼리](observing-KO.md)를 함수에 알린다 |
| `intercept(fn)` | `with intercept(fn):`이 모든 문장을 async 함수로 감싼다 |
| `allow_django_connection()` | `with allow_django_connection():` 안에서는 열린 블록에서도 [Django 자체 연결](transactions-KO.md#일부러-블록을-벗어나기)로 쓸 수 있다 |
| `ConcurrentQueryError` | 한 태스크에 속한 연결을 다른 태스크가 쓰거나, 사용 중에 다시 썼다 |
| `SyncEvaluationError` | `aq()` QuerySet을 동기로 평가했거나(`list()`, `len()`, `get()`), `aprefetch_related_objects()`에 QuerySet을 넘겼다 |
| `TransactionEscapeError` | Django 자체 연결이 [열린 블록 안에서 쓰려고](transactions-KO.md#django-자체-메서드는-블록에-들어가지-않는다) 했거나, 롤백하는 테스트에서 [저장된 세션을 로드하거나 삭제하려고](sessions-KO.md#테스트에서) 했다 |
| `TransactionEscapeWarning` | 거기서 읽었다. `RuntimeWarning`이다 |

## `AsyncQuerySet`과 `AsyncObjects`

| | 메서드 |
|---|---|
| 읽기 | `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` |
| 직접 쓴 SQL | [`raw()`](reading-KO.md#직접-쓴-sql-raw). `alist()`, `async for`, `prefetch_related()`, `using()`을 가진 `AsyncRawQuerySet` |
| 쓰기 | `acreate()`, `abulk_create()`, `aget_or_create()`, `aupdate_or_create()`, `aupdate()`, `abulk_update()` |
| related manager만 | `aq(book.tags)`의 [`aadd()`, `aremove()`, `aclear()`, `aset()`](writing-KO.md#관계에-넣고-빼기) |
| `AsyncQuerySet`만 | `adelete()`, `async for`, 슬라이싱, `\|`, `&`, `^`, `.queryset`(안에 든 Django QuerySet) |

행을 리스트로 돌려주는 `alist()`를 빼면 인자와 결과는 같은 이름의 Django 메서드와 같다. 나머지(`filter()`, `order_by()`,
직접 만든 QuerySet과 매니저 메서드)는 Django의 것이고, 돌려받은 QuerySet은 다시 감싼다.

## `asyncopation.connection`

| 이름 | 하는 일 |
|---|---|
| `asyncopation.asgi.get_asgi_application()` | Django의 것과 같되, 필요한 요청에서만 스레드를 시작하는 핸들러를 쓴다([설정](setup-KO.md)) |
| `asyncopation.connection.asgi.LifespanApp(app)` | 서버가 시작할 때 풀을 열고 종료할 때 닫는다 |
| `add_observer(fn, *, params=False)`, `remove_observer(fn)` | 프로세스 전체의 옵저버 |
| `add_interceptor(fn)`, `remove_interceptor(fn)` | 프로세스 전체의 인터셉터 |
| `QueueObserver(maxsize=1000)` | 이벤트를 async 소비자에게 넘긴다 |
| `QueryEvent` | 옵저버가 받는 것 |
| `pool_stats(alias="default")` | 이 이벤트 루프의 풀에서 사용 중인 연결, 쉬는 연결, 기다리는 태스크의 수를 `PoolStats`로 돌려준다([관찰](observing-KO.md#풀의-숫자)) |

`setup`, `close`, `configure`, `observe`, `intercept`도 여기에 있다.

## `asyncopation.testing`

| 이름 | 하는 일 |
|---|---|
| `capture_queries(using="default", *, params=False)` | 블록이 실행한 쿼리([테스트](testing-KO.md)). `CapturedQuery`를 담은 `QueryCapture`를 돌려준다 |
| `assert_num_queries(n, *, using="default")` | 블록이 실행한 쿼리 수가 다르면 실패한다 |
| `rolled_back(*aliases, timeout=5.0)` | async 컨텍스트 매니저. 테스트가 쓴 것을 롤백한다([테스트](testing-KO.md#롤백하는-테스트)) |
| `AsyncClient()` | 롤백하는 테스트를 위한 Django의 `AsyncClient`. 요청의 [세션](sessions-KO.md#테스트에서)과 [로그인](authentication-KO.md#테스트에서)을 테스트의 트랜잭션에서 저장한다. `RollbackTestCase.async_client`가 이것이다 |
| `RollbackTestCase` | async 테스트를 롤백하는 Django `TestCase`. `asyncSetUp()`, `asyncTearDown()`과 속성 `rollback_timeout`(5.0)이 있다 |
| `RecordingDriver(capabilities=None)` | 데이터베이스 없는 드라이버. 결과를 큐에 넣고, 실행된 `Statement`의 기록을 본다. 연결은 `RecordingConnection`이다 |
| `ExecResult`, `Capabilities` | 문장의 결과와, 드라이버가 할 수 있는 것 |
| `NoQueuedResult` | 큐에 결과가 없는데 문장이 실행됐다 |

## `asyncopation.auth`

| 이름 | 하는 일 |
|---|---|
| `await alogin(request, user, backend=None)` | `last_login`을 Asyncopation의 연결로 쓰는 [`django.contrib.auth.alogin()`](authentication-KO.md) |
| `backends.ModelBackend` | Asyncopation의 연결을 쓰는 async 메서드를 가진 Django의 `ModelBackend`. `AUTHENTICATION_BACKENDS`에 적는다. 로그인할 수 있는 사용자를 바꾸려면 [상속한다](authentication-KO.md#직접-만든-사용자-모델이나-백엔드) |

## 설정

| 설정 | 데이터베이스 | |
|---|---|---|
| `DATABASES[alias]["OPTIONS"]["pool"]` | PostgreSQL | `psycopg_pool.AsyncConnectionPool`의 옵션([설정](setup-KO.md)) |
| `DATABASES[alias]["OPTIONS"]["connect_timeout"]` | MySQL, MariaDB | `setup()`과 지연 열기의 로그인마다 초, 기본 10. `init_command`와 프로브 쿼리까지 덮는다([MySQL](mysql-KO.md#드라이버와-옵션)) |
| `DATABASES[alias]["ASYNCOPATION"]["pool"]` | MySQL, MariaDB, Oracle | `min_size`, `max_size`, `timeout`, `max_waiting`, `max_idle`([MySQL](mysql-KO.md), [Oracle](oracle-KO.md)) |
| `DATABASES[alias]["ASYNCOPATION"]["kill_on_cancel"]` | MySQL, MariaDB | 취소된 태스크의 문장을 서버에서 멈춘다 |
| `DATABASES[alias]["ASYNCOPATION"]["password"]` | 전부 | 연결마다 부르는 async 함수. `str`을 돌려준다([설정](setup-KO.md#함수에서-비밀번호를-받기)) |
| `DATABASES[alias]["ASYNCOPATION"]["engine"]` | 전부 | `ENGINE`의 프로젝트 백엔드 옆에 쓰는 표준 엔진([설정](setup-KO.md#프로젝트의-백엔드)) |
| `DATABASES[alias]["CONN_HEALTH_CHECKS"]` | 전부 | 연결을 빌릴 때마다 확인한다. 왕복이 한 번 늘어난다([설정](setup-KO.md#커넥션-풀)) |
| `DATABASES[alias]["DISABLE_SERVER_SIDE_CURSORS"]` | 전부 | Django와 같다. [일부 풀러 뒤에서](proxies-KO.md) 필요하다 |
| `SESSION_ENGINE = "asyncopation.sessions.db"` | 전부 | Asyncopation의 연결을 쓰는 [데이터베이스 세션](sessions-KO.md) |
| `AUTHENTICATION_BACKENDS = ["asyncopation.auth.backends.ModelBackend", ...]` | 전부 | Asyncopation의 연결을 쓰는 [사용자와 권한](authentication-KO.md) |
