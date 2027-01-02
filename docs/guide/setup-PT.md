<!-- i18n: source=docs/guide/setup.md source-sha256=84fa2f37cef1 -->
# Instalação e configuração

## Instalação

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 e psycopg_pool 3.3+
pip install "django-asyncopation[mysql]"        # asyncmy, para MySQL e MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

O psycopg precisa da biblioteca cliente do PostgreSQL (libpq) na máquina; `pip install "psycopg[binary]"` traz a sua própria.
O extra do PostgreSQL precisa de `psycopg-pool>=3.3`, a primeira versão que aceita uma função de senha assíncrona.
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
caminhos do Django. Quem lê `settings.MIDDLEWARE` recebe o que você escreveu ali. Se outros handlers são carregados no mesmo momento dez vezes seguidas, os middlewares do Django rodam em uma thread, e um
`RuntimeWarning` avisa disso.

Scripts e testes chamam por conta própria `await asyncopation.setup()` e `await asyncopation.close(timeout=10)`.
Usar um banco de dados antes de `setup()` (no caminho das consultas, por exemplo `alist()`) abre o pool dele uma vez, sob demanda, e registra no log
um aviso que recomenda o wrapper de lifespan. `setup()` abre todos os bancos de dados cujo engine tem
suporte (`django.db.backends.postgresql`, `django.db.backends.mysql`, que cobre MySQL e MariaDB, e `django.db.backends.oracle`, ou um backend do projeto cujo engine canônico é indicado em `ASYNCOPATION["engine"]`) e ignora os demais.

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
configurações de pool próprias ([MySQL](mysql-PT.md), [Oracle](oracle-PT.md)). Todos os bancos de dados também aceitam
a função de senha e a chave de engine descritas abaixo em `DATABASES[alias]["ASYNCOPATION"]`.

**Conte os dois lados.** O código síncrono (o admin, as views síncronas, `sync_to_async`, os métodos `a*` do próprio Django) usa
as conexões do Django, ao lado do pool do Asyncopation. Com `OPTIONS["pool"]` definido, o Django também usa um pool para as suas conexões, com os mesmos números
(e exige que `CONN_MAX_AGE` seja 0). O servidor precisa aceitar, por processo worker e banco de dados, `max_size` para o Asyncopation mais o que o Django abrir: outra vez `max_size` com
um pool, ou uma conexão por thread sem ele.

