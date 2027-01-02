<!-- i18n: source=website/texts/site.md source-sha256=4951ea3b29b8 -->
# Textos del sitio web

Lo que dicen las páginas del sitio web además de los documentos del repositorio. `scripts/content.mjs` lo lee: un texto por línea y los mismos nombres en cada idioma.

## Página de inicio

- `landing.lead`: Django sigue construyendo el SQL. Asyncopation solo lo ejecuta de forma asíncrona.
- `landing.leadEnd`: Sin hilos, solo el event loop.
- `landing.start`: Empezar
- `landing.alpha`: alfa
- `landing.database`: Base de datos
- `landing.copy`: Copiar
- `landing.copied`: Copiado
- `landing.django`: ORM asíncrono de Django
- `landing.djangoHow`: un hilo, una tras otra
- `landing.oursHow`: event loop, una conexión cada una
- `landing.done`: listo
- `landing.time`: tiempo
- `landing.sketch`: Tres consultas en un <code>asyncio.gather()</code>. Es un esquema, no una medición.
- `landing.replay`: Reproducir de nuevo
- `landing.times`: las solicitudes por segundo de «{config}»
- `landing.rate`: solicitudes por segundo
- `landing.latency`: latencia p95
- `landing.config`: Configuración
- `landing.noPool`: Django no tiene pool de conexiones para MySQL, así que su ORM asíncrono abre una conexión por solicitud.
- `landing.fair`: Es el mejor caso para Asyncopation: el sitio no tiene middlewares síncronos y la base de datos se ejecuta en memoria en la misma máquina. Asyncopation es para aplicaciones que necesitan ASGI.
- `landing.notes`: Cómo leer estos números
- `landing.method`: Método, rangos, MariaDB y Oracle (en inglés)
- `landing.compare`: La misma vista, sin el hilo
- `landing.compareText`: Tus QuerySets se mantienen. Lo que cambia es la llamada que los ejecuta.
- `landing.compareLink`: Cada llamada y su reemplazo
- `landing.highlights`: Lo que obtienes
- `landing.guide`: Guía
- `landing.releases`: Notas de versión
- `landing.latest`: Última versión
- `landing.decisions`: Decisiones de diseño (en inglés)
- `landing.license`: Licencia BSD-3-Clause

## Menú

- `menu.start`: Empezar
- `menu.orm`: El ORM
- `menu.apis`: Django y API
- `menu.databases`: Bases de datos
- `menu.operations`: Pruebas y operación
- `menu.reference`: Referencia

## Buscadores

- `search.name`: Asyncopation para Django
- `search.home.title`: Asyncopation: ejecución asíncrona real para el ORM de Django
- `search.home`: Django sigue construyendo el SQL. Asyncopation solo lo ejecuta de forma asíncrona en PostgreSQL, MySQL, MariaDB y Oracle. Sin hilos, solo el event loop.
- `search.share`: Asyncopation: ejecución verdaderamente asíncrona para el ORM de Django
- `search.releases`: Todas las versiones de Asyncopation, la capa de ejecución asíncrona para el ORM de Django: novedades, correcciones, seguridad y cambios incompatibles.
- `search.setup`: Instala Asyncopation para PostgreSQL, MySQL, MariaDB u Oracle, envuelve la aplicación ASGI de tu proyecto Django y ajusta los pools de conexiones.
- `search.migration`: Migra un proyecto Django de aget(), asave() y sync_to_async a Asyncopation, vista por vista: qué cambiar y qué se comporta de otra manera.
- `search.reading`: Ejecuta cualquier QuerySet de Django sin un hilo: await aq(queryset).alist(), streaming de muchas filas con aiterator(), prefetch de relaciones y SQL directo.
- `search.relations`: Carga relaciones y campos diferidos en código Django asíncrono con afetch(): una consulta para muchos objetos y un error en vez de una consulta oculta.
- `search.writing`: Crea, guarda, actualiza y elimina modelos de Django en vistas asíncronas con acreate(), asave(), escrituras masivas, adelete() y relaciones muchos a muchos.
- `search.transactions`: async_atomic es transaction.atomic para Django asíncrono: savepoints, on_commit, errores y cancelación. Fuera de él, asyncio.gather lanza consultas en paralelo.
- `search.sessions`: Lee y escribe las sesiones de base de datos de Django en vistas asíncronas sin un hilo: un ajuste las lleva a las conexiones asíncronas de Asyncopation.
- `search.authentication`: Lee el usuario, comprueba permisos e inicia sesión desde vistas asíncronas de Django en conexiones asíncronas, con un reemplazo de ModelBackend.
- `search.api-frameworks`: Usa Asyncopation con django-ninja, adrf (Django REST framework), django-modern-rest y django-bolt: ejemplos probados y adaptadores de paginación.
- `search.mysql`: El ORM asíncrono de Django en MySQL y MariaDB con asyncmy: opciones del driver, sentencias canceladas y kill_on_cancel, streaming y estado de la sesión.
- `search.oracle`: El ORM asíncrono de Django en Oracle con python-oracledb en Thin mode: instalación, opciones, sentencias canceladas y qué es diferente en Oracle.
- `search.proxies`: Ejecuta Django asíncrono con Asyncopation detrás de PgBouncer o ProxySQL: modos de pooling que funcionan, versiones probadas y ajustes necesarios.
- `search.observing`: Observa cada consulta de tu código Django asíncrono: observadores para consultas lentas y métricas, e interceptores que se ejecutan alrededor de cada una.
- `search.testing`: Prueba código Django asíncrono con Asyncopation: RollbackTestCase revierte cada prueba, se cuentan consultas y las capas superiores no necesitan base de datos.
- `search.reference`: Todos los nombres públicos y ajustes de Asyncopation: aq, AsyncObjects, afetch, async_atomic, observe, las utilidades de pruebas y las opciones de DATABASES.

## Cuadros de aviso

- `box.important`: Importante
- `box.warning`: Advertencia
- `box.caution`: Precaución

## Starlight

- `starlight.i18n.untranslatedContent`: Las notas de versión están solo en inglés.
- `starlight.pagefind.clear_search`: Limpiar
- `starlight.pagefind.load_more`: Ver más resultados
- `starlight.pagefind.search_label`: Buscar en este sitio
- `starlight.pagefind.filters_label`: Filtros
- `starlight.pagefind.zero_results`: No se encontraron resultados para [SEARCH_TERM]
- `starlight.pagefind.many_results`: [COUNT] resultados para [SEARCH_TERM]
- `starlight.pagefind.one_result`: [COUNT] resultado para [SEARCH_TERM]
- `starlight.pagefind.alt_search`: No se encontraron resultados para [SEARCH_TERM]. Mostrando en su lugar resultados para [DIFFERENT_TERM]
- `starlight.pagefind.search_suggestion`: No se encontraron resultados para [SEARCH_TERM]. Prueba una de estas búsquedas:
- `starlight.pagefind.searching`: Buscando [SEARCH_TERM]...
