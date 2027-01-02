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
  { name: 'rate', path: `/w/${WS}/points/rate` },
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

/**
 * Relay settings screens:
 * 1. Add relay dialog (`settings-relay-add`)
 * 2. Settings with two relays, one with an unknown-price model and its model list open (`settings-relays`)
 * 3. Delete relay dialog naming affected roles (`settings-relay-delete`)
 * Checked across en-XA & zh-CN at desktop widths, plus zh-CN at 390px mobile and dark mode.
 */
const SCENARIOS: readonly {
  locale: 'en-XA' | 'zh-CN';
  width: number;
  height: number;
  theme: 'light' | 'dark';
  dir: string;
}[] = [
  { locale: 'en-XA', width: 1280, height: 800, theme: 'light', dir: path.join('screens', 'en-XA', '1280') },
  { locale: 'en-XA', width: 1024, height: 768, theme: 'light', dir: path.join('screens', 'en-XA', '1024') },
  { locale: 'zh-CN', width: 1280, height: 800, theme: 'light', dir: path.join('screens', 'zh-CN', '1280') },
  { locale: 'zh-CN', width: 1024, height: 768, theme: 'light', dir: path.join('screens', 'zh-CN', '1024') },
  { locale: 'zh-CN', width: 390, height: 844, theme: 'light', dir: path.join('screens', 'zh-CN', '390') },
  { locale: 'zh-CN', width: 1280, height: 800, theme: 'dark', dir: path.join('screens', 'zh-CN-dark', '1280') },
  { locale: 'zh-CN', width: 390, height: 844, theme: 'dark', dir: path.join('screens', 'zh-CN-dark', '390') },
];

async function checkAndRecord(
  page: Page,
  meta: { name: string; locale: string; width: number; rel: string; pseudo: boolean },
): Promise<void> {
  const result: DetectResult = await page.evaluate(detectLayoutIssues, {
    badgeSelector: '.badge',
    namespaces: NAMESPACES,
    pseudo: meta.pseudo,
  });
  await mkdir(FINDINGS_DIR, { recursive: true });
  await writeFile(
    path.join(FINDINGS_DIR, `${meta.locale}-${meta.width}-${meta.name}.json`),
    JSON.stringify({
      page: meta.name,
      locale: meta.locale,
      width: meta.width,
      screenshot: meta.rel,
      overflow: result.overflow,
      findings: result.findings,
    }),
    'utf8',
  );
  const failing = result.findings.filter((f) => f.kind !== 'possible-hardcoded');
  const detail = failing.map((f) => `  [${f.kind}] ${f.where}: ${f.text}`).join('\n');
  expect(failing, `layout issues on ${meta.name} (${meta.locale}, ${meta.width}px):\n${detail}`).toHaveLength(0);
}

