<!-- i18n: source=docs/workflow.md source-sha256=2c7f2867c664 -->
# 에이전트 개발 워크플로

원문(영어): [workflow.md](workflow.md)

이 저장소는 코딩 에이전트(Claude Code, Codex, Pi를 동등하게 1급 지원)가 개발하고, 사람 메인테이너가
결정을 승인하는 구조로 만들어져 있다. 이 문서는 각 구성 요소가 어떻게 맞물리는지 설명한다.

## 1. 하나의 원본, 세 개의 에이전트

```
.agents/                      도구 중립 원본 (여기를 수정한다)
├── rules/*.md                경로별 규칙
├── agents/*.md               서브 에이전트 정의
└── skills/*/SKILL.md         워크플로 (Agent Skills 표준)
        │
        │  make agents-sync  (tools/agentsync.py, 불일치하면 CI 실패)
        ▼
.claude/rules, .claude/agents, .claude/skills      Claude Code
.codex/agents/*.toml                               Codex   (skills는 .agents/skills에서 읽음)
.pi/agents/*.md                                    Pi      (skills는 .agents/skills에서 읽음)
AGENTS.md 인덱스 블록                               Codex, Pi (Claude는 CLAUDE.md 경유)
```

| 기능 | Claude Code | Codex | Pi |
|---|---|---|---|
| 프로젝트 지침 | `CLAUDE.md` -> `@AGENTS.md` | `AGENTS.md` | `AGENTS.md` |
| 규칙 | `.claude/rules/` (자동, 경로 기반) | `AGENTS.md`의 규칙 인덱스 | `AGENTS.md`의 규칙 인덱스 |
| 스킬 | `.claude/skills/` | `.agents/skills/` | `.agents/skills/` |
| 서브 에이전트 | `.claude/agents/` (Agent 도구) | `.codex/agents/*.toml` (agent role) | `.pi/extensions/subagent`를 통한 `.pi/agents/` (`agentScope: "project"`) |
| 편집 훅 | `.claude/settings.json` | `.codex/hooks.json` | `.pi/extensions/asyncopation-guard.ts` |

세 편집 훅은 모두 같은 스크립트 `tools/hooks/agent_hook.py`를 호출한다.
- **pre**: 생성 파일 편집을 막는다 (대신 `.agents/`를 수정).
- **post**: 편집한 파일에 `tools/guards`와 `ruff check`를 돌리고, 위반 사항을 즉시 에이전트에게
  돌려준다.

## 2. 기능 루프

모든 변경은 `feature-loop` 스킬을 따른다.

```
 frame ──► research ──► design check ──► red tests ──► implement ──► refactor
 (계획       (django-     (architect;      (test-writer)  (편집마다 훅
  항목)       researcher)  필요 시 ADR)                     피드백)
                                                                 │
   close ◄── perf (핫 패스) ◄── review-change ◄──────────────────┘
 (계획 체크,   (perf-analyst)   (arch-guardian + code-reviewer
  문서, ledger,                  + test-reviewer, 병렬)
  번역)
```

게이트: 가드 통과 -> 테스트가 올바른 이유로 실패(red) -> `make check` + `make test-int` 통과
-> 열린 BLOCKER/MAJOR 리뷰 지적 없음 -> 설명되지 않은 10% 초과 성능 저하 없음 -> `make check-all`.

문서는 코드와 함께 움직인다: `docs-sync` 규칙이 변경 종류마다 같은 변경에서 함께 고쳐야 할 문서를
정해 두고, 빠뜨리면 `arch-guardian`이 MAJOR로 보고한다.

작업은 GitHub에서 관리한다: Phase마다 마일스톤 하나, 로드맵 항목마다 이슈 하나, 라벨은 종류
(`feature`, `perf`, `test`, `ci`, ...), 레이어(`area:*`), 백엔드(`backend:*`), 진행 상태
(`needs-decision`, `blocked`)로 나눈다. PR은 `Closes #N`으로 이슈를 닫는다.

사람이 결정하는 것: ADR 승인, 가드/규칙 변경, 벤치마크 기준선 갱신, 릴리스.

