import { defineRouteMiddleware } from '@astrojs/starlight/route-data';

/** What search engines read in the head of a page, where Starlight's own choice does not fit. */
export const onRequest = defineRouteMiddleware(({ locals, site }) => {
  const { entry, lang } = locals.starlightRoute;
  const { head } = locals.starlightRoute;
  const title = head.find(({ tag }) => tag === 'title')!;
  const meta = (property: string) => head.find(({ attrs }) => attrs?.property === property);
  const version = entry.id.match(/(?:^|\/)releases\/(\d.*)$/)?.[1];

  if (entry.id === '404') {
    head.push({ tag: 'meta', attrs: { name: 'robots', content: 'noindex' } });
  } else if (entry.data.template === 'splash') {
    meta('og:type')!.attrs!.content = 'website';
  } else if (version) {
    // Release notes are English at the address of every language: only the English one is for the index.
    title.content = `Asyncopation ${version}: release notes`;
    const address = new URL(`/releases/${version}/`, site).href;
    head.find(({ attrs }) => attrs?.rel === 'canonical')!.attrs!.href = address;
    meta('og:url')!.attrs!.content = address;
    locals.starlightRoute.head = head.filter(({ attrs }) => attrs?.rel !== 'alternate');
  } else if (!entry.data.title.includes('Django')) {
    title.content = `${entry.data.title} | Asyncopation ${lang === 'es' || lang === 'pt-BR' ? 'para' : 'for'} Django`;
  }
});