for (const sc of SCENARIOS) {
  test(`settings-relays · ${sc.locale} · ${sc.theme} · ${sc.width}`, async ({ page }) => {
    await page.setViewportSize({ width: sc.width, height: sc.height });
    await page.addInitScript(
      ({ loc, th }) => {
        localStorage.setItem('orange.locale', loc);
        localStorage.setItem('orange.theme', th);
      },
      { loc: sc.locale, th: sc.theme },
    );
    await page.goto(`/w/${WS}/settings`, { waitUntil: 'load' });
    await settle(page);

    const localeTag = sc.theme === 'dark' ? `${sc.locale}-dark` : sc.locale;
    await mkdir(sc.dir, { recursive: true });

    // 1. Add relay dialog
    await page.getByTestId('add-relay-btn').click();
    await page.waitForSelector('[role="dialog"]');
    await page.waitForTimeout(200);
    const addPath = path.join(sc.dir, 'settings-relay-add.png');
    await page.screenshot({ path: addPath, fullPage: false });
    await checkAndRecord(page, {
      name: 'settings-relay-add',
      locale: localeTag,
      width: sc.width,
      rel: addPath,
      pseudo: sc.locale === 'en-XA',
    });

    // Add first relay (Chinese name → id derived from host `alpha-relay`, multiplier 0.14).
    const name1 = sc.locale === 'zh-CN' ? '主力中转站' : 'Alpha Relay';
    const id1 = sc.locale === 'zh-CN' ? 'alpha-relay' : 'alpha-relay';
    await page.locator('#pv-label').fill(name1);
    await page.locator('#pv-url').fill('https://api.alpha-relay.example/v1');
    await page.locator('#pv-key').fill('sk-demo-alpha');
    await page.locator('#pv-multiplier').fill('0.14');
    await page.locator('button[type="submit"][form="add-provider"]').click();
    await page.waitForSelector(`[data-testid="provider-${id1}"]`);
    // Wait for automatic connection test to finish & populate discovered models.
    await page.waitForTimeout(450);

    // Add second relay (free multiplier 0).
    const name2 = sc.locale === 'zh-CN' ? '备用中转' : 'Beta Relay';
    const id2 = sc.locale === 'zh-CN' ? 'beta-relay' : 'beta-relay';
    await page.getByTestId('add-relay-btn').click();
    await page.waitForSelector('[role="dialog"]');
    await page.locator('#pv-label').fill(name2);
    await page.locator('#pv-url').fill('https://api.beta-relay.example/v1');
    await page.locator('#pv-key').fill('sk-demo-beta');
    await page.locator('#pv-multiplier').fill('0');
    await page.locator('button[type="submit"][form="add-provider"]').click();
    await page.waitForSelector(`[data-testid="provider-${id2}"]`);
    await page.waitForTimeout(450);

    // Route Reviewer to the unknown-price model so the delete dialog lists an active role too.
    await page.locator('#route-reviewer').selectOption(`${id1}:custom-foo-1`);
    await page.waitForSelector('[data-testid="route-warnings-reviewer"]');

    // Expand Relay 1's Models & prices list (shows scaled price + unknown-price warning).
    await page.getByTestId(`models-toggle-${id1}`).click();
    await page.waitForSelector(`[data-testid="provider-models-${id1}"]`);
    await page.waitForSelector(`[data-testid="provider-model-custom-foo-1"]`);
    // Dismiss transient toasts so they do not cover the model list in the screenshot.
    const toastClose = page.locator('[aria-live] button');
    while ((await toastClose.count()) > 0) {
      await toastClose.first().click();
    }
    await page.waitForTimeout(200);

    // 2. Settings with two relays and model list open
    const relaysPath = path.join(sc.dir, 'settings-relays.png');
    await page.locator('#settings-providers').screenshot({ path: relaysPath });
    await checkAndRecord(page, {
      name: 'settings-relays',
      locale: localeTag,
      width: sc.width,
      rel: relaysPath,
      pseudo: sc.locale === 'en-XA',
    });

    // 3. Delete relay dialog (names affected roles and warns about key deletion)
    await page.getByTestId(`delete-provider-${id1}`).click();
    await page.waitForSelector('[role="dialog"]');
    await page.waitForSelector('[data-testid="delete-provider-usage"]');
    await page.waitForTimeout(200);
    const delPath = path.join(sc.dir, 'settings-relay-delete.png');
    await page.screenshot({ path: delPath, fullPage: false });
    await checkAndRecord(page, {
      name: 'settings-relay-delete',
      locale: localeTag,
      width: sc.width,
      rel: delPath,
      pseudo: sc.locale === 'en-XA',
    });
  });
}

/**
 * The experiment plan of a point that has runs already:
 * 1. The form after an attempt to lock it (`plan-form`) 2. The dialog that locks it (`plan-lock`)
 * 3. The locked plan: table with a missing and an open number, questions, runs, evidence (`plan-results`)
 * 4. The evidence dialog with its preview, over a record that is there (`plan-evidence`)
 */