브랜치: 작업은 `develop`에서 딴 `<prefix>/<kebab-summary>` 브랜치에서 하고 `develop`으로 PR을
보낸다. 다음 규칙은 GitHub 설정과 ruleset으로 강제된다. 다만 다른 브랜치로 연 PR은 막히지 않고 검사 실패로만
표시된다(`pr-target.yml`):
- 이슈는 누구나 열 수 있고, PR은 collaborator만 열 수 있다([CONTRIBUTING](../CONTRIBUTING.md)).
- 모든 PR은 `develop`을 대상으로 한다. 다른 PR 위에 쌓은 PR도 마찬가지다. `main`을 대상으로 하는 것은 릴리스 PR(`develop` -> `main`)뿐이다.
- `develop`과 `main`에는 누구도 직접 푸시할 수 없고, 두 브랜치로의 머지는 메인테이너(@devgyurak)만 할 수 있다.
- 태그는 메인테이너만 만들고 옮기고 지울 수 있다. 릴리스는 `main`의 `vX.Y.Z` 태그이고, 태그를 푸시하면
  배포된다(8절).

CI(`ci.yml`)는 모든 PR과 `develop`·`main` 푸시에서 돌기 때문에 back-merge와
bypass 머지도 검사된다. 그중 `proxy` 잡(PgBouncer와 ProxySQL 뒤에서 도는 측정과 스위트 일부, ADR-0015)은
그 푸시와 `proxy` 라벨이 붙은 PR에서만 돈다. `drivers/`, `connection/`, 프록시 서비스를 건드리는 PR에는 라벨을
붙인다. `oracle` 잡은 Oracle Database Free 23에서 통합 테스트를 둘로 나눠 돌린다(ADR-0024). 커밋/PR 제목은 접두사 하나를 쓴다:
`ADD:` `FIX:` `REF:` `DEL:` `DOCS:` `UPT:` (`commit` 스킬).

## 3. 서브 에이전트

| 에이전트 | 권한 | 루프에서의 역할 |
|---|---|---|
| `architect` | read-only | 설계 검토, ADR 리뷰 |
| `django-researcher` | read-only | Django 호출 체인, 숨은 I/O, 포팅할 내부 API |
| `test-writer` | write | red 단계: 스펙으로부터 실패하는 테스트 작성 |
| `arch-guardian` | review | diff의 아키텍처 리뷰 |
| `code-reviewer` | review | 정합성 리뷰 (async, 트랜잭션, 드라이버) |
| `test-reviewer` | review | 테스트 규칙 준수와 충분성 |
| `perf-analyst` | review | 벤치마크 실행과 해석 |
| `translator` | write | `-XX` 번역본 동기화 |

`review` 에이전트는 명령(테스트, 벤치마크)은 실행할 수 있지만 파일은 절대 수정하지 않는다.

## 4. 기계적 강제

