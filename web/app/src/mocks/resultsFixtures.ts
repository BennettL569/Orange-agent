/**
 * Fixtures of the "Data & figures" page: datasets + data manifest, figures with provenance (an
 * Orange chart, an imported plot without provenance, an author's illustration) and a ledger table.
 */
import type { DataManifestStatus, Dataset, FigureInfo, TableInfo } from '@orange/sdk';

const SHA = (c: string) => c.repeat(64).slice(0, 64);

export const datasets: Dataset[] = [
  {
    id: 'D0001',
    name: 'Elasticity benchmark',
    slug: 'elasticity-benchmark',
    kind: 'raw',
    path: 'data/raw/elasticity-benchmark',
    source: 'https://zenodo.org/records/1234567',
    license: 'CC-BY-4.0',
    license_known: true,
    version: 'v2',
    description: '2-D linear elasticity fields on 1 000 random microstructures.',
    citation: 'li2021elasticity',
    files: 12,
    bytes: 734_003_200,
    sha256: SHA('a1'),
    imported: true,
    original_name: 'elasticity',
    created_at: '2026-11-24T09:00:00Z',
    updated_at: '2026-11-24T09:00:00Z',
    revision: 1,
    status: 'ok',
    files_now: 12,
    bytes_now: 734_003_200,
  },
  {
    id: 'D0002',
    name: 'Mesh features',
    slug: 'mesh-features',
    kind: 'processed',
    path: 'data/processed/mesh-features',
    source: '',
    license: '',
    license_known: false,
    version: '',
    description: '',
    citation: '',
    files: 3,
    bytes: 52_428_800,
    sha256: SHA('b2'),
    imported: false,
    created_at: '2026-11-25T10:00:00Z',
    updated_at: '2026-11-25T10:00:00Z',
    revision: 2,
    status: 'changed',
    files_now: 4,
    bytes_now: 60_000_000,
  },
];

export const manifest: DataManifestStatus = {
  exists: true,
  path: 'data/MANIFEST.sha256',
  sha256: SHA('c3'),
  files: 15,
  files_on_disk: 16,
  bytes_on_disk: 794_003_200,
  stale: true,
  added: ['data/processed/mesh-features/part-3.npz'],
  changed: ['data/processed/mesh-features/part-1.npz'],
  removed: [],
  counts: { added: 1, changed: 1, removed: 0 },
  links: [],
  unsafe_names: [],
  written: false,
};

/** Runs whose recorded data manifest is not the current one. */
export const runsDataDiffers = ['R0002'];

export const figures: FigureInfo[] = [
  {
    name: 'accuracy.pdf',
    path: 'results/figures/accuracy.pdf',
    kind: 'pdf',
    bytes: 14_210,
    sha256: SHA('d4'),
    status: 'ok',
    problem: null,
    provenance: {
      schema_version: 1,
      generator: 'code',
      script: 'orange:charts',
      ledger_entries: ['L0003', 'L0004'],
      runs: ['R0002'],
      sha256: SHA('d4'),
      created_at: '2026-11-27T09:30:00Z',
      tool: 'orange-chart',
    },
    runs: [{ id: 'R0002', mark: 'for_paper', citable: true, exists: true }],
    chart: { name: 'accuracy', kind: 'bar', metrics: ['rel_l2'], runs: ['R0002'], split: 'test', x: 'run', title: null, y_label: null },
    preview: true,
    script_changed: null,
  },
  {
    name: 'loss_curve.png',
    path: 'results/figures/loss_curve.png',
    kind: 'png',
    bytes: 88_120,
    sha256: SHA('e5'),
    status: 'missing',
    problem: { code: 'figure_provenance_missing', detail: null },
    provenance: null,
    runs: [],
    chart: null,
    preview: true,
    script_changed: null,
  },
  {
    name: 'pipeline.pdf',
    path: 'results/figures/pipeline.pdf',
    kind: 'pdf',
    bytes: 22_400,
    sha256: SHA('f6'),
    status: 'ok',
    problem: null,
    provenance: { schema_version: 1, generator: 'author', script: null, sha256: SHA('f6'), created_at: '2026-11-26T15:00:00Z', note: 'Method overview' },
    runs: [],
    chart: null,
    preview: false,
    script_changed: null,
  },
];

/** `chart_data` of Orange charts (`GET …/figures/{name}`). */
export const chartData: Record<string, FigureInfo['chart_data']> = {
  'accuracy.pdf': {
    data: [{ run: 'R0002', metric: 'rel_l2', split: 'test', seed: 2, value: 0.0123, entry: 'L0003' }],
    warnings: [],
  },
};

export const tables: TableInfo[] = [
  {
    name: 'main',
    path: 'results/tables/main.tex',
    bytes: 512,
    sha256: SHA('a7'),
    status: 'ok',
    provenance: {
      generator: 'code',
      script: 'orange:tables',
      ledger_entries: ['L0003', 'L0004'],
      runs: ['R0002'],
      tool: 'orange-table',
      keys: ['r0002-rel-l2', 'r0002-speedup'],
      spec: { name: 'main', metrics: ['rel_l2', 'speedup'], runs: ['R0002'] },
    },
    runs: [{ id: 'R0002', mark: 'for_paper', citable: true, exists: true }],
    csv: true,
  },
];

export const tableSources: Record<string, { tex: string; csv_text: string }> = {
  main: {
    tex: '\\begin{tabular}{lrr}\n\\toprule\nRun & rel\\_l2 & speedup \\\\\n\\midrule\nR0002 & \\ov{r0002-rel-l2} & \\ov{r0002-speedup} \\\\\n\\bottomrule\n\\end{tabular}\n',
    csv_text: 'run,rel_l2,speedup\nR0002,0.0123,412.5\n',
  },
};
