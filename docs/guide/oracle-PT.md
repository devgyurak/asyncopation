<!-- i18n: source=docs/guide/oracle.md source-sha256=34b5b0a8ad24 -->
# Oracle

> **Um driver, dois conjuntos de conexões.** O Django e o Asyncopation usam o python-oracledb, a partir da mesma entrada em `DATABASES`. O Asyncopation
> usa as conexões asyncio dele, que funcionam somente em **Thin mode**: um processo que chama `oracledb.init_oracle_client()` não pode usar o Asyncopation
> no Oracle.

## Instalação e versões

```bash
pip install "django-asyncopation[oracle]"
```

- **python-oracledb 26.2.** Outra versão minor é recusada, porque o que uma instrução cancelada deixa para trás difere entre as versões.
- **Oracle 19c ou posterior**, como no Django 6.1. Os testes são executados no 23 a cada mudança e no 21 todas as noites. O 19c não é testado.
- **Sem Thick mode.** Se as suas configurações chamam `init_oracle_client()`, ou se você tem a versão errada do python-oracledb, `setup()` ignora o banco de dados
  Oracle com um aviso, e uma consulta nele lança `ImproperlyConfigured`. Chame essa função nas configurações e em nenhum
  outro lugar depois delas: em `asgi.py` depois de `get_asgi_application()`, ou em um `AppConfig.ready()` que roda depois do `ready()` do Asyncopation, `setup()` falha e, com ele, a inicialização para todos os bancos de dados. Depois que o Asyncopation
  se conecta, o python-oracledb recusa o Thick mode.
- **Criptografia:** o Thin mode não tem a criptografia de rede nativa. Use TLS.

Para deixar um banco de dados Oracle só para o Django, passe a `setup()` somente os aliases que o Asyncopation deve abrir, no [seu próprio handler de lifespan](setup-PT.md#configuração): `await asyncopation.setup(["default"])`.
Deixe de fora o banco de dados Oracle e qualquer outro que só o Django use, como o SQLite: `setup()` lança um erro para um que não consegue abrir. Um banco de dados Oracle indicado ali precisa ser utilizável: a versão, o modo e as opções são então erros, não um motivo para pulá-lo.

## Opções

O `ENGINE` continua sendo `django.db.backends.oracle`, ou um backend do projeto que é uma subclasse dele com
`ASYNCOPATION["engine"]` indicando o engine canônico ([um backend do seu projeto](setup-PT.md#um-backend-do-seu-projeto)).
As `OPTIONS` são compartilhadas com o Django. Uma opção que o python-oracledb não conhece é recusada,
assim como as opções que buscam um token com código próprio, `params`, `pool_alias`, `conn_class`, os callbacks (`on_connect_callback` e outros)
e `"use_returning_into": False`. Uma opção recusada funciona como o Thick mode: um aviso, `setup()` ignora o banco de dados, e uma consulta nele lança `ImproperlyConfigured`.

O pool tem uma configuração própria, porque `OPTIONS["pool"]` é para as conexões do Django:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.oracle",
        "NAME": "db.example.com:1521/service",
        # USER, PASSWORD ... como antes
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
        },
    }
}
```

Estes são os valores padrão. As opções significam o mesmo que [no MySQL](mysql-PT.md#driver-e-opções), e `CONN_HEALTH_CHECKS` também: um ping para cada
consulta fora de uma transação.

`ASYNCOPATION["password"]` recebe uma [função de senha assíncrona](setup-PT.md#senhas-de-uma-função) chamada para cada conexão que o driver abre,
incluindo a primeira conexão de `open()`. Ela vence `PASSWORD` e `OPTIONS["password"]`; `OPTIONS["access_token"]` é recusado ao lado dela, e também é recusado um string de conexão `NAME` que
contém credenciais como `user/password@host:1521/service`. Com `USER` vazio, o python-oracledb também leria como credenciais um nome com uma barra (`user/password`, `host:1521/service`), então defina `USER` e coloque o endereço em `NAME` (`host/service`, `host:1521/service` e `//host/service` funcionam com `USER` definido; uma URL com `tcp://`, `tcps://` ou `//` inicial cujo valor da consulta contém `@`, como `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, e um descritor de conexão válido são aceitos; ao lado da função, uma URL de outro esquema, como `config-file://` ou `ldap://`, é recusada). Tokens de
acesso OAuth ou OCI não têm suporte em seu lugar.

**Nomes de host:** o python-oracledb resolve o nome do host com uma chamada bloqueante cada vez que abre uma conexão, e o event loop fica parado durante
esse tempo. Um endereço IP ou um resolvedor na mesma máquina evita isso. Com TLS, o certificado precisa corresponder ao que você escreve. Se `NAME` é um
alias de `tnsnames.ora`, esse arquivo também é consultado todas as vezes, igualmente com uma chamada bloqueante.

