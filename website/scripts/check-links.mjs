// Fails when a page in dist/ points to a page, a file or an anchor of the site that does not exist.
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DIST = resolve(dirname(fileURLToPath(import.meta.url)), '../dist');
const { site: ORIGIN } = JSON.parse(readFileSync(new URL('./site-address.json', import.meta.url), 'utf8'));

const decode = (text) => text.replaceAll('&amp;', '&').replaceAll('&#38;', '&');
const pages = new Map();
for (const name of readdirSync(DIST, { recursive: true })) {
  if (!name.endsWith('.html')) continue;
  const html = readFileSync(join(DIST, name), 'utf8');
  const ids = new Set([...html.matchAll(/\sid="([^"]*)"/g)].map(([, id]) => decode(id)));
  const links = [...html.matchAll(/\s(?:href|src)="([^"]*)"/g)].map(([, url]) => decode(url));
  pages.set(`/${name.replace(/index\.html$/, '')}`, { ids, links });
}

const problems = new Set();
let checked = 0;
for (const [path, { links }] of pages) {
  for (const link of links) {
    const url = new URL(link, ORIGIN + path);
    if (url.origin !== ORIGIN) continue;
    checked += 1;
    const target = decodeURIComponent(url.pathname);
    // Starlight gives the page for a wrong address the links of a page in every language.
    if (path === '/404.html' && target.endsWith('/404/')) continue;
    const anchor = decodeURIComponent(url.hash.slice(1));
    const page = pages.get(target);
    if (!page && (target.endsWith('/') || !existsSync(join(DIST, target)))) problems.add(`${path}: nothing at ${link}`);
    else if (page && anchor && !page.ids.has(anchor)) problems.add(`${path}: no anchor for ${link}`);
  }
}

if (!checked || problems.size) {
  console.error([...problems].join('\n') || 'no links found: is dist/ built?');
  process.exit(1);
}
console.log(`${checked} links in ${pages.size} pages lead somewhere`);
