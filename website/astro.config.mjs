import { readFileSync } from 'node:fs';
import { satteri } from '@astrojs/markdown-satteri';
import sitemap from '@astrojs/sitemap';
import starlight from '@astrojs/starlight';
import { defineConfig } from 'astro/config';

// Written by `npm run content`, which `npm run dev` and `npm run build` run first.
const site = JSON.parse(readFileSync(new URL('./src/generated/site.json', import.meta.url), 'utf8'));

const { site: address } = JSON.parse(readFileSync(new URL('./scripts/site-address.json', import.meta.url), 'utf8'));

const texts = JSON.parse(readFileSync(new URL('./src/generated/texts.json', import.meta.url), 'utf8'));

const label = (part, name) => ({
  label: texts.en[part][name],
  translations: { es: texts.es[part][name], ko: texts.ko[part][name], 'pt-BR': texts.pt[part][name] },
});

const MENU = {
  start: ['setup', 'migration'],
  orm: ['reading', 'relations', 'writing', 'transactions'],
  apis: ['sessions', 'authentication', 'api-frameworks'],
  databases: ['mysql', 'oracle', 'proxies'],
  operations: ['testing', 'observing'],
  reference: ['reference'],
};

const missing = site.guides.filter((name) => !Object.values(MENU).flat().includes(name));
if (missing.length) throw new Error(`not in the menu of astro.config.mjs: ${missing.join(', ')}`);

// The documents can be those of an older release, which has fewer guides.
const sidebar = Object.entries(MENU).map(([name, guides]) => ({
  ...label('menu', name),
  items: guides.filter((guide) => site.guides.includes(guide)),
}));
sidebar.at(-1).items.push({ slug: 'releases', ...label('landing', 'releases') });

export default defineConfig({
  site: address,
  trailingSlash: 'always',
  // The text as it is written: with typographic dashes and quotes, `--parallel` in our own <code> became `–parallel`.
  markdown: { processor: satteri({ features: { smartPunctuation: false } }) },
  integrations: [
    // As Starlight adds it, but without the release notes, which are English, at the addresses of other languages.
    sitemap({
      i18n: { defaultLocale: 'root', locales: { root: 'en', es: 'es', ko: 'ko', pt: 'pt-BR' } },
      filter: (page) => !/\/(es|ko|pt)\/releases\/\d/.test(page),
    }),
    starlight({
      title: 'Asyncopation',
      description: 'Truly asynchronous execution for the Django ORM',
      logo: {
        light: './src/generated/brand/asyncopation-horizontal-color.svg',
        dark: './src/generated/brand/asyncopation-horizontal-on-dark.svg',
        replacesTitle: true,
      },
      favicon: '/favicon.svg',
      defaultLocale: 'root',
      locales: {
        root: { label: 'English', lang: 'en' },
        es: { label: 'Español', lang: 'es' },
        ko: { label: '한국어', lang: 'ko' },
        pt: { label: 'Português', lang: 'pt-BR' },
      },
      social: [{ icon: 'github', label: 'GitHub', href: site.repository }],
      routeMiddleware: './src/route.ts',
      customCss: [
        '@fontsource-variable/ibm-plex-sans/wght.css',
        '@fontsource/ibm-plex-mono/latin-400.css',
        '@fontsource/ibm-plex-mono/latin-600.css',
        './src/styles/theme.css',
      ],
      components: {
        Head: './src/components/Head.astro',
        Header: './src/components/Header.astro',
        Hero: './src/components/Hero.astro',
        Footer: './src/components/Footer.astro',
        LanguageSelect: './src/components/LanguageSelect.astro',
        ThemeProvider: './src/components/ThemeProvider.astro',
        ThemeSelect: './src/components/ThemeSelect.astro',
      },
      expressiveCode: {
        // Python in colours of its own. Neither theme has a green close to the green of Asyncopation.
        themes: ['github-dark-default', 'github-light-default'],
        useStarlightUiThemeColors: true,
        styleOverrides: { borderRadius: '4px', codeBackground: 'var(--surface)', codeFontSize: '0.84375rem', frames: { shadowColor: 'transparent', editorActiveTabIndicatorTopColor: 'var(--sl-color-gray-4)' } },
      },
      sidebar,
    }),
  ],
});
