// Fails when a page in dist/ points to a page, a file or an anchor of the site that does not exist, or when the
// inline code of a document is not in its page exactly as it is written there. Also when a page has no picture for a
// shared link, or one in another language than its own.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DIST = resolve(dirname(fileURLToPath(import.meta.url)), '../dist');
const { site: ORIGIN } = JSON.parse(readFileSync(new URL('./site-address.json', import.meta.url), 'utf8'));

const NAMED = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const decode = (text) =>
  text.replace(/&(?:#x([\da-f]+)|#(\d+)|(amp|lt|gt|quot|apos));/gi, (_, hex, decimal, name) =>
    name ? NAMED[name.toLowerCase()] : String.fromCodePoint(parseInt(hex ?? decimal, hex ? 16 : 10)),
  );
/** A line break in inline code is shown as a space. */
const flat = (text) => text.replaceAll('\n', ' ');
const pages = new Map();
for (const name of readdirSync(DIST, { recursive: true })) {
  if (!name.endsWith('.html')) continue;
  const html = readFileSync(join(DIST, name), 'utf8');
  const ids = new Set([...html.matchAll(/\sid="([^"]*)"/g)].map(([, id]) => decode(id)));
  const links = [...html.matchAll(/\s(?:href|src)="([^"]*)"/g)].map(([, url]) => decode(url));
  const shared = [...html.matchAll(/<meta (?:property="og:image"|name="twitter:image") content="([^"]*)"/g)].map(([, url]) => decode(url));
  const locale = html.match(/<meta property="og:locale" content="([a-z]+)_/)?.[1];
  links.push(...shared);
  const code = new Set([...html.matchAll(/<code[^>]*>(.*?)<\/code>/gs)].map(([, text]) => flat(decode(text.replace(/<[^>]*>/g, '')))));
  pages.set(`/${name.replace(/index\.html$/, '')}`, { ids, links, shared, locale, code, alerts: /\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/.test(html.replace(/<(pre|code|button)\b.*?<\/\1>/gs, '')) });
}

const problems = new Set();
for (const [path, { alerts }] of pages) if (alerts) problems.add(`${path}: an alert box of GitHub is shown as text`);
for (const [path, { shared, locale }] of pages) {
  const image = `${ORIGIN}/${locale === 'en' ? 'share' : `share-${locale}`}.png`;
  if (shared.length !== 2 || shared.some((url) => url !== image)) problems.add(`${path}: the picture of a shared link is not ${image}`);
}
let checked = 0;
for (const [path, { links }] of pages) {
  for (const link of links) {
    const url = new URL(link, ORIGIN + path);
    if (url.origin !== ORIGIN) continue;
    checked += 1;
    const target = decodeURIComponent(url.pathname);
    const anchor = decodeURIComponent(url.hash.slice(1));
    const page = pages.get(target);
    if (!page && (target.endsWith('/') || !statSync(join(DIST, target), { throwIfNoEntry: false })?.isFile())) problems.add(`${path}: nothing at ${link}`);
    else if (page && anchor && !page.ids.has(anchor)) problems.add(`${path}: no anchor for ${link}`);
  }
}

const written = JSON.parse(readFileSync(new URL('../src/generated/code.json', import.meta.url), 'utf8'));
let compared = 0;
for (const [path, values] of Object.entries(written)) {
  for (const value of values) {
    compared += 1;
    if (!pages.get(path)?.code.has(flat(value))) problems.add(`${path}: the code ${value} is not on the page as it is written`);
  }
}

if (!checked || !compared || problems.size) {
  console.error([...problems].join('\n') || 'no links found: is dist/ built?');
  process.exit(1);
}
console.log(`${checked} links in ${pages.size} pages lead somewhere, ${compared} pieces of inline code are as written`);
