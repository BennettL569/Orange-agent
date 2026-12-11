import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import { parse } from '@formatjs/icu-messageformat-parser';
import { catalogs, isSupportedLocale, messagesFor, SOURCE_LOCALE } from './catalogs';
import { pseudoLocalize } from './pseudo';

/** Format `message` with `values` (English plural/select rules). */
function format(message: string, values: Record<string, string | number> = {}): string {
  const intl = createIntl({ locale: 'en', messages: { m: message }, onError: () => {} });
  return intl.formatMessage({ id: 'm' }, values);
}

describe('pseudoLocalize', () => {
  it('grows the text and wraps it', () => {
    const out = pseudoLocalize('Save changes');
    expect(out.length).toBeGreaterThan('Save changes'.length);
    expect(out.startsWith('⟦')).toBe(true);
    expect(out.endsWith('⟧')).toBe(true);
    expect(out).not.toMatch(/[A-Za-z]/); // every ASCII letter became an accented look-alike
  });

  it('leaves argument names, # and keywords untouched (argument output survives)', () => {
    const msg = 'Hello {name}, you have {n, plural, one {# item} other {# items}}';
    const values = { name: 'Ada', n: 3 };
    const en = format(msg, values);
    const pseudo = format(pseudoLocalize(msg), values);
    expect(en).toContain('Ada');
    expect(pseudo).toContain('Ada'); // the argument value is inserted verbatim, not accented
    expect(en).toContain('3');
    expect(pseudo).toContain('3'); // the plural # is substituted the same way
    expect(pseudo).not.toContain('items'); // the literal was accented
  });

  it('keeps select branches and number formats working', () => {
    const select = '{g, select, female {{name} wins} other {{name} loses}}';
    const values = { g: 'female', name: 'Ada' };
    expect(format(select, values)).toContain('Ada');
    expect(format(pseudoLocalize(select), values)).toContain('Ada');
    const num = 'Score: {n, number}';
    expect(format(pseudoLocalize(num), { n: 1234.5 })).toContain('1,234.5');
  });

  it('transforms literal text inside plural and select options', () => {
    const msg = '{n, plural, one {# single item} other {# many items}}';
    const out = pseudoLocalize(msg);
    expect(out).not.toContain('item'); // the literal words were accented
    expect(out).not.toContain('many');
    expect(out.length).toBeGreaterThan(msg.length);
    expect(() => parse(out, { ignoreTag: true })).not.toThrow();
    expect(format(out, { n: 3 })).toContain('3'); // the plural # still substitutes
    const sel = '{g, select, female {she wins} other {they lose}}';
    const selOut = pseudoLocalize(sel);
    expect(selOut).not.toContain('wins');
    expect(format(selOut, { g: 'female' })).toBeTruthy();
  });

  it('treats <placeholder> literals as text (no rich-text tags in the catalogs)', () => {
    const msg = 'Keep the cache at ~/.orange/workspaces/<id>/ for a workspace.';
    const out = pseudoLocalize(msg);
    expect(() => parse(out, { ignoreTag: true })).not.toThrow();
    expect(out.length).toBeGreaterThan(msg.length);
  });

  it('cuts long padding into word-sized runs so it wraps like text', () => {
    const msg =
      'Off by default: the endpoint times out on multi-term searches. Exact titles and keys are always looked up.';
    const out = pseudoLocalize(msg);
    expect(out.length).toBeGreaterThan(msg.length);
    expect(out).not.toMatch(/·{9}/);
    expect(out).toMatch(/·+ ·+/);
  });

  it('every English message pseudo-localizes and still parses', () => {
    const en = catalogs[SOURCE_LOCALE] ?? {};
    const keys = Object.keys(en);
    expect(keys.length).toBeGreaterThan(100);
    for (const key of keys) {
      // the source itself must parse: pseudoLocalize silently returns its input on a parse failure,
      // so without this the test could not catch a message that never gets pseudo-localized
      expect(() => parse(en[key]!, { ignoreTag: true }), `source key ${key}`).not.toThrow();
      const pseudo = pseudoLocalize(en[key]!);
      expect(() => parse(pseudo, { ignoreTag: true }), `key ${key}`).not.toThrow();
    }
  });

  it('a message without letters is unchanged', () => {
    expect(pseudoLocalize('{x} / {y}')).toBe('{x} / {y}');
    expect(pseudoLocalize('123')).toBe('123');
  });
});

describe('en-XA gating', () => {
  it('is rejected without the VITE_ORANGE_PSEUDO flag', () => {
    // vitest runs without VITE_ORANGE_PSEUDO, so the pseudo-locale must not be supported
    expect(isSupportedLocale('en-XA')).toBe(false);
    expect(isSupportedLocale('en')).toBe(true);
    expect(isSupportedLocale('zh-CN')).toBe(true);
    // messagesFor falls back to the source rather than pseudo-localizing
    expect(messagesFor('en-XA')).toEqual(messagesFor('en'));
  });
});