## Instruções canceladas

Uma tarefa é cancelada por um timeout, por um `TaskGroup` que falhou ou pelo handler ASGI do Django quando o cliente se desconecta. O driver pede ao servidor que
pare a instrução e espera no máximo 0.5 s pela resposta.

- **Uma consulta que está calculando** é interrompida em milissegundos, e a conexão é mantida.
- **Uma espera por um bloqueio de linha ou um sleep** não para. A conexão é fechada depois dos 0.5 s, e o **servidor continua** até que a espera
  termine. Fora de uma transação, uma escrita cancelada que esperava por um bloqueio **ainda é gravada** nesse momento.
- **Dentro de uma transação**, a conexão é sempre fechada. O servidor reverte a transação, no mais tardar quando a espera termina, e mantém seus
  bloqueios até então. Se o próprio COMMIT foi cancelado, ele pode ter sido confirmado.
- O servidor pode ter mais sessões que `max_size` por algum tempo. Deixe folga em `SESSIONS_PER_USER` e `processes`. Depois de muitos
  cancelamentos em pouco tempo, o listener pode recusar novas conexões por até um minuto (`ORA-12516`, `DPY-6000` ou `DPY-6005`).
- Acima de aproximadamente 0.15 s por ida e volta ao servidor, todo cancelamento custa a conexão.
- Em casos raros, o asyncio registra no log um erro de `data_received()` do python-oracledb em um cancelamento. Essa conexão é fechada e não é usada de novo.

## O que é diferente no Oracle

Os resultados são os do Django, com as regras do próprio Oracle. A maior parte desta lista também vale para o Django; a última parte, não.

**Uma string vazia é NULL.** Quando o Oracle é o banco de dados `default`, `filter(name="")` encontra as linhas em que `name` é NULL, e uma
[consulta declarada](reading-PT.md#consultas-executadas-com-frequência-declare) com o filtro `name=""` faz o mesmo. Onde não é possível garantir as linhas certas, a consulta declarada lança `ValueError` em vez disso, por exemplo com:

- um filtro negado em uma consulta com anotações;
- um filtro sobre uma relação que pode não existir, em uma consulta com anotações, expressões, um XOR, `select_for_update()` e similares.

**Não disponíveis**, nem no Django: `ignore_conflicts` e `update_conflicts`, `explain()`, `select_for_update()` com um slice e `contains` de um
`JSONField`. `abulk_create()` deixa as chaves primárias dos objetos sem valor.

**As chaves estrangeiras são verificadas no COMMIT.** Uma chave errada não lança um erro dentro do bloco, e sim no fim dele.

**Textos longos.** Um texto de mais de 32,767 bytes falha com `ORA-01461` em `abulk_create()` e `abulk_update()`, e em `asave()` e `acreate()` de um modelo
com uma chave primária própria, como um `UUIDField`. Com uma chave automática, e em `aupdate()`, ele é gravado.

**Mais de 1000 linhas com uma chave composta** precisam de `batch_size=1000` em `abulk_update()`, a partir do Oracle 23.4.

**Uma conexão perdida** geralmente lança `DatabaseError`; os outros bancos de dados dão `OperationalError`. Uma instrução posterior nessa conexão pode lançar
`InterfaceError`.

### O que é diferente do Django

- **Quando um COMMIT falha**, o Django pode deixar escapar um erro do python-oracledb, que `except django.db.DatabaseError` não captura. O Asyncopation sempre
  lança um erro de `django.db`, que `except django.db.Error` captura; o original é o `__cause__` dele. O Django também mantém os hooks de `on_commit()` do bloco que falhou, e seu próximo
  COMMIT nessa conexão os executa, a menos que um rollback ou um fechamento venha antes. O Asyncopation os descarta junto com o bloco.
- **Os valores LOB** vêm com sua linha. Onde o Django entrega um `oracledb.LOB` para ler, como em uma coluna de `raw()` que não pertence a nenhum campo, você recebe `str` ou
  `bytes`. Um LOB vazio que não é NULL é `None` em uma coluna dessas e em um `JSONField`. No Oracle 21, uma consulta com `JSONObject()`
  dá seus valores, enquanto o Django 6.1 pode falhar com `ORA-24826`.
- **`prefetch_related()` de uma chave estrangeira** funciona com mais de 1000 chaves diferentes. O Django 6.1 falha nesse caso a partir do Oracle 23.4.

O [ADR-0024](../adr/0024-oracle-driver.md) traz os motivos e as medições.
