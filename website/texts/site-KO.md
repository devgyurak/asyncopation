<!-- i18n: source=website/texts/site.md source-sha256=4951ea3b29b8 -->
# 웹사이트 문구

저장소 문서에 없는 웹사이트 문구. `scripts/content.mjs`가 읽는다. 한 줄에 문구 하나이고, 이름은 모든 언어에서 같다.

## 첫 화면

- `landing.lead`: SQL은 여전히 Django가 만든다. Asyncopation은 비동기로 실행만 한다.
- `landing.leadEnd`: 스레드 없이, 이벤트 루프만으로.
- `landing.start`: 시작하기
- `landing.alpha`: 알파
- `landing.database`: 데이터베이스
- `landing.copy`: 복사
- `landing.copied`: 복사됨
- `landing.django`: Django의 async ORM
- `landing.djangoHow`: 스레드 하나에서 차례로
- `landing.oursHow`: 이벤트 루프, 쿼리마다 연결 하나
- `landing.done`: 완료
- `landing.time`: 시간
- `landing.sketch`: <code>asyncio.gather()</code> 하나에 담긴 쿼리 세 개. 측정값이 아니라 도식이다.
- `landing.replay`: 다시 재생
- `landing.times`: “{config}” 대비 초당 요청 수
- `landing.rate`: 초당 요청 수
- `landing.latency`: p95 지연 시간
- `landing.config`: 구성
- `landing.noPool`: Django에는 MySQL용 커넥션 풀이 없어서, Django의 async ORM은 요청마다 커넥션을 새로 연다.
- `landing.fair`: Asyncopation에 가장 유리한 조건에서 쟀다. 사이트에 동기 미들웨어가 없고, 데이터베이스는 같은 머신의 메모리에서 돈다. Asyncopation은 ASGI가 필요한 애플리케이션을 위한 것이다.
- `landing.notes`: 이 숫자를 읽는 법
- `landing.method`: 측정 방법, 범위, MariaDB와 Oracle(영어)
- `landing.compare`: 같은 뷰를, 스레드 없이
- `landing.compareText`: QuerySet은 그대로 두고, 실행하는 호출만 바꾼다.
- `landing.compareLink`: 바꿀 호출 전체 보기
- `landing.highlights`: 주요 특징
- `landing.guide`: 가이드
- `landing.releases`: 릴리스 노트
- `landing.latest`: 최신 버전
- `landing.decisions`: 설계 결정(영어)
- `landing.license`: BSD-3-Clause 라이선스

## 메뉴

- `menu.start`: 시작하기
- `menu.orm`: ORM
- `menu.apis`: Django와 API
- `menu.databases`: 데이터베이스
- `menu.operations`: 테스트와 운영
- `menu.reference`: 참조

## 검색 엔진