| 계층 | 도구 | 시점 |
|---|---|---|
| 포맷, 린트 | ruff | 편집 훅, `make lint`, pre-commit, CI |
| 타입 | ty | `make typecheck`, CI |
| 레이어 | import-linter | `make guard`, pre-commit, CI |
| 아키텍처 규칙 (A1xx/A2xx, A102 포함: `django.db.connections`는 `_django/connections.py`의 `swapped` 교체로만 쓰고 `compile/scope.py`만 import하고, 같은 모듈의 읽기 전용 `configured_databases()`는 `connection/lifecycle.py`만 import; A103: 동적 import와 introspection 속성; A101: `MySQLdb`를 import하는 Django 모듈(`mysql.base`, `mysql.introspection`)과 `django.utils.module_loading`은 `import M`, `from M import n`, `from P import M` 형태 모두 금지; A104: 드라이버(psycopg, asyncmy, oracledb)와 Django 모듈이 재노출하는 드라이버 이름은 `drivers/`에서만 (표: `tools/guards/reexports.py`; 어댑터 헬퍼는 `_django/postgresql_adapters.py` 경유이며 이 모듈은 `drivers/postgresql`만 import; Django 모듈의 `mogrify`는 어디서도 금지); A106: `adapt_method_mode`는 ASGI 핸들러에서만; A107: 비밀번호 해시 함수는 `_django/passwords.py`에서만; A203: 비공개 Django import는 `asyncopation._django`에서만; ledger의 `[[dependency]]` 행(예: asgiref)은 guard가 형식만 검사하고 A202가 아니라 drift 테스트가 고정) | `tools/guards` | 편집 훅, `make guard`, pre-commit, CI |
| 테스트 규칙: GWT, 제어문 0개 (T1xx-T3xx) | `tools/guards` | 위와 동일 |
| 언어: 영어 + 번역본 (L1xx/L2xx) | `tools/guards` | 위와 동일 |
| 에이전트 설정 불일치 | `tools/agentsync.py --check` | `make agents-check`, pre-commit, CI |
| 정합성 | 4개 백엔드에서 pytest 차등 테스트(Oracle은 `make test-oracle`. 23은 `ci.yml`에서 PR마다, 21은 `oracle.yml`에서 매일 밤 Python 3.15로), `compose_sql`은 순수 Python psycopg로도, drift 스위트(`tests/unit/django_drift`)와 MySQL wrapper 단위 테스트(`tests/unit/compile`, "`MySQLdb`가 로드되지 않음"을 확인하는 subprocess 검사 포함)는 mysqlclient가 설치된 integration job에서도 실행하며 `ASYNCOPATION_REQUIRE_MYSQLDB=1`이면 건너뛰던 MySQL wrapper drift 테스트가 실패로 바뀐다; 단위 테스트(`tests/unit`)는 integration job의 PostgreSQL 칸에서 Python 3.12, 3.14, 3.15로도 실행(`check` job은 기본 Python으로 실행) | `make test-int`, `make test-compose-python`, `make test-unit`, CI 매트릭스 |
| 업스트림 drift | `tests/unit/django_drift` (ledger, asgiref 핀) | `make test-unit`, CI; `django-main` canary job이 `django_pin` 테스트를 제외하고 이를 `tests/unit/compile`(mysqlclient 설치, `ASYNCOPATION_REQUIRE_MYSQLDB=1`; `ci.yml`의 step `django-drift` / `integration-drift`는 `test_pin_marker.py`가 id로 찾아 `name`을 제외하고 통째로 비교)과 함께 실행하고, 나머지 `tests/unit`과 `tests/integration`도 Django main에서 실행 |
| E2E | uvicorn + httpx | `make test-e2e`, CI (PostgreSQL, MySQL, MariaDB, Oracle 23을 각각 Python 3.13과 3.15로; Oracle 21은 매일 밤) |
| 보안 | Trivy: `uv.lock`과 `website/package-lock.json`의 알려진 취약점, Dockerfile 실수, 비밀 값 (HIGH와 CRITICAL이면 실패; `trivy.yaml`) | `make trivy`, CI (`trivy.yml`: 모든 PR과 푸시, `develop`은 매주) |
| 웹사이트 | 모든 페이지, 문구, 링크를 갖춰 빌드되는지. `website/`, `docs/`, `branding/`, `examples/api_frameworks/README.md`, README, CHANGELOG, `website.yml`이 바뀔 때 | `make website`, CI (`website.yml`, 9절) |
| 성능 | micro + k6 하네스 | `make bench-micro` / `make bench`, CI (수동 / 야간) |
| 브랜치 흐름 | GitHub 설정과 ruleset + `branch-policy.yml` + `pr-target.yml` + `CODEOWNERS` | 모든 푸시, PR, 태그 |

가드에는 인라인 예외 처리(suppression)가 없다. 가드가 아니라 코드를 고친다. 가드를 바꾸려면 사람이
결정해야 한다.

## 5. 테스트 규칙 요약

모든 테스트는 `# given` / `# when` / `# then` 마커를 갖고, `for`, `while`, `if`, `try`, `match`,
컴프리헨션, 조건 표현식을 포함하지 않는다. 변형은 `pytest.mark.parametrize`나 Hypothesis로 만들고,
헬퍼 로직은 `tests/support/`에 둔다. 읽기 경로는 sync ORM과의 차등 테스트로 검증하며, async
커넥션은 pytest-django의 테스트별 트랜잭션을 볼 수 없으므로 커밋된 시드 데이터
(`readonly_db` / `writable_db`)를 사용한다.

## 6. 언어

코드, 주석, 문서, 에이전트 파일의 원본 언어는 영어다. `docs/i18n.toml`에 등록된 사람용 문서는
`<stem>-<LANG>.md` 형식의 번역본(예: `README-KO.md`)을 함께 둔다. 번역본은 자신이 번역된 영어
리비전을 고정하므로, 영어 원문이 바뀌면 가드가 번역본을 오래된(stale) 것으로 표시한다.

