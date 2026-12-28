<!-- i18n: source=docs/guide/setup.md source-sha256=338d0e786745 -->
# Instalação e configuração

## Instalação

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 e psycopg_pool
pip install "django-asyncopation[mysql]"        # asyncmy, para MySQL e MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

O psycopg precisa da biblioteca cliente do PostgreSQL (libpq) na máquina; `pip install "psycopg[binary]"` traz a sua própria.
No MySQL e no MariaDB, o Django precisa do `mysqlclient` como antes; consulte [MySQL e MariaDB](mysql-PT.md). O [Oracle](oracle-PT.md) também tem uma página própria.

Requisitos: Python 3.12+, Django 6.1 (6.1.4 ou posterior), asgiref 3.13+ e um servidor ASGI que envie eventos de lifespan (uvicorn,
hypercorn, granian) ou o [django-bolt](api-frameworks-PT.md#django-bolt). O `ENGINE` em `DATABASES` continua sendo o do próprio Django.

Use um servidor desses também em desenvolvimento: `uvicorn mysite.asgi:application --reload`. O `manage.py runserver` do Django é WSGI: cada
requisição roda em um event loop próprio, abre um novo pool e o deixa para trás. O Daphne não envia eventos de lifespan: os pools
são abertos no primeiro uso, com um aviso, e não são fechados no encerramento.

## Configuração

Adicione o app, para que `AppConfig.ready()` configure os drivers assíncronos a partir de `DATABASES`, e envolva
a aplicação ASGI para que os pools sejam abertos na inicialização e fechados no encerramento
(`LifespanApp` consome o escopo `lifespan` e não o repassa; o handler ASGI do Django não sabe
tratá-lo):

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

`asyncopation.asgi.get_asgi_application()` toma o lugar de `django.core.asgi.get_asgi_application()`, que também funciona. O handler
do Django inicia uma thread a cada requisição para fechar as conexões do ORM síncrono. Este só faz isso para uma requisição
que executou código síncrono ([ADR-0018](../adr/0018-asgi-handler.md)), e executa no event loop os middlewares do próprio Django: security, common, CSRF, X-Frame-Options, CSP, sessão,
autenticação e mensagens. `MIDDLEWARE` continua como está. A thread volta em uma requisição com

- uma view síncrona, uma resposta de streaming ou de arquivo, um arquivo enviado ou um corpo maior que `FILE_UPLOAD_MAX_MEMORY_SIZE`;
- uma consulta do ORM do Django, uma sessão que é salva (todas, com `SESSION_SAVE_EVERY_REQUEST`), a menos que seja uma de [`asyncopation.sessions.db`](sessions-PT.md) sem [partes próprias](sessions-PT.md#quando-a-sessão-é-salva-em-uma-thread), um usuário ou uma permissão que o [backend de autenticação](authentication-PT.md) do Django lê, um login, um hash de senha desatualizado, uma mensagem ou uma verificação de CSRF
  (POST, PUT, PATCH, DELETE; todas as requisições, com `CSRF_USE_SESSIONS`);
- um backend de cache com um `close()` próprio, como Memcached e Redis, depois que o cache foi usado; um mecanismo de sessão ou um armazenamento de
  mensagens seu;
- outro middleware que seja síncrono ou um `MiddlewareMixin` simples, ou um receptor de `request_started` ou `request_finished`
  seu ou de um pacote.

Com um `asgiref` diferente de 3.13 e 3.14, toda requisição recebe sua thread, como no Django, até que uma versão do Asyncopation ofereça suporte a ele.

Um pacote que intercepta o carregamento dos middlewares, como um de tracing, vê `asyncopation._django.middleware.…` em vez dos
caminhos do Django. Quem lê `settings.MIDDLEWARE` recebe o que você escreveu ali.

Scripts e testes chamam por conta própria `await asyncopation.setup()` e `await asyncopation.close(timeout=10)`.
Usar um banco de dados antes de `setup()` (no caminho das consultas, por exemplo `alist()`) abre o pool dele uma vez, sob demanda, e registra no log
um aviso que recomenda o wrapper de lifespan. `setup()` abre todos os bancos de dados cujo engine tem
suporte (`django.db.backends.postgresql`, `django.db.backends.mysql`, que cobre MySQL e MariaDB, e `django.db.backends.oracle`) e ignora os demais.

Para combinar os pools com outras tarefas de inicialização e encerramento, chame `setup()` / `close()` no seu próprio
handler de lifespan em vez de envolver a aplicação:

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # por exemplo, Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**Nos testes**, o executor de testes cria os bancos de dados de teste depois de `ready()` e altera `NAME`. Chame
`asyncopation.configure()` assim que eles existirem (por exemplo, em uma fixture de sessão logo depois de
`setup_databases`); até lá, abrir um driver falha com `ImproperlyConfigured` em vez de
conectar ao banco de dados original.

## Pools de conexões

O Asyncopation mantém um pool por banco de dados e event loop, ou seja, um por processo worker (no django-bolt, um por thread worker). Cada instrução fora de uma
transação pega uma conexão emprestada só enquanto dura; um bloco `async_atomic` retém uma até terminar.

No PostgreSQL, o pool é configurado no mesmo lugar que o do Django, `OPTIONS["pool"]`, com as opções de
[`psycopg_pool.AsyncConnectionPool`](https://www.psycopg.org/psycopg3/docs/api/pool.html):

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... como antes
        "OPTIONS": {"pool": {"min_size": 2, "max_size": 20, "timeout": 10}},
    }
}
```

Sem isso, o Asyncopation usa `min_size=1` e `max_size=10`. MySQL, MariaDB e Oracle têm
uma configuração própria ([MySQL](mysql-PT.md), [Oracle](oracle-PT.md)).

**Conte os dois lados.** O código síncrono (o admin, as views síncronas, `sync_to_async`, os métodos `a*` do próprio Django) usa
as conexões do Django, ao lado do pool do Asyncopation. Com `OPTIONS["pool"]` definido, o Django também usa um pool para as suas conexões, com os mesmos números
(e exige que `CONN_MAX_AGE` seja 0). O servidor precisa aceitar, por processo worker e banco de dados, `max_size` para o Asyncopation mais o que o Django abrir: outra vez `max_size` com
um pool, ou uma conexão por thread sem ele.

**Escolha `max_size`** a partir das consultas que são executadas ao mesmo tempo em um processo: as requisições em andamento
multiplicadas pelas consultas que cada uma executa com `gather()`. Uma consulta que não encontra conexão livre espera por `timeout`
segundos e então lança `OperationalError`. Um loop de `aiterator()` e um bloco `async_atomic` retêm sua
conexão durante toda a sua duração.

**`CONN_HEALTH_CHECKS`** verifica uma conexão cada vez que o pool a empresta, em todos os bancos de dados. Isso é mais uma ida e volta ao servidor para cada consulta fora de uma
transação; o Django verifica uma vez por requisição.

Atrás do PgBouncer, do ProxySQL ou de outro pooler, consulte [proxies de conexão](proxies-PT.md).