- `search.name`: Django용 Asyncopation
- `search.home.title`: Asyncopation: Django ORM을 위한 진짜 비동기 실행 계층
- `search.home`: SQL은 여전히 Django가 만든다. Asyncopation은 PostgreSQL, MySQL, MariaDB, Oracle에서 비동기로 실행만 한다. 스레드 없이, 이벤트 루프만으로.
- `search.share`: Asyncopation: Django ORM을 위한 진짜 비동기 실행 계층
- `search.releases`: Django ORM의 비동기 실행 계층 Asyncopation의 전체 릴리스: 새 기능, 수정, 보안 안내, 호환되지 않는 변경. 영어로만 제공한다.
- `search.setup`: PostgreSQL, MySQL, MariaDB, Oracle용 Asyncopation을 설치하고, Django 프로젝트의 ASGI 애플리케이션을 감싸고, 커넥션 풀 크기를 정하는 방법.
- `search.migration`: aget(), asave(), sync_to_async를 쓰는 Django 프로젝트를 뷰 하나씩 Asyncopation으로 옮기는 방법. 바꿀 호출, 다르게 동작하는 것, 알려진 제한.
- `search.reading`: 모든 Django QuerySet을 스레드 없이 실행한다. await aq(queryset).alist()로 읽고, aiterator()로 많은 행을 스트리밍하고, prefetch와 raw SQL을 쓰는 방법.
- `search.relations`: async Django 코드에서 afetch()로 관계와 지연된 필드를 로드한다. 여러 객체를 쿼리 한 번으로 로드하고, 숨은 쿼리 대신 예외가 난다.
- `search.writing`: async 뷰에서 Django 모델을 만들고, 저장하고, 수정하고, 삭제한다. acreate(), asave(), 여러 행 쓰기, adelete(), 다대다 관계를 다룬다.
- `search.transactions`: async_atomic은 async Django를 위한 transaction.atomic이다. 세이브포인트, on_commit, 오류와 취소를 다룬다. 블록 밖에서는 asyncio.gather로 쿼리를 병렬로 실행한다.
- `search.sessions`: async 뷰에서 Django 데이터베이스 세션을 스레드 없이 읽고 쓴다. 설정 하나로 세션이 Asyncopation의 비동기 연결을 쓴다.
- `search.authentication`: async Django 뷰에서 사용자를 읽고, 권한을 확인하고, 로그인하는 쿼리를 비동기 연결로 실행한다. Django의 ModelBackend를 대신하는 백엔드.
- `search.api-frameworks`: django-ninja, adrf(Django REST framework), django-modern-rest, django-bolt에서 Asyncopation을 쓰는 방법. 테스트한 예제와 페이지네이션 어댑터.
- `search.mysql`: MySQL과 MariaDB에서 asyncmy로 Django ORM을 비동기로 쓴다. 드라이버 옵션, 취소된 문장과 kill_on_cancel, 스트리밍, 세션 상태.
- `search.oracle`: Oracle에서 python-oracledb Thin 모드로 Django ORM을 비동기로 쓴다. 설치, 옵션, 취소된 문장, Oracle에서 다른 점.
- `search.proxies`: PgBouncer나 ProxySQL 뒤에서 Asyncopation으로 async Django를 실행한다. 동작하는 풀링 모드, 테스트한 버전, 각각 필요한 설정.
- `search.observing`: async Django 코드의 모든 쿼리를 관찰한다. 느린 쿼리 로그와 메트릭을 위한 옵서버, 쿼리마다 앞뒤로 실행되는 인터셉터.
- `search.testing`: Asyncopation을 쓰는 async Django 코드를 테스트한다. 테스트마다 롤백하는 RollbackTestCase, 쿼리 수 세기, 데이터베이스 없는 상위 계층 테스트.
- `search.reference`: Asyncopation의 공개 이름과 설정 전부. aq, AsyncObjects, afetch, async_atomic, observe, 테스트 도구, DATABASES의 옵션.

## 알림 상자

- `box.important`: 중요
- `box.warning`: 경고
- `box.caution`: 주의

## Starlight

- `starlight.i18n.untranslatedContent`: 릴리스 노트는 영어로만 제공합니다.
- `starlight.pagefind.clear_search`: 지우기
- `starlight.pagefind.load_more`: 결과 더 보기
- `starlight.pagefind.search_label`: 이 사이트 검색
- `starlight.pagefind.filters_label`: 필터
- `starlight.pagefind.zero_results`: [SEARCH_TERM]에 대한 결과가 없습니다
- `starlight.pagefind.many_results`: [SEARCH_TERM] 검색 결과 [COUNT]개
- `starlight.pagefind.one_result`: [SEARCH_TERM] 검색 결과 [COUNT]개
- `starlight.pagefind.alt_search`: [SEARCH_TERM]에 대한 결과가 없어 [DIFFERENT_TERM]의 결과를 보여 줍니다
- `starlight.pagefind.search_suggestion`: [SEARCH_TERM]에 대한 결과가 없습니다. 다음 검색어를 써 보세요.
- `starlight.pagefind.searching`: [SEARCH_TERM] 검색 중...
