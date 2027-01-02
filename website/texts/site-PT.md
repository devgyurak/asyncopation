<!-- i18n: source=website/texts/site.md source-sha256=4951ea3b29b8 -->
# Textos do site

O que as páginas do site dizem além dos documentos do repositório. O `scripts/content.mjs` lê este arquivo: um texto por linha e os mesmos nomes em cada idioma.

## Página inicial

- `landing.lead`: O Django continua gerando o SQL. O Asyncopation só o executa de forma assíncrona.
- `landing.leadEnd`: Sem threads, só o event loop.
- `landing.start`: Começar
- `landing.alpha`: alpha
- `landing.database`: Banco de dados
- `landing.copy`: Copiar
- `landing.copied`: Copiado
- `landing.django`: ORM assíncrono do Django
- `landing.djangoHow`: uma thread, uma após a outra
- `landing.oursHow`: event loop, uma conexão para cada
- `landing.done`: fim
- `landing.time`: tempo
- `landing.sketch`: Três consultas em um <code>asyncio.gather()</code>. Um esboço, não uma medição.
- `landing.replay`: Reproduzir de novo
- `landing.times`: as requisições por segundo de “{config}”
- `landing.rate`: requisições por segundo
- `landing.latency`: latência p95
- `landing.config`: Configuração
- `landing.noPool`: O Django não tem pool de conexões para MySQL, então seu ORM assíncrono abre uma conexão por requisição.
- `landing.fair`: É o melhor caso para o Asyncopation: o site não tem middlewares síncronos e o banco de dados roda em memória na mesma máquina. O Asyncopation é para aplicações que precisam de ASGI.
- `landing.notes`: Como ler estes números
- `landing.method`: Método, intervalos, MariaDB e Oracle (em inglês)
- `landing.compare`: A mesma view, sem a thread
- `landing.compareText`: Seus QuerySets continuam os mesmos. O que muda é a chamada que os executa.
- `landing.compareLink`: Cada chamada e sua substituta
- `landing.highlights`: O que você ganha
- `landing.guide`: Guia
- `landing.releases`: Notas de versão
- `landing.latest`: Última versão
- `landing.decisions`: Decisões de design (em inglês)
- `landing.license`: Licença BSD-3-Clause

## Menu

- `menu.start`: Começar
- `menu.orm`: O ORM
- `menu.apis`: Django e APIs
- `menu.databases`: Bancos de dados
- `menu.operations`: Testes e operação
- `menu.reference`: Referência

## Buscadores

- `search.name`: Asyncopation para Django
- `search.home.title`: Asyncopation: execução assíncrona real para o ORM do Django
- `search.home`: O Django continua gerando o SQL. O Asyncopation só o executa de forma assíncrona no PostgreSQL, MySQL, MariaDB e Oracle. Sem threads, só o event loop.
- `search.share`: Asyncopation: execução realmente assíncrona para o ORM do Django
- `search.releases`: Todas as versões do Asyncopation, a camada de execução assíncrona para o ORM do Django: novidades, correções, segurança e mudanças incompatíveis.
- `search.setup`: Instale o Asyncopation para PostgreSQL, MySQL, MariaDB ou Oracle, envolva a aplicação ASGI do seu projeto Django e ajuste os pools de conexões.
- `search.migration`: Migre um projeto Django de aget(), asave() e sync_to_async para o Asyncopation, uma view por vez: o que mudar e o que se comporta de forma diferente.
- `search.reading`: Execute qualquer QuerySet do Django sem uma thread: await aq(queryset).alist(), streaming de muitas linhas com aiterator(), prefetch de relações e SQL puro.
- `search.relations`: Carregue relações e campos adiados em código Django assíncrono com afetch(): uma consulta para muitos objetos e um erro em vez de uma consulta oculta.
- `search.writing`: Crie, salve, atualize e exclua modelos do Django em views assíncronas com acreate(), asave(), escritas em massa, adelete() e relações muitos para muitos.
- `search.transactions`: async_atomic é o transaction.atomic para Django assíncrono: savepoints, on_commit, erros e cancelamento. Fora dele, asyncio.gather faz consultas em paralelo.
- `search.sessions`: Leia e grave as sessões de banco de dados do Django em views assíncronas sem uma thread: uma configuração as leva às conexões assíncronas do Asyncopation.
- `search.authentication`: Leia o usuário, verifique permissões e faça login em views assíncronas do Django por conexões assíncronas, com um substituto do ModelBackend.
- `search.api-frameworks`: Use o Asyncopation com django-ninja, adrf (Django REST framework), django-modern-rest e django-bolt: exemplos testados e adaptadores de paginação.
- `search.mysql`: O ORM assíncrono do Django no MySQL e MariaDB com asyncmy: opções do driver, instruções canceladas e kill_on_cancel, streaming e estado da sessão.
- `search.oracle`: O ORM assíncrono do Django no Oracle com python-oracledb em Thin mode: instalação, opções, instruções canceladas e o que é diferente no Oracle.
- `search.proxies`: Execute Django assíncrono com o Asyncopation atrás do PgBouncer ou ProxySQL: modos de pooling que funcionam, versões testadas e configurações necessárias.
- `search.observing`: Veja cada consulta do seu código Django assíncrono: observadores para consultas lentas e métricas, e interceptadores executados em torno de cada uma.
- `search.testing`: Teste código Django assíncrono com o Asyncopation: RollbackTestCase desfaz cada teste, consultas são contadas e camadas superiores dispensam o banco.
- `search.reference`: Todos os nomes públicos e configurações do Asyncopation: aq, AsyncObjects, afetch, async_atomic, observe, utilitários de teste e opções em DATABASES.

## Caixas de aviso

- `box.important`: Importante
- `box.warning`: Aviso
- `box.caution`: Cuidado

## Starlight

- `starlight.i18n.untranslatedContent`: As notas de versão estão disponíveis só em inglês.
- `starlight.pagefind.clear_search`: Limpar
- `starlight.pagefind.load_more`: Ver mais resultados
- `starlight.pagefind.search_label`: Pesquisar neste site
- `starlight.pagefind.filters_label`: Filtros
- `starlight.pagefind.zero_results`: Nenhum resultado para [SEARCH_TERM]
- `starlight.pagefind.many_results`: [COUNT] resultados para [SEARCH_TERM]
- `starlight.pagefind.one_result`: [COUNT] resultado para [SEARCH_TERM]
- `starlight.pagefind.alt_search`: Nenhum resultado para [SEARCH_TERM]. Mostrando resultados para [DIFFERENT_TERM]
- `starlight.pagefind.search_suggestion`: Nenhum resultado para [SEARCH_TERM]. Tente uma destas pesquisas:
- `starlight.pagefind.searching`: Pesquisando [SEARCH_TERM]...
