import { expect, test, type Page } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { detectLayoutIssues, type DetectResult } from './detector';

/**
 * Every top-level route (routes.tsx) with mock data, in the pseudo-locale `en-XA` and `zh-CN`, at
 * two viewports. Screenshots go to `screens/<locale>/<width>/<page>.png`; findings to
 * `screens/report.json`. The test fails on horizontal overflow, clipped UI text or raw message keys.
 */

// The mock workspace id (mocks/fixtures.ts WS_ID); the mock backend needs no auth code (session=true).
const WS = '6f1c2a4e-3b7d-4c1a-9e2f-0a8b7c6d5e4f';

interface PageDef {
  name: string;
  path: string;
}

const PAGES: PageDef[] = [
  { name: 'workspaces', path: '/' },
  { name: 'overview', path: `/w/${WS}` },
  { name: 'points', path: `/w/${WS}/points` },
  { name: 'point-detail', path: `/w/${WS}/points/P0001` },
  { name: 'explore', path: `/w/${WS}/explore` },
  { name: 'explore-job', path: `/w/${WS}/explore/J0003` },
  { name: 'direction', path: `/w/${WS}/direction` },
  { name: 'inbox', path: `/w/${WS}/inbox` },
  { name: 'chat', path: `/w/${WS}/chat` },
  { name: 'papers', path: `/w/${WS}/papers` },
  { name: 'paper-detail', path: `/w/${WS}/papers/W0001` },
  { name: 'references', path: `/w/${WS}/references` },
  { name: 'results', path: `/w/${WS}/results` },
  { name: 'runs', path: `/w/${WS}/runs` },
  { name: 'run-detail', path: `/w/${WS}/runs/R0003` },
  { name: 'history', path: `/w/${WS}/history` },
  { name: 'settings', path: `/w/${WS}/settings` },
];

const LOCALES = ['en-XA', 'zh-CN'] as const;
const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
];

const NAMESPACES = [
  'web', 'common', 'points', 'papers', 'errors', 'venues', 'literature', 'models', 'questions',
  'explore', 'jobs', 'workspace', 'cli', 'results', 'references', 'chat', 'privacy', 'components',
  'compute', 'data', 'kb', 'skills', 'updates', 'budget', 'capabilities', 'repro', 'server', 'evals',
];

/** Per-test findings are written here; the global teardown aggregates them into screens/report.json. */
const FINDINGS_DIR = path.join('test-results', 'findings');

/** Wait until the page's main content is rendered (no Loading spinners), then let layout settle. */
async function settle(page: Page): Promise<void> {
  await page.waitForSelector('#main', { timeout: 30000 });
  await page
    .waitForFunction(() => document.querySelectorAll('.animate-spin').length === 0, null, { timeout: 20000 })
    .catch(() => {});
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(400);
}

for (const locale of LOCALES) {
  for (const { width, height } of VIEWPORTS) {
    for (const { name, path: route } of PAGES) {
      test(`${name} · ${locale} · ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await page.addInitScript((loc) => localStorage.setItem('orange.locale', loc), locale);
        await page.goto(route, { waitUntil: 'load' });
        await settle(page);

        // Guard against a reused dev server started without VITE_ORANGE_PSEUDO=1: the locale must
        // actually be applied (I18nProvider sets <html lang>), and en-XA must really be pseudo text.
        const lang = await page.evaluate(() => document.documentElement.lang);
        expect(lang, `page ${name}: <html lang> must be the requested locale`).toBe(locale);
        if (locale === 'en-XA') {
          const hasPseudo = await page.evaluate(() => document.body.innerText.includes('⟦'));
          expect(hasPseudo, `page ${name}: en-XA must render pseudo-localized text (⟦…⟧)`).toBe(true);
        }

        const rel = path.join('screens', locale, String(width), `${name}.png`);
        await page.screenshot({ path: rel, fullPage: true });

        const result: DetectResult = await page.evaluate(detectLayoutIssues, {
          badgeSelector: '.badge',
          namespaces: NAMESPACES,
          pseudo: locale === 'en-XA',
        });
        await mkdir(FINDINGS_DIR, { recursive: true });
        await writeFile(
          path.join(FINDINGS_DIR, `${locale}-${width}-${name}.json`),
          JSON.stringify({ page: name, locale, width, screenshot: rel, overflow: result.overflow, findings: result.findings }),
          'utf8',
        );

        const failing = result.findings.filter((f) => f.kind !== 'possible-hardcoded');
        const detail = failing.map((f) => `  [${f.kind}] ${f.where}: ${f.text}`).join('\n');
        expect(failing, `layout issues on ${name} (${locale}, ${width}px):\n${detail}`).toHaveLength(0);
      });
    }
  }
}
