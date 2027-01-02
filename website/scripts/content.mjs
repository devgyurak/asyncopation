// Prepares the pages of the site from the documents of the repository. docs/guide, CHANGELOG.md, README*.md
// and branding/ stay the only sources, with website/texts for the few words that are not in them: what this
// script writes is ignored by git and replaced by every run.
//
//   DOCS_ROOT  the checkout to read the documents from (default: the repository of this folder)
//   DOCS_REF   the tag or branch that links to other files of the repository point to (default: develop)
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, posix, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import GithubSlugger from 'github-slugger';
import { fromMarkdown } from 'mdast-util-from-markdown';
import { gfmFromMarkdown } from 'mdast-util-gfm';
import { toString } from 'mdast-util-to-string';
import { micromark, parse as parser, postprocess, preprocess } from 'micromark';
import { gfm, gfmHtml } from 'micromark-extension-gfm';
import { decodeString } from 'micromark-util-decode-string';
import { visit } from 'unist-util-visit';

const SITE = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const ROOT = resolve(process.env.DOCS_ROOT ?? join(SITE, '..'));
const REF = process.env.DOCS_REF ?? 'develop';
const REPOSITORY = 'https://github.com/devgyurak/asyncopation';
const PYPI = 'https://pypi.org/project/django-asyncopation';
const LANGUAGES = { en: '', es: '-ES', ko: '-KO', pt: '-PT' };
/** The names of the languages in Starlight. */
const LOCALES = { en: 'en', es: 'es', ko: 'ko', pt: 'pt-BR' };
const ASIDES = { NOTE: 'note', TIP: 'tip', IMPORTANT: 'caution', WARNING: 'caution', CAUTION: 'danger' };

const problems = [];

const PAGES = join(SITE, 'src/content/docs');
const GENERATED = join(SITE, 'src/generated');
const PUBLIC = join(SITE, 'public');
const INTERFACE = join(SITE, 'src/content/i18n');

const read = (path) => readFileSync(join(ROOT, path), 'utf8');
const parse = (text) => fromMarkdown(text, { extensions: [gfm()], mdastExtensions: [gfmFromMarkdown()] });

function write(path, text) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, text);
}

// -- the texts of the site itself -------------------------------------------------------------------------------

/** website/texts/site.md and its translations: language -> part (`landing`, `menu`, `search`, `box`, `starlight`) -> name -> text. */
const TEXTS = {};
for (const [language, suffix] of Object.entries(LANGUAGES)) {
  const parts = { landing: {}, menu: {}, search: {}, box: {}, starlight: {} };
  for (const [, part, name, text] of readFileSync(join(SITE, `texts/site${suffix}.md`), 'utf8').matchAll(/^- `([a-z]+)\.([^`]+)`: (.+)$/gm)) {
    parts[part][name] = text;
  }
  TEXTS[language] = parts;
  const names = (all) => Object.values(all).map((part) => Object.keys(part).join()).join('|');
  if (names(parts) !== names(TEXTS.en)) problems.push(`website/texts/site${suffix}.md does not have the names of site.md, in the same order`);
}

// -- the documents that become pages ---------------------------------------------------------------------------

const guides = readdirSync(join(ROOT, 'docs/guide'))
  .filter((name) => /^[a-z-]+\.md$/.test(name))
  .map((name) => name.slice(0, -3));

const prefix = (language) => (language === 'en' ? '/' : `/${language}/`);

/** The anchors that GitHub gives to the headings of a document. */
function anchorsOf(path) {
  const slugger = new GithubSlugger();
  const anchors = new Set();
  visit(parse(read(path)), 'heading', (node) => void anchors.add(slugger.slug(toString(node))));
  return anchors;
}

/** Address -> the inline code of the page: scripts/check-site.mjs looks for it, character by character. */
const code = {};
const codeOf = (text) => {
  const values = new Set();
  visit(parse(text), 'inlineCode', ({ value }) => void values.add(value));
  return [...values];
};

/** Repository path of every guide -> its address and the anchors it has. */
const pages = new Map();
for (const name of guides) {
  for (const [language, suffix] of Object.entries(LANGUAGES)) {
    const path = `docs/guide/${name}${suffix}.md`;
    if (!existsSync(join(ROOT, path))) continue;
    pages.set(path, { url: `${prefix(language)}${name}/`, anchors: anchorsOf(path) });
    code[`${prefix(language)}${name}/`] = codeOf(read(path));
  }
}

// -- links -----------------------------------------------------------------------------------------------------

/** The address on the site, or on GitHub, of a link in the document `source`. */
function target(url, source) {
  if (/^[a-z][a-z+.-]*:/i.test(url)) return url;
  const [file, anchor] = url.split('#');
  const path = file ? posix.normalize(posix.join(posix.dirname(source), file)) : source;
  const page = pages.get(path);
  const hash = anchor ? `#${anchor}` : '';
  if (page) {
    if (anchor && !page.anchors.has(decodeURIComponent(anchor))) problems.push(`${source}: no heading for ${url}`);
    return file ? `${page.url}${hash}` : hash;
  }
  if (!existsSync(join(ROOT, path))) problems.push(`${source}: no file for ${url}`);
  else if (anchor && path.endsWith('.md') && !anchorsOf(path).has(decodeURIComponent(anchor))) problems.push(`${source}: no heading for ${url}`);
  return `${REPOSITORY}/blob/${REF}/${path}${hash}`;
}