**Escolha `max_size`** a partir das consultas que são executadas ao mesmo tempo em um processo: as requisições em andamento
multiplicadas pelas consultas que cada uma executa com `gather()`. Uma consulta que não encontra conexão livre espera por `timeout`
segundos e então lança `OperationalError`. Um loop de `aiterator()` e um bloco `async_atomic` retêm sua
conexão durante toda a sua duração. [`pool_stats()`](observing-PT.md#números-do-pool) mostra quantas conexões estão em uso e quantas consultas esperam por uma.

**`CONN_HEALTH_CHECKS`** verifica uma conexão cada vez que o pool a empresta, em todos os bancos de dados. Isso é mais uma ida e volta ao servidor para cada consulta fora de uma
transação; o Django verifica uma vez por requisição.

Atrás do PgBouncer, do ProxySQL ou de outro pooler, consulte [proxies de conexão](proxies-PT.md).

## Senhas de uma função

Quando a senha muda enquanto o processo está em execução, por exemplo um token de autenticação IAM da AWS para
RDS ou Aurora, atribua a `ASYNCOPATION["password"]` uma função assíncrona:

```python
# settings.py
from myproject.passwords import password_for

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... as before
        "ASYNCOPATION": {
            "password": password_for,
        },
    }
}
```

```python
# myproject/passwords.py
async def password_for(alias: str) -> str: ...
```

O Asyncopation aguarda `password_for(alias)` para cada conexão que tenta abrir: a primeira
conexão de `setup()`, cada conexão que um pool abre na inicialização, quando ele cresce e depois de uma
conexão ser substituída, e a conexão de `kill_on_cancel` no MySQL e no MariaDB. A função
recebe o alias, então uma função pode atender vários bancos de dados, e retorna um `str`.

`PASSWORD` em `DATABASES` continua sendo o do Django: as migrações, o admin e as views síncronas o usam, ou o
backend do seu projeto descrito em [um backend do seu projeto](#um-backend-do-seu-projeto). Para as
conexões do Asyncopation, a função vence `PASSWORD` e uma senha em `OPTIONS`.

Somente funções assíncronas são aceitas: um `async def`, ou um objeto cujo `__call__` seja um, o que se adapta
a um cache de tokens. Uma função síncrona bloquearia o event loop, porque a renovação de credenciais do `boto3` pode fazer uma requisição HTTP; chame o `boto3` com
`await asyncio.to_thread(...)`. Uma função síncrona marcada apenas com `inspect.markcoroutinefunction` também é recusada, pois o corpo dela continua rodando em linha. Um caminho com pontos não é aceito: importe a função em `settings.py`.
O módulo dela não deve importar modelos, e a função não deve consultar o banco de dados cuja senha
retorna (essa consulta abriria uma conexão e chamaria a função de novo). As chamadas podem se sobrepor, então um
cache precisa de um `asyncio.Lock`; uma tarefa worker chama a função no pool do PostgreSQL e na
conexão `kill_on_cancel` do MySQL/MariaDB, então ela não deve depender de variáveis de contexto.

Cada chamada é limitada pelo `timeout` do pool (30 segundos por padrão), incluindo a primeira
conexão. Uma chamada que ainda está rodando quando o timeout expira termina com um `TimeoutError` que nomeia a
função, o alias e o limite. A primeira conexão do PostgreSQL, MySQL e MariaDB lança esse `TimeoutError`
diretamente; nos demais casos ele é a causa do `OperationalError` de timeout (no PostgreSQL, como a causa de
`psycopg_pool.PoolTimeout`, que é a causa do `OperationalError` dele). O Oracle tem um único prazo para abrir
todas as suas conexões iniciais, então a primeira conexão que trava também lança o `OperationalError`.
`setup()` lança na hora um erro que a função lança para a primeira conexão; uma conexão inicial posterior de
`min_size` que falha faz isso na hora no MySQL, MariaDB e Oracle, e depois da espera de 30 segundos de
inicialização do pool no PostgreSQL. No MySQL, MariaDB e Oracle o erro da função
chega ao chamador quando acontece, como o mesmo objeto de erro: um `OSError`, um `TimeoutError` ou
um erro da biblioteca do banco de dados não é traduzido e não é uma conexão perdida. Um `CancelledError`
que a função lança enquanto a tarefa em si não foi cancelada é lançado como um `OperationalError` com o
`CancelledError` como causa (na inicialização ou no empréstimo de um pool do PostgreSQL, como causa do `PoolTimeout`),
então não cancela o chamador. No sentido inverso, uma função que captura um cancelamento e devolve uma senha não o
desfaz: a chamada expirou, ou o chamador dela está cancelado, do mesmo jeito. Fechar um pool cancela as
chamadas em andamento. Com `kill_on_cancel`, uma tentativa tem 5 segundos, incluindo a chamada; se ela falha, isso só vai para o log. No MySQL e no MariaDB o
limite de login `OPTIONS["connect_timeout"]` de `setup()` e da primeira consulta não conta o tempo da função
([MySQL](mysql-PT.md#driver-e-opções)); o `timeout` do pool acima conta. O erro guardado
para o PostgreSQL é limpo no próximo sucesso e em `close()`.

No MySQL e no MariaDB a senha devolvida precisa caber em `latin1`: qualquer outro texto lança um `ValueError`
que nomeia a função e `latin1`, nunca o valor.

A senha não está em nenhum `repr()` de uma configuração, e o Asyncopation não registra no log nem o resultado nem
os argumentos de uma conexão. O erro de uma função de senha aparece em uma mensagem de log apenas pelo nome da sua
classe: o próprio Asyncopation, um hook `on_commit()` robusto, o armazenamento de sessões e os loggers de
requisições, de segurança, de despacho e de tarefas do Django mostram apenas a classe. A mensagem de uma inicialização que falha no `LifespanApp` também. Um logger do próprio projeto que registra a exceção em si não é coberto. O filtro desses loggers só é instalado quando um banco de dados tem uma função de senha. Para cobrir loggers
`django.security.<class>` criados depois da inicialização, ele envolve a fábrica de registros `logging` de
todo o processo e `makeLogRecord`; um projeto que substitui qualquer uma das duas pode chamar `configure()` de novo antes de `setup()`.

Uma configuração recusada lança `ImproperlyConfigured`: uma função síncrona, um caminho com pontos,
`pool` em `ASYNCOPATION` no PostgreSQL (o pool fica em `OPTIONS["pool"]`),
`OPTIONS["password_creator"]` ao lado da função no MySQL e no MariaDB, `OPTIONS["access_token"]`
ao lado dela no Oracle, e no Oracle um string de conexão `NAME` que contém credenciais (`user/password@...`; quando `USER` está vazio, também `user/password` ou `host:1521/service`), ou um `USER` vazio, ao lado dela: coloque o usuário em `USER` e o endereço em `NAME` (com `USER` definido, `host/service`, `host:1521/service` e `//host/service` são endereços; uma URL com `tcp://`, `tcps://` ou `//` inicial cujo valor da consulta contém `@`, como `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, é aceita, assim como um descritor de conexão válido). Um resultado que não é um `str` lança `TypeError` quando a função é chamada, com o nome
da função e o tipo do resultado na mensagem, e nunca o seu valor.

### Um cache de tokens

Os tokens de autenticação IAM da AWS para RDS e Aurora valem 15 minutos. Guarde o token em cache por alias
e renove-o um minuto antes; o lock agrupa em uma única busca as chamadas que se sobrepõem:

```python
# myproject/passwords.py
import asyncio
import time

import boto3
from django.conf import settings


class TokenPassword:
    def __init__(self, region: str, lifetime: float = 14 * 60) -> None:
        self.region = region
        self.lifetime = lifetime
        self.lock = asyncio.Lock()
        self.tokens: dict[str, tuple[str, float]] = {}

    async def __call__(self, alias: str) -> str:
        async with self.lock:
            now = time.monotonic()
            token, expires = self.tokens.get(alias, ("", 0.0))
            if not token or now >= expires:
                db = settings.DATABASES[alias]

                def generate() -> str:
                    client = boto3.client("rds", region_name=self.region)
                    return client.generate_db_auth_token(
                        DBHostname=db["HOST"],
                        Port=int(db["PORT"] or 5432),
                        DBUsername=db["USER"],
                        Region=self.region,
                    )

                token = await asyncio.to_thread(generate)
                self.tokens[alias] = (token, now + self.lifetime)
            return token


tokens = TokenPassword("eu-west-1")
```

```python
# settings.py
from myproject.passwords import tokens

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST, PORT ... as before
        "ASYNCOPATION": {"password": tokens},
    }
}
```

O exemplo usa a porta padrão 5432 do PostgreSQL quando `PORT` está vazio; use 3306 para MySQL e
MariaDB. Um `asyncio.Lock` pertence a um único event loop: se o processo roda pools em mais de um
event loop, dê a cada loop o seu próprio `TokenPassword`.

No MySQL e no MariaDB a autenticação IAM da AWS envia a senha em texto puro, então defina
`OPTIONS["ssl"]` com o pacote de certificados da RDS como [a página do MySQL](mysql-PT.md#driver-e-opções)
descreve; caso contrário, o login falha com o erro 2059. O `boto3` é síncrono, então tanto criar o
cliente quanto assinar o token rodam em `asyncio.to_thread()`.

### Um backend do seu projeto

A conexão do próprio Django não chama a função. Para dar a ela também uma senha que muda, crie uma subclasse
do backend do Django, sobrescreva `get_connection_params()` (ou `get_new_connection()` no Oracle para mudar
a senha dele) e indique a subclasse em `ENGINE`. Atribua a `ASYNCOPATION["engine"]` um dos três engines do Django
que a subclasse estende:

```python
# myproject/db/backend/base.py
from django.db.backends.postgresql.base import DatabaseWrapper


class DatabaseWrapper(DatabaseWrapper):
    def get_connection_params(self):
        params = super().get_connection_params()
        params["password"] = current_password()  # Django's synchronous password source
        return params
```

```python
# settings.py
DATABASES = {
    "default": {
        "ENGINE": "myproject.db.backend",
        "ASYNCOPATION": {
            "engine": "django.db.backends.postgresql",
            "password": password_for,
        },
    }
}
```

`ASYNCOPATION["engine"]` é um de `django.db.backends.postgresql`, `django.db.backends.mysql`
(MySQL e MariaDB) e `django.db.backends.oracle`. O Asyncopation nunca importa o backend do projeto
e não verifica se ele é uma subclasse; o valor é confiado. Ao lado de um `ENGINE` que é
um desses três nomes, ele deve ser o mesmo. Sem a chave, outro `ENGINE` não tem suporte, como
antes. Os engines do `django.contrib.gis` (`django.contrib.gis.db.backends.postgis`, `.mysql`,
`.oracle` e `.spatialite`) são recusados com a chave; eles precisam de um wrapper de compilação de GIS próprio.

Com o pool de PostgreSQL do Django (`OPTIONS["pool"]`), o `get_connection_params()` do backend roda uma vez
quando o Django cria o pool, e cada conexão que o pool abre usa esse único resultado: uma senha ou um token que
ele devolve não é renovado. Com uma senha que muda, deixe o pool do Django desligado para esse alias e deixe o
Django chamar `get_connection_params()` para cada conexão nova.

O que o backend muda no SQL, nas `OPTIONS` ou na conexão não chega às conexões do Asyncopation;
os wrappers somente de compilação continuam os padrão do Django. Uma chave em `OPTIONS` que só o
backend conhece, como `use_iam_auth` do django-iam-dbauth, ainda falha no nosso driver: no MySQL e no
Oracle na configuração, no PostgreSQL quando o pool abre. Um backend de projeto de poucas linhas que
não precisa de nenhuma chave extra em `OPTIONS` é tudo o que falta.

### Limites

- Um login no RDS com autenticação IAM **não foi testado contra a AWS**: os testes usam um servidor
  de banco de dados local cuja senha muda e um substituto para a fonte de tokens. Não há
  validação contra uma instância real da RDS.
- Um pacote que lê as próprias chaves de `OPTIONS`, como o django-iam-dbauth, não pode ser usado com
  o Asyncopation no mesmo alias: nossos drivers recusam chaves que não conhecem. Use um backend próprio
  como mostrado acima.
- No PostgreSQL um erro da função aparece quando o empréstimo expira (30 segundos por padrão),
  como uma senha errada faz hoje; `setup()` devolve o erro da primeira conexão na hora, e o de uma
  conexão inicial posterior depois dos 30 segundos do pool.
- A função não deve consultar o banco de dados cuja senha fornece. O `access_token` do Oracle (tokens OAuth
  e OCI) e outros argumentos que mudam, como um certificado ou um nome de usuário, não têm
  suporte.
- No MySQL e no MariaDB, o asyncmy chama a função sob o lock do pool, então uma função lenta segura
  cada empréstimo do alias, também quando as conexões estão ociosas; um cache na função evita isso. Em
  todos os bancos de dados, `close()` dá a um empréstimo que espera pela função o seu `timeout` (10 segundos por padrão) e
  depois cancela a chamada: o empréstimo recebe um `OperationalError` e `close()` lança `TimeoutError`.
- `close()` também espera por uma função que demora para fazer a limpeza depois do seu cancelamento: até 5 segundos no
  PostgreSQL, onde a função depois termina por conta própria, sem fazer login. A função não deve chamar `uncancel()` na
  tarefa que a executa, que não é dela.
