<!-- i18n: source=README.md source-sha256=17e50d36a17a -->
<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</p>

**Execução realmente assíncrona para o ORM do Django**

[Site](https://asyncopation.devgyurak.com/pt/) · [Início rápido](#início-rápido) · [Guia](#guia) · [Como migrar do ORM assíncrono do Django](docs/guide/migration-PT.md) · [Referência da API](docs/guide/reference-PT.md) · [English](README.md) · [Espanhol](README-ES.md) · [Coreano](README-KO.md)

[![CI](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-4A515B)](pyproject.toml)
[![Django 6.1](https://img.shields.io/badge/django-6.1-4A515B)](docs/guide/migration-PT.md#limitações-conhecidas)
[![Licença: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-4A515B)](LICENSE)

<br>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-dark.svg">
    <img alt="Três consultas em um asyncio.gather(): o ORM assíncrono do Django as executa uma após a outra em uma única thread; o Asyncopation as executa ao mesmo tempo, cada uma em sua própria conexão" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-light.svg" width="760">
  </picture>
</p>

<sub>Três consultas em um <code>asyncio.gather()</code>. Um esboço, não uma medição.</sub>

<br>

</div>

O Django continua gerando o SQL. O Asyncopation o executa em drivers assíncronos nativos (psycopg 3 para PostgreSQL, asyncmy
para MySQL e MariaDB, python-oracledb para Oracle), em vez de em uma thread com `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # I/O assíncrono nativo
await books[0].afetch("author")  # carrega os autores de todos esses livros em uma única consulta
```

> [!WARNING]
> **Status: alpha.** Leitura, relações, escrita, exclusão e transações funcionam e são testadas em comparação com os
> resultados do próprio Django no PostgreSQL, MySQL, MariaDB e Oracle. A API ainda pode mudar. Consulte as [limitações conhecidas](docs/guide/migration-PT.md#limitações-conhecidas)
> e o [plano](docs/design/plan.md).

## Destaques

- **Consultas que realmente são executadas ao mesmo tempo.** Fora de uma transação, cada consulta de um `asyncio.gather()`
  recebe sua própria conexão do pool.
- **O ORM que você conhece.** Modelos, migrações, managers e QuerySets continuam os mesmos, e os resultados são comparados com os do ORM síncrono no
  PostgreSQL, MySQL, MariaDB e Oracle.
- **Nenhuma consulta escondida.** Uma relação que você não carregou lança uma exceção. `afetch()` a carrega para todos os objetos do resultado em uma única consulta.
- **Transações assíncronas.** `async_atomic` tem savepoints e `on_commit`, e uma escrita do próprio Django que escaparia do
  bloco lança uma exceção.
- **Uma view por vez.** Funciona ao lado do ORM síncrono, e `aq()` envolve qualquer QuerySet, inclusive de modelos que você não pode editar.

## Início rápido

**1. Instale.** Você precisa de Python 3.12+, Django 6.1 (6.1.4 ou posterior), asgiref 3.13+ e um servidor ASGI.
O extra do PostgreSQL precisa de `psycopg-pool>=3.3`.

```bash
pip install "django-asyncopation[postgresql]"  # ou [mysql], para MySQL e MariaDB, ou [oracle]
```

**2. Adicione o app e envolva a aplicação ASGI.**

```python
# settings.py: DATABASES continua como está
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py: abre os pools de conexões na inicialização e os fecha no encerramento
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

Execute-a com um servidor ASGI, também em desenvolvimento (`uvicorn mysite.asgi:application --reload`): `manage.py runserver` é WSGI e
abre um novo pool a cada requisição ([instalação e configuração](docs/guide/setup-PT.md)).

**3. Dê os managers assíncronos aos seus modelos.**

```python
# models.py
from asyncopation import AsyncFetch, AsyncObjects
from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey("Author", on_delete=models.CASCADE)

    objects = models.Manager()  # o ORM síncrono continua
    aobjects = AsyncObjects()
    afetch = AsyncFetch()
```

**4. Consulte.**

```python
# views.py
import asyncio

from asyncopation import aq, asave, async_atomic


async def dashboard(request):
    books, total = await asyncio.gather(  # duas consultas ao mesmo tempo, em duas conexões
        Book.aobjects.select_related("author").order_by("-id")[:20].alist(),
        Book.aobjects.acount(),
    )
    ...


async def rename(request, pk):
    async with async_atomic():
        book = await aq(Book.objects.select_for_update()).aget(pk=pk)
        book.title = request.POST["title"]
        await asave(book)
    ...
```

Um modelo que você não pode editar funciona com `aq(User.objects.filter(...))`. O que não foi carregado lança uma exceção em vez de
consultar sem você saber: `book.author` precisa de `select_related("author")` ou de `await book.afetch("author")`.

> [!IMPORTANT]
> **Escreva `await asave(book)`, não `await book.asave()`.** O segundo é do Django: salva em outra conexão e, por isso, dentro de
> `async_atomic` lança `TransactionEscapeError`. O mesmo vale para `book.adelete()`, `Book.objects.acreate()` e `book.tags.aadd()`
> ([transações](docs/guide/transactions-PT.md#os-métodos-do-próprio-django-não-fazem-parte-do-bloco)). Para manter a sintaxe do Django nos métodos
> de instância, declare o modelo como `class Book(AsyncModel, models.Model)` ([escrita](docs/guide/writing-PT.md#asyncmodel-a-sintaxe-do-django)). Pelo mesmo motivo, a `TestCase` do Django não funciona com
> o Asyncopation: use `RollbackTestCase` ([testes](docs/guide/testing-PT.md)).

## Guia

O guia também está em **[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/pt/)**, com busca.

| Página | |
|---|---|
| [Instalação e configuração](docs/guide/setup-PT.md) | instalação, ASGI, pools de conexões |
| [Como migrar do ORM assíncrono do Django](docs/guide/migration-PT.md) | o que mudar, o que se comporta de forma diferente, limitações conhecidas |
| [Leitura de dados](docs/guide/reading-PT.md) | `aq()`, `aobjects`, streaming, prefetch, managers relacionados |
| [Carregamento de relações](docs/guide/relations-PT.md) | `afetch()` |
| [Escrita e exclusão](docs/guide/writing-PT.md) | `asave()`, `acreate()`, escritas em massa, sinais, `adelete()` |
| [Transações](docs/guide/transactions-PT.md) | `async_atomic`, `on_commit`, concorrência |
| [Sessões](docs/guide/sessions-PT.md) | sessões em banco de dados sem uma thread |
| [Autenticação](docs/guide/authentication-PT.md) | usuários, permissões e logins nas conexões do Asyncopation |
| [Frameworks de API](docs/guide/api-frameworks-PT.md) | django-modern-rest, django-ninja, django-bolt e adrf, com adaptadores para a paginação e as views genéricas deles |
| [MySQL e MariaDB](docs/guide/mysql-PT.md) | mysqlclient, opções, instruções canceladas |
| [Oracle](docs/guide/oracle-PT.md) | Thin mode, opções, instruções canceladas, o que é diferente |
| [Proxies de conexão](docs/guide/proxies-PT.md) | PgBouncer, ProxySQL |
| [Observação de consultas](docs/guide/observing-PT.md) | logging, métricas, interceptadores |
| [Testes](docs/guide/testing-PT.md) | testes com rollback, contagem de consultas, testes sem banco de dados |
| [Referência da API](docs/guide/reference-PT.md) | todos os nomes públicos e todas as configurações |

## Benchmarks

Requisições por segundo e latência p95 de um mesmo site Django, com 50 clientes simultâneos; mediana de cinco execuções em uma única máquina:

| PostgreSQL | WSGI, ORM síncrono | ASGI, Django assíncrono | ASGI, Django assíncrono + pool do Django | ASGI, Asyncopation |
|---|---|---|---|---|
| Uma linha pela chave primária | 3,923 / 26 ms | 1,014 / 77 ms | 3,080 / 23 ms | 7,906 / 11 ms |
| Três consultas independentes (só o Asyncopation as executa ao mesmo tempo) | 2,583 / 32 ms | 875 / 98 ms | 2,039 / 40 ms | 3,894 / 24 ms |
| 20 linhas e uma relação | 2,469 / 42 ms | 1,006 / 79 ms | 1,787 / 41 ms | 3,297 / 24 ms |
| Inserção em uma transação | 2,434 / 47 ms | 1,006 / 76 ms | 1,994 / 39 ms | 4,270 / 22 ms |
| Conexões com o banco de dados (pico) | 39-40 | 44-49 | 40 | 36-40 |
| Memória, MB | 272-275 | 333-342 | 337-342 | 330-332 |

| MySQL | WSGI, ORM síncrono | ASGI, Django assíncrono | ASGI, Asyncopation |
|---|---|---|---|
| Uma linha pela chave primária | 4,158 / 25 ms | 711 / 107 ms | 7,703 / 12 ms |
| Três consultas independentes (só o Asyncopation as executa ao mesmo tempo) | 2,933 / 31 ms | 683 / 115 ms | 3,653 / 41 ms |
| 20 linhas e uma relação | 2,680 / 33 ms | 778 / 97 ms | 2,998 / 44 ms |
| Inserção em uma transação | 3,116 / 27 ms | 661 / 104 ms | 3,065 / 39 ms |
| Conexões com o banco de dados (pico) | 40 | 43-49 | 35-40 |
| Memória, MB | 317-321 | 393-476 | 288-328 |

- No PostgreSQL, o Asyncopation tem 1.8-2.6 vezes a vazão do ORM assíncrono do Django com o pool do Django. O ORM responde por 1.2-1.4 vezes e o nosso
  handler ASGI pelo restante, e só sem middlewares síncronos: este site não tem nenhum. Sem o pool, "Django assíncrono" abre uma conexão por requisição.
- O Django não tem pool para MySQL e MariaDB, então ali a diferença inclui o custo dessas conexões. A tabela do MySQL é anterior a uma mudança
  que reduziu o p95 do Asyncopation quando há requisições esperando por uma conexão.
- Na maioria dos casos, a vazão aqui é maior que a do WSGI (no MySQL, não na inserção, e no MySQL o p95 do Asyncopation costuma ser mais alto), mas isso não é motivo para migrar para ASGI: exige um site sem middlewares síncronos, e em uma máquina com 4 CPUs,
  antes de termos o handler, o WSGI era mais rápido. O Asyncopation é para aplicações que precisam de ASGI.
- No Oracle, medido em máquinas com 4 CPUs, tem 1.9-2.6 vezes a vazão do ORM assíncrono do Django com o pool do Django, e aproximadamente a do WSGI.
- O banco de dados estava na mesma máquina, em memória e sem esperar pelo disco, então as escritas são mais rápidas que em um servidor real.
- A máquina estava ocupada, e as execuções individuais variam muito. Os intervalos, o MariaDB, o Oracle e o método estão em [docs/benchmarks.md](docs/benchmarks.md).

## Desenvolvimento

Requisitos: [uv](https://docs.astral.sh/uv/), Docker e as dependências de compilação do `mysqlclient`
(`brew install mysql-client pkg-config` ou `apt install libmysqlclient-dev`).

```bash
uv sync --group mysql-sync   # grupos dev + e2e + mysqlclient (um `uv sync` simples o remove)
make db-up                  # PostgreSQL, MySQL, MariaDB via docker compose (tmpfs)
make check                  # ruff + ty + import-linter + guards + sincronização da configuração dos agentes + testes unitários
make test-int               # testes de integração (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer nos modos session/transaction: medições + parte da suíte
make proxysql-up && make test-proxysql  # o mesmo para o ProxySQL na frente do MySQL e do MariaDB
make oracle-up && make test-oracle  # Oracle Database Free (7 GB de disco), cerca de 40 minutos
make test-e2e               # inicia o uvicorn com o site do harness e os exemplos de frameworks de API (ASYNCOPATION_DB como acima)
make bench-micro            # micro-benchmarks no próprio processo
make bench                  # teste de carga com k6: WSGI vs ASGI com Django assíncrono vs Asyncopation
make bench-external-wait    # conexões enquanto as requisições esperam por outro serviço (PostgreSQL)
make website                # o site a partir do guia, com os links verificados (precisa de node)
make help                   # todo o resto
```

<details>
<summary>Mais sobre o ambiente: mysqlclient, variáveis de ambiente, ferramentas</summary>
<br>

O mysqlclient serve para os testes diferenciais do MySQL. Com ele instalado, execute também
`ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: a suíte de drift do
wrapper do MySQL e as verificações de que "nenhum `MySQLdb` é carregado" só têm sentido ali (a CI as executa
nos jobs de integração e do Django main).

`harness/settings.py` lê `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`, `ASYNCOPATION_TEST_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` e `ASYNCOPATION_LOG_LEVEL`. No MySQL/MariaDB,
o servidor dos testes e2e de lifespan e o driver dos testes de `kill_on_cancel` se conectam com um usuário próprio, criado pela conta root
do contêiner (`ASYNCOPATION_DB_ROOT_PASSWORD`, por padrão `asyncopation`; consulte a skill `test-db`).

Ferramentas: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, pytest-xdist, Hypothesis), ruff (formatação + lint),
ty (tipos), import-linter (camadas), as verificações do projeto em `tools/guards`, k6 (carga).

</details>

O repositório está preparado para Claude Code, Codex e Pi como cidadãos de primeira classe. Comece por
[docs/workflow.md](docs/workflow.md); os agentes leem [AGENTS.md](AGENTS.md) (o Claude Code, por meio de
[CLAUDE.md](CLAUDE.md)).

## Documentos do projeto

- [docs/design/plan.md](docs/design/plan.md) - contexto, design, roadmap
- [docs/architecture.md](docs/architecture.md) - camadas e invariantes
- [docs/adr/](docs/adr/) - registros de decisões de arquitetura
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - comportamento medido atrás de proxies de conexão (PgBouncer, ProxySQL; issue #89)
- [docs/benchmarks.md](docs/benchmarks.md) - benchmarks de carga: números e método
- [docs/free-threading.md](docs/free-threading.md) - threads em comparação com processos no Python sem o GIL, com medições
- [docs/workflow.md](docs/workflow.md) - o fluxo de desenvolvimento com agentes
- [branding/](branding/README.md) - o logotipo: arquivos, cores e como usá-los
- O inglês é o idioma de origem; os documentos traduzidos usam um sufixo `-<LANG>` (`README-KO.md`),
  consulte [docs/i18n.toml](docs/i18n.toml).

## O nome

*Syncopation*, a síncope musical, é um ritmo fora do tempo forte; com *async* na frente, o nome também é uma homenagem ao guitarrista Django Reinhardt, que deu nome ao Django.

## Licença

[BSD-3-Clause](LICENSE). O código adaptado de outros projetos está listado em [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