/** `text` with the destination of every link and image replaced; everything else stays as it is written. */
function relink(text, source) {
  const document = parser({ extensions: [gfm()] }).document().write(preprocess()(text, undefined, true));
  const edits = [];
  for (const [event, { type, start, end }] of postprocess(document)) {
    if (event !== 'enter' || !/^(resource|definition)DestinationString$/.test(type)) continue;
    const written = text.slice(start.offset, end.offset);
    const url = target(decodeString(written), source);
    if (url !== decodeString(written)) edits.push([start.offset, end.offset, url]);
  }
  for (const [start, end, url] of edits.sort((a, b) => b[0] - a[0])) text = text.slice(0, start) + url + text.slice(end);
  return text;
}

/** Shell commands without the drawing of a terminal window around them. */
const shell = (text) => text.replace(/^( *```)bash$/gm, '$1bash frame="none"');

/** A file name in the first line becomes the title of a block. A block with a second file keeps both lines instead. */
const files = (text) =>
  text.replace(/^```python\n([\s\S]*?)^```$/gm, (block) => (block.match(/^# [\w./]+\.py\b.*$/gm)?.length > 1 ? block.replace('python', 'python frame="none"') : block));

/** Short code with a hyphen or a space stays on one line: `--parallel` must not become `-` and `-parallel`. */
function unbroken(text) {
  const edits = [];
  visit(parse(text), 'paragraph', (paragraph) => {
    visit(paragraph, 'inlineCode', ({ value, position }) => {
      if (value.length <= 24 && /[- ]/.test(value)) edits.push([position.start.offset, position.end.offset, value]);
    });
  });
  const escape = (value) => value.replace(/[&<>*_[\]`\\{}:]/g, (character) => `&#${character.codePointAt(0)};`);
  for (const [start, end, value] of edits.sort((a, b) => b[0] - a[0])) {
    text = `${text.slice(0, start)}<code class="unbroken">${escape(value)}</code>${text.slice(end)}`;
  }
  return text;
}

/** GitHub's alert boxes as Starlight's asides. The kinds that Starlight names otherwise have GitHub's name as the title. */
function asides(text, language) {
  for (const { type, position } of parse(text).children.reverse()) {
    const box = text.slice(position.start.offset, position.end.offset);
    const [first, kind] = box.match(/^> \[!([A-Z]+)\]\n/) ?? [];
    if (type !== 'blockquote' || !ASIDES[kind]) continue;
    const body = box.slice(first.length).replace(/^> ?/gm, '');
    const name = TEXTS[language].box[kind.toLowerCase()];
    const title = name ? `[${name}]` : '';
    text = `${text.slice(0, position.start.offset)}:::${ASIDES[kind]}${title}\n${body}\n:::${text.slice(position.end.offset)}`;
  }
  return text;
}

