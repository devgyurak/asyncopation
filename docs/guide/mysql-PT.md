<!-- i18n: source=docs/guide/mysql.md source-sha256=7b5632cce215 -->
# MySQL e MariaDB

> **Decida primeiro sobre `kill_on_cancel`.** Ele vem desativado por padrão. Quando um cliente se desconecta enquanto sua requisição espera por um bloqueio, a
> requisição é cancelada, mas a instrução permanece no servidor, por até 50 segundos (`innodb_lock_wait_timeout`), junto com
> sua sessão. Com `"ASYNCOPATION": {"kill_on_cancel": True}`, o Asyncopation encerra essa sessão imediatamente, por meio de mais uma
> conexão por processo; deixe-o desativado atrás de um proxy. [Instruções canceladas](#instruções-canceladas) explica os dois casos.

## O que é instalado e qual driver executa o quê

| Código | Driver | Conexões |
|---|---|---|
| `aq()`, `aobjects`, `asave()`, `async_atomic`, ... | asyncmy | o pool do Asyncopation |
| `Model.objects`, `migrate`, o admin, as views síncronas, os métodos `a*` do próprio Django | mysqlclient | as do Django, uma por thread |

- **O mysqlclient continua instalado**, também em produção. Com `ENGINE = "django.db.backends.mysql"`, o Django
  o carrega na inicialização, antes de qualquer consulta, porque definir modelos carrega o backend. O próprio Asyncopation nunca o importa.
- Há **um só módulo de configurações e uma só entrada em `DATABASES`** para os dois. Não procure um `ENGINE` do Asyncopation:
  não existe, e uma imagem sem o mysqlclient não tem suporte
  ([ADR-0008](../adr/0008-compile-only-wrapper-reachability.md)).
- **Dois conjuntos de conexões** chegam ao servidor. Por processo worker e banco de dados, conte com o `max_size` do pool,
  a conexão de `kill_on_cancel`, se você o usar, e uma para cada thread que executa o ORM síncrono do Django
  (`CONN_MAX_AGE` decide quanto tempo ela vive). Um processo que só atende views assíncronas com o Asyncopation
  abre poucas destas últimas. Em geral, são as sessões e a autenticação do Django que as abrem;
  com [nosso mecanismo de sessão](sessions-PT.md) e [nosso backend](authentication-PT.md) restam poucas.
- Uma instrução cancelada pode deixar sua sessão no servidor por algum tempo, então deixe folga em
  `max_connections` ([abaixo](#instruções-canceladas)).

## Driver e opções

O `ENGINE` é `django.db.backends.mysql` para os dois servidores, ou um backend do projeto que é uma subclasse dele com
`ASYNCOPATION["engine"]` indicando o engine canônico ([um backend do seu projeto](setup-PT.md#um-backend-do-seu-projeto)).
`pip install "django-asyncopation[mysql]"` instala o asyncmy e o `cryptography`, de que o login padrão
`caching_sha2_password` do MySQL 8 precisa.

As `OPTIONS` são compartilhadas com o mysqlclient e verificadas com base em `asyncmy.connect`: uma chave que só o mysqlclient conhece
lança `ImproperlyConfigured`, assim como um `binary_prefix` verdadeiro, que o asyncmy aceita, mas ignora. Os valores
são decodificados como com o mysqlclient (`TIME` como `datetime.time`, datas zero como `None`).

**Tempos limite de login.** `OPTIONS["connect_timeout"]` (segundos, 10 por padrão) limita cada conexão que `setup()` abre — a
primeira conexão de sondagem e cada uma das `min_size`, uma de cada vez — e a abertura disparada pela primeira consulta de um
processo sem `setup()`. Cobre a conexão TCP e o handshake TLS, a saudação do servidor, o login, as consultas de sessão do
asyncmy (`sql_mode`, `init_command`, autocommit) e a consulta `mysql_server_data` da sondagem. O prazo externo adiciona 50 ms para que o próprio prazo TCP/TLS do asyncmy possa vencer primeiro, lançando
`django.db.OperationalError` número 2003 (`Can't connect to MySQL server ...`); caso contrário, saudação, login ou
consulta parados lançam `django.db.OperationalError` número 2013 com uma mensagem `Lost connection to MySQL
server ...` (num servidor que aceita TCP e nunca responde, a conexão do Django lança a mesma classe e número para o
pacote inicial; o Django não tem limite para paradas posteriores). Um handshake TLS
parado pode dar qualquer um dos dois números. `True` e `False` como valor lançam `ValueError`. O tempo de uma função `ASYNCOPATION["password"]` não conta; o `timeout` do
pool o limita (uma chamada de `OPTIONS["password_creator"]` conta). Diferentemente do `connect_timeout` do Django, o limite
também cobre `init_command` e a consulta da sondagem: um `init_command` mais lento que ele agora falha onde o Django espera.
As consultas depois de `setup()` não são limitadas por `connect_timeout`; use limites do servidor (`max_statement_time`,
`max_execution_time`, tempos de espera de bloqueio) ou `OPTIONS["read_timeout"]`, que limita cada resposta do servidor.
As conexões que um pool abre depois (quando cresce ou substitui uma) são limitadas pelo `timeout` do pool;
de `connect_timeout` restam só os limites do próprio asyncmy para a conexão TCP e o handshake TLS. Um login de `setup()` (ou da primeira consulta de um processo sem `setup()`) que falha ou é
cancelado aborta o transporte na hora, também depois de estabelecido o TLS. O asyncmy fecha normalmente uma conexão
que falha ou é cancelada quando aberta depois por um pool, então em TLS um servidor silencioso pode mantê-la até o
tempo de espera de encerramento (30 segundos).

**TLS:** o asyncmy só usa TLS se `OPTIONS` tiver `ssl`; o mysqlclient o usa sempre que o servidor o oferece. Entre hosts diferentes, defina
`"OPTIONS": {"ssl": {"ca": "/path/to/ca.pem"}}`, que os dois drivers aceitam. O asyncmy então verifica o certificado e o nome do
host. Isso não funciona com o certificado que o MySQL gera para si mesmo: o Python 3.13 e posteriores o recusam mesmo com o
`ca.pem` dele. Para um servidor assim, `{"ssl": {"verify_mode": False}}` criptografa sem verificar; ou dê ao servidor um certificado
adequado. Sem um certificado verificado, alguém que possa alterar o tráfego entre a aplicação e o servidor pode
descobrir a senha e ler os dados.

**Um login que envia a senha em texto puro**, como a autenticação IAM da AWS para RDS e Aurora e alguns logins LDAP ou
PAM, precisa de `ssl` com o certificado e o nome do host verificados: para o RDS, defina `ca` com o pacote de certificados da AWS. Um socket Unix não precisa de `ssl`.
Caso contrário, falha com o erro 2059.

**Um charset diferente** do padrão `utf8mb4` deve ficar em `OPTIONS["charset"]`. **Nunca use `SET NAMES` para isso**, nem em
`init_command`: os valores são escapados para o charset que o driver conhece e, com outro no servidor, como `gbk`,
um valor pode ser executado como SQL.

As configurações do próprio Asyncopation têm uma chave separada, porque o Django passa todas as chaves de `OPTIONS` para `MySQLdb.connect`:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        # NAME, USER, PASSWORD, HOST ... como antes
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
            "kill_on_cancel": False,
        },
    }
}
```

| Opção do pool | |
|---|---|
| `min_size`, `max_size` | conexões mantidas abertas, e o máximo que pode haver |
| `timeout` | segundos que uma consulta espera por uma conexão antes de lançar `OperationalError` |
| `max_waiting` | quantas podem esperar ao mesmo tempo; 0 significa sem limite |
| `max_idle` | segundos que uma conexão pode ficar ociosa antes de ser substituída; não é um tempo de vida total como o `max_lifetime` do PostgreSQL |

Estes são os valores padrão. Com `CONN_HEALTH_CHECKS`, uma conexão recebe um ping cada vez que o pool a empresta, então cada consulta fora de uma
transação faz mais uma ida e volta ao servidor; o Django faz o ping uma vez por requisição.

`ASYNCOPATION["password"]` recebe uma [função de senha assíncrona](setup-PT.md#senhas-de-uma-função) para cada conexão do pool, a primeira
conexão e `kill_on_cancel`. Ela vence `PASSWORD` e `OPTIONS["password"]`; `OPTIONS["password_creator"]` é recusado ao lado dela.
O MySQL e o MariaDB codificam as senhas como `latin1`, então a função deve retornar texto que caiba em `latin1`; qualquer outro resultado lança `ValueError` nomeando a função e `latin1`, nunca o valor.
O asyncmy chama a função sob o lock do pool, então uma função lenta segura cada empréstimo do alias, mesmo quando as conexões estão ociosas;
um cache na função evita isso.
Com uma função de senha, um login que envia a senha em texto puro (autenticação IAM da AWS) ainda precisa de `OPTIONS["ssl"]` que verifique
o servidor e o nome do host, como descrito acima. Em um alias do PostgreSQL, `ASYNCOPATION` recebe apenas `password` e `engine`; o pool dele fica em
`OPTIONS["pool"]`.

## Instruções canceladas

Uma tarefa é cancelada por um timeout, por um `TaskGroup` que falhou ou pelo handler ASGI do Django quando o cliente se desconecta. O asyncmy então
fecha a conexão, o que custa uma reconexão, e **o servidor continua com a instrução**. Ele percebe a conexão fechada
quando volta a escrever nela, então uma escrita ou uma espera por um bloqueio de linha vai até o fim:

- Uma **espera por bloqueio de linha** dura até que o bloqueio seja concedido ou `innodb_lock_wait_timeout` (50 s por padrão) expire. No MySQL, uma
  espera por um bloqueio de metadados dura até `lock_wait_timeout`; o MariaDB percebe em cerca de 1 s. Os bloqueios que a
  transação obteve são mantidos até então.
- **`SLEEP()`** retorna em cerca de 5 s e `GET_LOCK()` em cerca de 1 s, mas a instrução continua: um `SLEEP()` por linha
  ainda é executado para cada linha restante (medido no MySQL 8.4 e no MariaDB 11.8).
- Uma escrita cancelada **fora de uma transação ainda pode ser confirmada**.
- A sessão permanece até a instrução terminar, então o servidor pode ter mais conexões que `max_size`.

**Para limitar essas instruções**, defina um limite no servidor em `OPTIONS["init_command"]`. O `max_statement_time` do MariaDB
(segundos: `SET SESSION max_statement_time = 30`) se aplica a todas as instruções. O `max_execution_time` do MySQL (milissegundos)
se aplica somente a `SELECT`, então limite as escritas pelas suas esperas por bloqueio
(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

**Para interrompê-las**, defina `"kill_on_cancel": True`. Quando uma instrução cancelada, um stream abandonado ou um stream que não foi lido
até o fim a tempo fecha uma conexão, o driver encerra a sessão dela no servidor com `KILL CONNECTION`. Uma tarefa em segundo plano
o envia por uma conexão própria, ao lado do pool; dentro de `async_atomic`, ele é enviado quando se sai do bloco mais
externo.

- Os bloqueios ficam livres quando o servidor termina de reverter a transação. Uma escrita cancelada só é confirmada se terminou
  antes disso.
- Um KILL que não foi enviado é um WARNING no logger `asyncopation.drivers.mysql`.
- **Deixe-o desativado atrás de um proxy ou de um balanceador de carga.** O driver compara primeiro a identidade do servidor e desativa a opção quando
  percebe um proxy, mas não consegue perceber todos.
- O usuário do banco de dados não precisa de direitos adicionais. Não lhe dê `CONNECTION_ADMIN` nem `SUPER`: ele poderia então encerrar sessões
  de outros usuários.

**Folga em `max_connections`:** `max_size` por processo e alias, mais os cancelamentos por segundo multiplicados pelos segundos em que uma instrução
cancelada continua (até o timeout de espera por bloqueio). Com `kill_on_cancel`: mais uma, mais os cancelamentos por segundo
multiplicados pelo tempo do KILL e do rollback, em geral menos de um segundo, e mais para escritas grandes
([ADR-0003](../adr/0003-driver-contract.md) traz medições).

## Streams que terminam antes do fim

`async for` sobre `aiterator()` lê do servidor enquanto você itera. O protocolo do MySQL precisa ler um resultado até o fim antes que a conexão
possa executar qualquer outra coisa, então sair do loop antes do fim tem um custo. Em resumo: **limite a consulta (slice, `LIMIT`)
quando um loop puder parar antes do fim, e feche um gerador que mantém um stream na tarefa que o itera**
(`async with contextlib.aclosing(gen()) as rows:`).

| Como o loop termina | Fora de uma transação | Dentro de uma transação |
|---|---|---|
| `break` | o restante é lido por no máximo 5 s, depois a conexão é substituída | o restante é lido, sem limite de tempo |
| um erro no corpo do loop | a conexão é substituída imediatamente | o restante é lido, sem limite de tempo |
| o loop é cancelado | a conexão é substituída imediatamente | o mesmo, então a transação é perdida |

- Ler um restante grande leva o tempo que for preciso, e isso é registrado uma vez como WARNING em `asyncopation.drivers.mysql` depois de 5 s.
- **O bloco mais externo é revertido** com um stream ainda aberto: o ROLLBACK fecha a conexão em vez de ler o
  restante. O servidor faz rollback quando percebe, e a próxima consulta abre uma nova conexão.
- **Depois de um erro no corpo do loop**, a transação é perdida se o servidor encerrar a leitura com um erro que não seja o do seu
  limite de tempo por instrução nem `KILL QUERY`, como um deadlock ou um timeout de espera por bloqueio. O erro do loop recebe uma
  nota, e a próxima instrução do bloco lança `TransactionManagementError`.
- **Enquanto a tarefa está sendo cancelada**, um stream que é fechado dentro de uma transação é lido por no máximo 5 s, e depois a
  transação é perdida (`OperationalError`). Isso inclui código de limpeza em `except asyncio.CancelledError:` ou `finally`, e
  uma tarefa que engoliu um cancelamento sem `Task.uncancel()`. Assim, quando `asyncio.timeout` interrompe um bloco aninhado e o bloco externo continua, um restante
  que leva mais de 5 s para ser lido faz perder a transação externa. O PostgreSQL fecha seu cursor
  imediatamente, e o bloco externo é confirmado.
- **Um gerador que você abandona sem fechar** é fechado mais tarde pelo event loop, em outra tarefa. O ROLLBACK mais externo não
  espera por isso. Um COMMIT ou um savepoint espera: no máximo 5 s quando a tarefa está sendo cancelada, e depois
  `TransactionManagementError`; um cancelamento durante a espera faz rollback imediatamente.
- Um **consumidor lento** pode perder sua conexão por causa do `net_write_timeout` do servidor.

Com **`DISABLE_SERVER_SIDE_CURSORS`**, o resultado é lido quando a consulta é executada, então uma única consulta não deixa nada por ler. Um `CALL` ainda
lê seus demais resultados no fechamento; um ROLLBACK fecha primeiro o stream e, assim como um COMMIT e um savepoint, espera,
sem limite de tempo, por um stream que outra tarefa está fechando.

## Estado da sessão

O estado que você mesmo define permanece na conexão do pool quando ela é devolvida: um `LOCK TABLES` sem
`UNLOCK TABLES`, um `SET SESSION`. O driver não o acompanha. Coloque as configurações de que toda conexão precisa em
`OPTIONS["init_command"]`.
