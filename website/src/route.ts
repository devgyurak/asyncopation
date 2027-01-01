import { defineRouteMiddleware } from '@astrojs/starlight/route-data';
import texts from './generated/texts.json';

/** Open Graph names a language with a territory. The Spanish of the guide is that of Latin America. */
const TERRITORIES: Record<string, string> = { root: 'en_US', es: 'es_LA', ko: 'ko_KR', pt: 'pt_BR' };

/** What search engines read in the head of a page, where Starlight's own choice does not fit. */
export const onRequest = defineRouteMiddleware(({ locals, site }) => {
  const { entry, locale } = locals.starlightRoute;
  const { head } = locals.starlightRoute;
  const title = head.find(({ tag }) => tag === 'title')!;
  const meta = (property: string) => head.find(({ attrs }) => attrs?.property === property);
  const version = entry.id.match(/(?:^|\/)releases\/(\d.*)$/)?.[1];

  // Release notes are English at the address of every language.
  meta('og:locale')!.attrs!.content = TERRITORIES[version ? 'root' : (locale ?? 'root')]!;

  if (entry.id === '404') {
    // One page for every wrong address: it has no address of its own, and no other languages.
    locals.starlightRoute.head = [
      ...head.filter(({ attrs }) => attrs?.rel !== 'alternate' && attrs?.rel !== 'canonical' && attrs?.property !== 'og:url'),
      { tag: 'meta', attrs: { name: 'robots', content: 'noindex' } },
    ];
  } else if (entry.data.template === 'splash') {
    meta('og:type')!.attrs!.content = 'website';
  } else if (version) {
    // Only the one at the English address is for the index.
    title.content = `Asyncopation ${version}: release notes`;
    meta('og:title')!.attrs!.content = title.content;
    const address = new URL(`/releases/${version}/`, site).href;
    head.find(({ attrs }) => attrs?.rel === 'canonical')!.attrs!.href = address;
    meta('og:url')!.attrs!.content = address;
    locals.starlightRoute.head = head.filter(({ attrs }) => attrs?.rel !== 'alternate');
  } else if (!entry.data.title.includes('Django')) {
    title.content = `${entry.data.title} | ${texts[(locale ?? 'en') as keyof typeof texts].search.name}`;
  }
});