for (const sc of SCENARIOS) {
  test(`plan · ${sc.locale} · ${sc.theme} · ${sc.width}`, async ({ page }) => {
    await page.setViewportSize({ width: sc.width, height: sc.height });
    await page.addInitScript(
      ({ loc, th }) => {
        localStorage.setItem('orange.locale', loc);
        localStorage.setItem('orange.theme', th);
      },
      { loc: sc.locale, th: sc.theme },
    );
    /** Before a dialog is opened: it would lie over the messages. */
    const closeToasts = async () => {
      const close = page.locator('[aria-live] button');
      while ((await close.count()) > 0) await close.first().click();
    };
    const check = async (name: string, fullPage: boolean) => {
      // the boxes of wide tables scroll; the dialog around them must not
      const wider = await page.evaluate(() => [...document.querySelectorAll('[role="dialog"]')].filter((d) => d.scrollWidth > d.clientWidth + 1).length);
      const rel = path.join(sc.dir, `${name}.png`);
      await page.screenshot({ path: rel, fullPage });
      expect(wider, `${name} (${sc.locale}, ${sc.width}px): the dialog scrolls sideways`).toBe(0);
      await checkAndRecord(page, { name, locale: sc.theme === 'dark' ? `${sc.locale}-dark` : sc.locale, width: sc.width, rel, pseudo: sc.locale === 'en-XA' });
    };
    await page.goto(`/w/${WS}/points/P0001/plan`, { waitUntil: 'load' });
    await settle(page);

    // 1. What is missing is marked; `.btn-primary` is the button that locks.
    const form = page.getByTestId('plan-form');
    const row = (list: string, n = 0) => page.getByTestId(`plan-${list}-row`).nth(n);
    await row('metrics').locator('input').first().fill('rel_l2');
    await page.locator('#main .btn-primary').click();
    await form.locator('[aria-invalid="true"]').first().waitFor();
    await check('plan-form', true);

    await row('metrics').locator('select').selectOption('lower');
    await form.locator('button[id$="-metrics-add"]').click();
    await row('metrics', 1).locator('input').first().fill('peak_memory_of_one_training_step');
    await row('metrics', 1).locator('select').selectOption('lower');
    await row('baselines').locator('input').first().fill('DeepSupervisedFourierNeuralOperatorBaseline');
    await row('datasets').locator('input').first().fill('Plate A');
    for (const box of await form.locator('textarea:visible').all()) if (!(await box.inputValue())) await box.fill('2%');
    await page.locator('#main .btn-primary').click();

    // 2. The runs that are there already count.
    const dialog = page.getByRole('dialog');
    await dialog.getByTestId('plan-sheet').waitFor();
    await dialog.locator('input[type="radio"]').nth(1).check();
    await check('plan-lock', false);
    await dialog.locator('.btn-primary').click();

    // 3. The user says what the two runs are.
    const runs = page.getByTestId('plan-runs');
    await runs.waitFor();
    if (!(await runs.evaluate((d) => (d as HTMLDetailsElement).open))) await runs.locator('summary').click();
    await page.getByTestId('plan-run-R0002').locator('select').first().selectOption({ index: 1 });
    await page.getByTestId('plan-run-R0003').locator('select').first().selectOption({ index: 2 });
    await runs.locator('.btn-primary').click();
    await page.getByTestId('plan-numbers-open').waitFor();
    await closeToasts();

    // 4. The second record replaces the first one.
    for (const again of [false, true]) {
      await page.locator('#main .btn:not(.btn-primary)').first().click();
      await dialog.getByTestId('evidence-one').waitFor();
      await dialog.locator('select:has(option[value="rel_l2"])').selectOption('rel_l2');
      await dialog.locator('button[type="submit"]').click();
      await dialog.getByTestId('evidence-standing').waitFor();
      if (again) break;
      await dialog.locator('.btn-primary').last().click();
      await page.getByTestId('plan-evidence').waitFor();
      await closeToasts();
      await check('plan-results', true);
    }
    await dialog.getByTestId('evidence-replaces').scrollIntoViewIfNeeded();
    await check('plan-evidence', false);
  });
}

/** An address pasted as the named work, and a reason without a space: the answer, the lists and the point page at phone width. */
test('rating-long-words · zh-CN · 375', async ({ page }) => {
  const LONG = `https://example.org/papers/${'Low-Resource_Active_Learning_'.repeat(5)}.pdf`;
  await page.setViewportSize({ width: 375, height: 812 });
  await page.addInitScript(() => localStorage.setItem('orange.locale', 'zh-CN'));
  const check = async (name: string) => {
    await page.waitForTimeout(300);
    const rel = path.join('screens', 'zh-CN', '375', `${name}.png`);
    await page.screenshot({ path: rel, fullPage: true });
    await checkAndRecord(page, { name, locale: 'zh-CN', width: 375, rel, pseudo: false });
  };
  await page.goto(`/w/${WS}/points/rate`, { waitUntil: 'load' });
  await settle(page);
  await page.getByText('不值得', { exact: true }).click();
  await page.getByRole('textbox', { name: /^为什么/ }).fill('x'.repeat(300));
  await page.getByRole('textbox', { name: /^已经有人做过/ }).fill(LONG);
  await page.getByRole('button', { name: '保存并显示 Orange 的看法' }).click();
  await page.waitForSelector('[data-testid="rate-outcome"]');
  for (const list of ['my-ratings', 'reasons']) await page.getByTestId(list).locator('summary').first().click();
  await check('rate-long-words');
  const open = page.getByRole('link', { name: /^打开 P/ });
  await open.click();
  await page.waitForSelector('[data-testid="my-rating"]');
  await check('point-long-words');
});