// -- pages -----------------------------------------------------------------------------------------------------

/** The first sentences of a release as plain text. */
function summary(tree) {
  const first = tree.children.find((node) => node.type === 'paragraph');
  const sentences = (first ? toString(first).replace(/\s+/g, ' ') : '').split(/(?<=[.!?]) /);
  let text = sentences.shift();
  for (const sentence of sentences) {
    if (text.length + sentence.length >= 160) break;
    text += ` ${sentence}`;
  }
  return text.length <= 160 ? text : `${text.slice(0, text.lastIndexOf(' ', 157))}…`;
}

/** A page of Starlight. JSON is valid YAML, so the values need no escaping of their own. */
function page(data, body) {
  const fields = Object.entries(data).filter(([, value]) => value !== undefined);
  return `---\n${fields.map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join('\n')}\n---\n\n${body.trim()}\n`;
}

function writeGuides() {
  for (const name of guides) {
    for (const [language, suffix] of Object.entries(LANGUAGES)) {
      const path = `docs/guide/${name}${suffix}.md`;
      if (!pages.has(path)) continue;
      const text = read(path).replace(/^<!-- i18n:.*-->\n/, '');
      const [heading, title] = text.match(/^# (.+)\n/) ?? [];
      if (!title) throw new Error(`${path} does not start with a heading`);
      const body = text.slice(heading.length);
      const description = TEXTS[language].search[name];
      if (!description) problems.push(`website/texts/site${suffix}.md has no description \`search.${name}\` for ${path}`);
      const data = {
        title: title.replaceAll('`', ''),
        description,
        editUrl: `${REPOSITORY}/edit/develop/${path}`,
      };
      write(join(PAGES, language === 'en' ? '' : language, `${name}.md`), page(data, shell(files(asides(unbroken(relink(body, path)), language)))));
    }
  }
}

/** The sections of the CHANGELOG below `## [X.Y.Z] - date`, with every heading one level higher. */
function sections() {
  const text = read('CHANGELOG.md');
  const headings = parse(text).children.filter((node) => node.type === 'heading');
  const versions = headings.filter(({ depth }) => depth === 2);
  return versions.map(({ position }, index) => {
    const start = position.end.offset;
    const end = versions[index + 1]?.position.start.offset ?? text.length;
    let body = text.slice(start, end);
    for (const { depth, position: at } of headings.toReversed()) {
      const offset = at.start.offset - start;
      if (depth > 2 && offset >= 0 && offset < body.length) body = body.slice(0, offset) + body.slice(offset + 1);
    }
    return { heading: text.slice(position.start.offset, start), body };
  });
}

/** Text that is no Markdown, for an element in a page. */
const plain = (text) => text.replace(/[&<>]/g, (character) => `&#${character.codePointAt(0)};`);

function writeReleases() {
  const releases = [];
  for (const { heading, body } of sections()) {
    const [, version, candidate, date] = heading.match(/^## \[(\d+\.\d+\.\d+)((?:a|b|rc)\d+)?\] - (\d{4}-\d{2}-\d{2})$/) ?? [];
    if (!version && heading !== '## [Unreleased]') problems.push(`CHANGELOG.md: "${heading}" is not "## [X.Y.Z] - YYYY-MM-DD"`);
    // The site shows final versions only, as website.yml publishes them.
    if (!version || candidate) continue;
    const links = `${date} · [GitHub](${REPOSITORY}/releases/tag/v${version}) · [PyPI](${PYPI}/${version}/)`;
    const description = summary(parse(body));
    const data = { title: version, description, slug: `releases/${version}`, editUrl: false };
    write(join(PAGES, 'releases', `${version}.md`), page(data, `${links}\n\n${shell(files(asides(unbroken(relink(body, 'CHANGELOG.md')), 'en')))}`));
    code[`/releases/${version}/`] = codeOf(body);
    releases.push({ version, date, description });
  }
  if (/^v\d/.test(REF) && !releases.some(({ version }) => `v${version}` === REF)) problems.push(`CHANGELOG.md has no section of ${REF}`);
  for (const [language, { landing, search }] of Object.entries(TEXTS)) {
    const list = releases.map(({ version, date, description }) => `## [${version}](${prefix(language)}releases/${version}/)\n\n${date}\n\n<p lang="en">${plain(description)}</p>`);
    const data = { title: landing.releases, description: search.releases, editUrl: false };
    write(join(PAGES, language === 'en' ? '' : language, 'releases/index.md'), page(data, list.join('\n\n')));
  }
  return releases;
}

// -- the landing page, from the README of each language ----------------------------------------------------------

const html = (text, source) =>
  micromark(relink(text, source), { extensions: [gfm()], htmlExtensions: [gfmHtml()] }).replace(/^<p>|<\/p>$/g, '');

const cells = (row) => row.children.map((cell) => toString(cell).trim());

/** `7,906 / 11 ms` -> 7906 and 11. */
function measured(text) {
  const match = text.match(/^([\d,]+) \/ (\d+) ms$/);
  return match && { rate: Number(match[1].replaceAll(',', '')), p95: Number(match[2]) };
}

function benchmark(table) {
  const [head, ...rows] = table.children.map(cells);
  const [database, ...configs] = head;
  const scenarios = [];
  const resources = [];
  for (const [name, ...values] of rows) {
    const results = values.map(measured);
    if (results.every(Boolean)) scenarios.push({ name, results });
    else resources.push({ name, values });
  }
  return { database, configs, scenarios, resources };
}

/** What the landing page shows, by section of the README. The sections have the same order in every language. */
function landing(language, suffix) {
  const source = `README${suffix}.md`;
  const text = read(source);
  const tree = parse(text);
  const slice = (node) => text.slice(node.position.start.offset, node.position.end.offset);
  const starts = tree.children.flatMap((node, index) => (node.type === 'heading' && node.depth === 2 ? [index] : []));
  const intro = tree.children.slice(0, starts[0]);
  const section = (index) => tree.children.slice(starts[index] + 1, starts[index + 1]);
  const [highlights, , guide, benchmarks] = [0, 1, 2, 3].map(section);
  const find = (nodes, type) => nodes.filter((node) => node.type === type);

  const tagline = find(intro, 'paragraph').find((node) => node.children[0].type === 'strong' && node.children.length === 1);
  const status = slice(find(intro, 'blockquote')[0]).split('\n').slice(1).map((line) => line.replace(/^> ?/, '')).join('\n');

  // The badges under the title: python-3.12%2B and django-6.1.
  const needs = ['python', 'django'].map((name) => decodeURIComponent(text.match(new RegExp(`badge/${name}-([^-]+)-`))[1]));

  const data = {
    needs: { python: needs[0], django: needs[1] },
    tagline: toString(tagline),
    status: html(status, source),
    highlights: find(highlights, 'list')[0].children.map((item) => {
      const [, title, rest] = slice(item).match(/^- \*\*(.+?)\.\*\* ([\s\S]+)$/);
      return { title, text: html(rest, source) };
    }),
    guide: find(guide, 'table')[0].children.slice(1).map((row) => {
      const [name, about] = row.children;
      const link = name.children[0];
      return { title: toString(link), url: target(link.url, source), about: html(slice(about).replace(/^\|\s*|\s*\|?$/g, ''), source) };
    }),
    benchmarks: {
      title: toString(tree.children[starts[3]]),
      method: html(slice(find(benchmarks, 'paragraph')[0]), source).replace(/:$/, '.'),
      databases: find(benchmarks, 'table').map(benchmark),
      notes: find(benchmarks, 'list')[0].children.map((item) => html(slice(item).slice(2), source)),
    },
  };
  const { databases } = data.benchmarks;
  const complete = databases.length === 2 && databases.every(({ scenarios, resources }) => scenarios.length === 4 && resources.length === 2);
  if (!complete || data.highlights.length !== 5 || data.guide.length !== guides.length) {
    throw new Error(`${source} no longer has the form that the landing page reads: change scripts/content.mjs with it`);
  }
  write(join(GENERATED, `landing/${language}.json`), JSON.stringify(data, null, 2));

  const folder = language === 'en' ? '' : language;
  const { home, 'home.title': title } = TEXTS[language].search;
  const body = { title: data.tagline, description: home, head: [{ tag: 'title', content: title }], template: 'splash', hero: {}, editUrl: false };
  write(join(PAGES, folder, 'index.md'), page(body, ''));
}

// -- branding --------------------------------------------------------------------------------------------------

function copyBranding() {
  cpSync(join(SITE, '../branding/icons'), PUBLIC, { recursive: true });
  for (const language of Object.keys(LANGUAGES)) {
    const name = language === 'en' ? 'share.png' : `share-${language}.png`;
    cpSync(join(SITE, 'assets', name), join(PUBLIC, name));
  }
  for (const name of ['asyncopation-horizontal-color', 'asyncopation-horizontal-on-dark']) {
    cpSync(join(SITE, `../branding/logo/${name}.svg`), join(GENERATED, `brand/${name}.svg`));
  }
}

// -- for the server, crawlers and coding agents -----------------------------------------------------------------------------

function writeIndexes() {
  const { site } = JSON.parse(readFileSync(join(SITE, 'scripts/site-address.json'), 'utf8'));
  // The names of these files change with their content.
  write(join(PUBLIC, '_headers'), '/_astro/*\n  Cache-Control: public, max-age=31536000, immutable\n\n/*\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: strict-origin-when-cross-origin\n  X-Frame-Options: DENY\n');
  write(join(PUBLIC, 'robots.txt'), `User-agent: *\nAllow: /\n\nSitemap: ${site}/sitemap-index.xml\n`);
  // https://llmstxt.org: the guide as Markdown, straight from the repository.
  const raw = `https://raw.githubusercontent.com/devgyurak/asyncopation/${REF}`;
  const { search } = TEXTS.en;
  const { guide } = JSON.parse(readFileSync(join(GENERATED, 'landing/en.json'), 'utf8'));
  const list = guide.map(({ title, url }) => `- [${title}](${raw}/docs/guide${url.slice(0, -1)}.md): ${search[url.slice(1, -1)]}`);
  write(join(PUBLIC, 'llms.txt'), `# Asyncopation\n\n> ${search.home}\n\nPython package \`django-asyncopation\`, imported as \`asyncopation\`. Website: ${site}/\n\n## Guide\n\n${list.join('\n')}\n\n## Optional\n\n- [Release notes](${raw}/CHANGELOG.md): ${search.releases}\n`);
}

for (const folder of [PAGES, GENERATED, PUBLIC, INTERFACE]) rmSync(folder, { recursive: true, force: true });
writeGuides();
const releases = writeReleases();
for (const [language, suffix] of Object.entries(LANGUAGES)) landing(language, suffix);
copyBranding();
writeIndexes();
for (const [language, { starlight }] of Object.entries(TEXTS)) write(join(INTERFACE, `${LOCALES[language]}.json`), JSON.stringify(starlight, null, 2));
write(join(GENERATED, 'texts.json'), JSON.stringify(TEXTS, null, 2));
write(join(GENERATED, 'code.json'), JSON.stringify(code, null, 2));
write(join(GENERATED, 'site.json'), JSON.stringify({ ref: REF, repository: REPOSITORY, pypi: PYPI, guides, releases }, null, 2));

if (problems.length) {
  console.error(problems.join('\n'));
  process.exit(1);
}
console.log(`${pages.size} guide pages, ${releases.length} releases, links of the repository to ${REF}`);
