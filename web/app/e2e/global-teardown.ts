import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import type { Finding } from './detector';

interface Entry {
  page: string;
  locale: string;
  width: number;
  screenshot: string;
  overflow: boolean;
  findings: Finding[];
}

/** Aggregate the per-test findings into screens/report.json + a readable summary (runs once). */
export default async function globalTeardown(): Promise<void> {
  const dir = path.join('test-results', 'findings');
  let files: string[];
  try {
    files = (await readdir(dir)).filter((f) => f.endsWith('.json')).sort();
  } catch {
    files = [];
  }
  const entries: Entry[] = [];
  for (const f of files) {
    entries.push(JSON.parse(await readFile(path.join(dir, f), 'utf8')) as Entry);
  }
  const tag = (f: Finding, e: Entry) => ({ ...f, page: e.page, locale: e.locale, width: e.width });
  const failing = entries.flatMap((e) => e.findings.filter((f) => f.kind !== 'possible-hardcoded').map((f) => tag(f, e)));
  const reportOnly = entries.flatMap((e) => e.findings.filter((f) => f.kind === 'possible-hardcoded').map((f) => tag(f, e)));
  const summary = {
    screenshots: entries.length,
    failingFindings: failing.length,
    reportOnlyFindings: reportOnly.length,
    failing,
    reportOnly,
    entries,
  };
  await mkdir(path.join('screens'), { recursive: true });
  await writeFile(path.join('screens', 'report.json'), JSON.stringify(summary, null, 2) + '\n', 'utf8');
  const lines = [
    `screens: ${entries.length} screenshots`,
    `failing findings (overflow / clipped / raw-key): ${failing.length}`,
    `report-only (possible hard-coded text in en-XA, may be fixture data): ${reportOnly.length}`,
  ];
  await writeFile(path.join('screens', 'summary.txt'), lines.join('\n') + '\n', 'utf8');
  console.log('\n' + lines.join('\n'));
}
