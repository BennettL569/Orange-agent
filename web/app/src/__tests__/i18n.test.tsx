import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { catalogs, mergeCatalogs, messagesFor, normalizeLocale } from '../i18n/catalogs';
import { I18nProvider } from '../i18n/I18nProvider';
import { humanizeKey, useT } from '../i18n/useT';

function Probe({ ids }: { ids: (string | string[])[] }) {
  const { label } = useT();
  return (
    <ul>
      {ids.map((id) => (
        <li key={String(id)}>{label(id)}</li>
      ))}
    </ul>
  );
}

describe('i18n catalogs', () => {
  it('merges <ns>.json and <ns>.<part>.json files per locale and drops keys outside the namespace', () => {
    const merged = mergeCatalogs({
      '/content/locales/en/errors.json': { 'errors.conflict': 'Conflict' },
      '/content/locales/en/errors.points.json': { 'errors.point.invalid_transition': 'Invalid', 'points.oops': 'wrong ns' },
      '/content/locales/zh-CN/errors.json': { 'errors.conflict': '冲突' },
    });
    expect(merged.en).toEqual({ 'errors.conflict': 'Conflict', 'errors.point.invalid_transition': 'Invalid' });
    expect(merged['zh-CN']).toEqual({ 'errors.conflict': '冲突' });
  });

  it('loads the shared content/locales catalogs at build time', () => {
    expect(catalogs.en?.['common.app_name']).toBe('Orange');
    expect(catalogs.en?.['web.nav.points']).toBe('Research points');
    expect(catalogs['zh-CN']?.['web.nav.points']).toBe('研究点');
  });

  it('falls back to English for keys missing in zh-CN', () => {
    const zh = messagesFor('zh-CN');
    expect(zh['web.nav.points']).toBe('研究点');
    // every English key is present in the merged zh-CN messages
    for (const key of Object.keys(catalogs.en ?? {})) expect(zh[key]).toBeDefined();
  });

  it('normalizes browser locales', () => {
    expect(normalizeLocale('zh')).toBe('zh-CN');
    expect(normalizeLocale('zh_TW')).toBe('zh-CN');
    expect(normalizeLocale('en-GB')).toBe('en');
    expect(normalizeLocale('fr-FR')).toBe('en');
    expect(normalizeLocale(undefined)).toBe('en');
  });

  it('humanizes missing domain keys', () => {
    expect(humanizeKey('points.status.below_bar')).toBe('Below bar');
    expect(humanizeKey('models.role.novelty_critic.name')).toBe('Novelty critic');
    expect(humanizeKey('points.dimension.N')).toBe('N');
  });

  it('label() uses the message when present, the first existing fallback key, else a humanized key', () => {
    render(
      <I18nProvider initialLocale="en">
        <Probe ids={['web.nav.inbox', 'points.status.does_not_exist_yet', ['jobs.state.zzz_missing', 'web.jobs.state.running']]} />
      </I18nProvider>,
    );
    expect(screen.getByText('Inbox')).toBeTruthy();
    expect(screen.getByText('Does not exist yet')).toBeTruthy();
    expect(screen.getByText('Running')).toBeTruthy();
  });

  it('every static web.* key used in the source exists in en and zh-CN', () => {
    const sources = import.meta.glob<string>(['../**/*.{ts,tsx}', '!../**/*.test.{ts,tsx}'], {
      query: '?raw',
      import: 'default',
      eager: true,
    });
    const used = new Set<string>();
    for (const text of Object.values(sources)) {
      for (const m of text.matchAll(/'(web\.[a-z0-9_.]+[a-z0-9_])'/g)) used.add(m[1]!);
    }
    expect(used.size).toBeGreaterThan(100);
    const missing = [...used].filter((k) => !(k in (catalogs.en ?? {})) || !(k in (catalogs['zh-CN'] ?? {})));
    expect(missing).toEqual([]);
  });
});