## 7. 자주 쓰는 명령

```bash
make db-up && make check          # 세션 시작
make test-int ASYNCOPATION_DB=mysql   # 여러 프로세스로 실행. PYTEST_WORKERS=0이면 하나
make agents-sync                  # .agents/ 수정 후
uv run python -m tools.guards --changed
make bench-micro                  # 핫 패스 변경 시
```

## 8. 릴리스

**버전.** [유의적 버전](https://semver.org/lang/ko/)을 따른다. `0.y.z` 동안에는 마이너 릴리스가 공개
API를 깰 수 있고, 그때는 CHANGELOG의 **Breaking** 항목에 적는다. 공개 API는 `asyncopation`과
`asyncopation.testing`이 내보내는 이름과 문서화된 설정이다. `asyncopation._django`와 나머지 패키지는
내부용이다. 버전마다 고정한 Django 마이너 하나만 지원하므로, 다음 Django 마이너 지원은 마이너 릴리스로
낸다. 알파, 베타, 릴리스 후보는 `X.Y.ZaN`, `X.Y.ZbN`, `X.Y.ZrcN`이다.

**CHANGELOG.** 사용자에게 보이는 것을 바꾸는 PR은 `## [Unreleased]` 아래에 항목을 추가한다. 릴리스 PR은
그 제목을 `## [X.Y.Z] - <날짜>`로 바꾸고 위에 빈 `## [Unreleased]`를 새로 만든다. 0.1.0 섹션만은 릴리스 노트로 새로 썼고, 원래 항목은
[development-log-0.1.0.md](development-log-0.1.0.md)에 있다.

**절차** (메인테이너만 한다. 에이전트는 태그를 만들지 않는다):
1. `develop`으로 PR을 보내 CHANGELOG 섹션에 버전과 날짜를 적는다. 섹션은 100,000자를 넘을 수 없다(GitHub
   릴리스의 한도는 125,000자다). 라벨이 없는 PR은 릴리스의 "Other changes"로 들어가므로 먼저 라벨을 붙인다.
   `gh workflow run release.yml --ref develop -f tag=vX.Y.Z`로 아무것도 배포하지 않고 빌드만 시험할 수 있다.
2. `develop` -> `main` PR을 머지 커밋으로 머지하고 `main`의 CI가 끝나기를 기다린다.
3. `git tag vX.Y.Z <머지 커밋> && git push origin vX.Y.Z`.

태그가 올라가면 `.github/workflows/release.yml`이 돈다. 태그가 버전 형식이고, 그 커밋이 `main`에 있으며
거기서 CI를 통과했고, CHANGELOG에 해당 섹션이 있어야 진행한다(`tools/release.py`). 그다음 태그에서 버전을
정하고(`pyproject.toml`은 `0.0.0` 그대로), README의 상대 링크가 그 태그의 파일을 가리키게 바꾸고(PyPI는 저장소 없이
README만 보여준다), 빌드하고, wheel을 세 드라이버와 함께 한 번 설치해 보고, PyPI에 올린 뒤 GitHub
릴리스를 만든다. 릴리스 본문은 CHANGELOG 섹션과 라벨별 머지된 PR 목록이다(`.github/release.yml`). PyPI에 올린 뒤에는
웹사이트 갱신도 시작한다(9절).

**첫 릴리스 전에 한 번**(2026-12-26에 마쳤다), 다음 순서로:
1. GitHub에서 `pypi` 환경을 만들어 메인테이너의 검토를 필수로 걸고 `v*` 태그만 허용한다. 환경이 없으면
   GitHub이 아무 보호 없이 직접 만들어 버린다.
2. PyPI에서 `django-asyncopation`의 trusted publisher를 추가한다(이 저장소, 워크플로 `release.yml`, 환경
   `pypi`).

그러면 태그를 푸시해도 검토를 기다린다. 승인하기 전에 실행의 커밋이 `main`의 릴리스 머지 커밋인지
확인한다.

태그 ruleset(2절)은 2026-12-26부터 적용돼 있다. 위의 검사는 태그가 가리키는 커밋에 들어 있는 워크플로로 실행되기
때문에, 이 ruleset이 없으면 태그를 푸시할 수 있는 사람이 검사를 뺀 커밋에 태그를 달 수 있다.

## 9. 웹사이트

[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/ko/)은 `website/`에서 [Astro](https://astro.build)와
[Starlight](https://starlight.astro.build)로 빌드하고, Cloudflare Workers에 정적 파일로 올린다.

**원본.** 원본은 지금처럼 `docs/guide`, `CHANGELOG.md`, README, `branding/`뿐이다. 사이트를 빌드할 때
`website/scripts/content.mjs`가 여기서 페이지를 만들고, 만들어진 파일은 git이 무시한다. 검색 엔진용 설명처럼 이
문서들에 없는 몇 가지 문구는 `website/texts/site.md`와 그 번역에 있다. 링크나 앵커가 가리키는 곳이 없을 때, 문장 속 코드가 적힌 그대로 나오지 않을 때, 첫
화면이 읽을 수 없는 형태로 README가 바뀌었을 때, 새 가이드의 설명이 이 파일에 없거나 메뉴
(`website/astro.config.mjs`)에 자리가 없을 때, CHANGELOG의 버전 제목이 `## [X.Y.Z] - YYYY-MM-DD` 형식이
아닐 때, 태그의 버전에 해당하는 섹션이 없을 때 빌드가 실패한다. 시험판 섹션과 `## [Unreleased]`는 허용되고
사이트에 나오지 않는다.

**링크 미리보기 이미지.** `website/assets/share.html`이 `share.png`와 `share-es.png`, `-ko`, `-pt`의 원본이다. 다시 만드는 방법은 그 파일의 첫
줄들에 있다. 페이지에 그 언어의 이미지가 없으면 빌드가 실패한다. 저장소의 GitHub 소셜 미리보기는 저장소 설정에서 직접
올린다. `share.png`를 쓸 수 있는 크기다(GitHub 권장은 1280 x 640).

**확인.** `make website`를 실행한 뒤 `make website-dev`로 http://localhost:4321 을 연다. 검색은 빌드한 사이트에서만
된다: `cd website && npm run preview`.

**배포.** `.github/workflows/website.yml`은 `develop`이 아니라 릴리스의 문서를 올린다. 릴리스가 자기 태그로 이
워크플로를 시작하며, 알파, 베타, 릴리스 후보는 제외한다. 별도의 실행이라서 실패해도 릴리스는 그대로다. 다시
실행하거나 릴리스 사이에 `website/`의 변경을 올리려면 마지막 릴리스의 태그로
`gh workflow run website.yml --ref develop -f tag=vX.Y.Z`를 실행한다. PyPI의 최신
릴리스만 올릴 수 있으므로, 늦게 끝나거나 다시 실행한 작업이 옛 문서를 되살리지 못한다.

**Cloudflare 접근 권한.** 워크플로는 저장소의 비밀 값 두 개, `CLOUDFLARE_API_TOKEN`과 `CLOUDFLARE_ACCOUNT_ID`를
읽는다. 토큰은 "Edit Cloudflare Workers" 템플릿으로 만들고 해당 계정과 `devgyurak.com` 영역으로 제한한다. 바꿀 때는
`gh secret set CLOUDFLARE_API_TOKEN`을 실행한다. `website` 환경은 첫 실행 때 GitHub가 만든 것으로, 제한도 자체 비밀
값도 없다. 그래서 이 저장소의 어느 브랜치에 있는 워크플로든 토큰을 쓸 수 있고, 포크에서 온 PR은 쓸 수 없다. 더
제한하려면 환경에서 `develop` 브랜치와 `v*` 태그만 허용하고 두 비밀 값을 환경에 넣은 다음, 저장소의 두 값을 지운다.
이때 워크플로는 고칠 필요가 없다. 그 뒤로는 토큰을 `gh secret set CLOUDFLARE_API_TOKEN --env website`로 바꾼다.
`--env`를 빼면 다시 저장소의 비밀 값이 되고, 사이트는 옛 토큰을 계속 쓴다.

**패키지.** `website/package-lock.json`은 Trivy가 검사한다. 업데이트는 `website/`에서 `npm update`로 한다.
`package.json`의 `overrides`는 Astro와 wrangler가 아직 취약한 버전을 요구하는 패키지를 고쳐진 버전으로 묶어 둔다. 더
필요 없어진 항목은 지운다.
