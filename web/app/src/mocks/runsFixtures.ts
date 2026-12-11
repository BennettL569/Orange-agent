/**
 * Experiments, run records, ledger entries and metric curves of the mock backend (docs/dev/COMPUTE.md).
 * Shapes follow `orange_core.experiments` (`Experiment`, `RunRecord`, `LedgerEntry`, the curves view).
 */
import type { CurveSeries, Experiment, LedgerEntry, RunCurves, RunRecord } from '@orange/sdk';
import { fakeSha } from './paperFixtures';

export const experiments: Experiment[] = [
  {
    id: 'E0001',
    slug: 'fno-surrogate',
    title: 'Fourier neural operator surrogate',
    point_id: 'P0001',
    dir: 'experiments/E0001-fno-surrogate',
    created_at: '2026-11-25T08:00:00Z',
    run_ids: ['R0001', 'R0002', 'R0003'],
    revision: 3,
    updated_seq: 30,
    runs: 3,
  },
];

const prov = (over: Partial<RunRecord['provenance']> = {}): RunRecord['provenance'] => ({
  contract_sha256: fakeSha('contract'),
  git_commit: 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678',
  git_dirty: false,
  git_dirty_sha256: null,
  config_sha256: fakeSha('config'),
  env_lock_sha256: fakeSha('envlock'),
  env_lock_path: 'env/uv.lock',
  data_manifest_sha256: fakeSha('manifest'),
  seeds: { seed: 1 },
  hardware: { hostname: 'gpu-box', os: 'Linux 6.8', arch: 'x86_64', cpu: 'EPYC 7763', cpus: 64, memory_gb: 512, gpus: [{ name: 'NVIDIA A100-SXM4-80GB', vendor: 'nvidia', memory_mb: 81920 }], driver: '550.54.15', cuda: '12.4' },
  ...over,
});

export const runRecords: Record<string, RunRecord> = {
  R0001: {
    run_id: 'R0001',
    experiment_id: 'E0001',
    point_id: 'P0001',
    origin: 'import',
    status: 'failed',
    command: ['python', 'train.py'],
    started_at: null,
    ended_at: null,
    exit_code: 1,
    cost: null,
    provenance: prov({ contract_sha256: null, git_commit: null, seeds: null }),
    backend: { id: null, kind: null, host: null },
    labels: {},
    notes: 'wrong boundary conditions',
    files: [{ path: 'metrics.jsonl', bytes: 220, sha256: fakeSha('r1-metrics') }],
    provenance_status: 'partial',
    missing_provenance: ['contract_sha256', 'git_commit', 'seeds'],
  },
  R0002: {
    run_id: 'R0002',
    experiment_id: 'E0001',
    point_id: 'P0001',
    origin: 'import',
    status: 'succeeded',
    spec: { argv: ['python', 'train.py', '--rank', '8'] },
    started_at: '2026-11-26T08:00:00Z',
    ended_at: '2026-11-26T11:20:00Z',
    exit_code: 0,
    cost: { amount: 12.5, currency: 'CNY', gpu_hours: 3.33 },
    provenance: prov({ seeds: { seed: 2 } }),
    backend: { id: 'gpu-box', kind: 'ssh', host: 'gpu-box.lab.example.edu' },
    labels: { rank: '8' },
    notes: null,
    files: [
      { path: 'metrics.jsonl', bytes: 480, sha256: fakeSha('r2-metrics') },
      { path: 'run.source.json', bytes: 300, sha256: fakeSha('r2-source') },
    ],
    provenance_status: 'complete',
    missing_provenance: [],
  },
  R0003: {
    run_id: 'R0003',
    experiment_id: 'E0001',
    point_id: 'P0001',
    origin: 'import',
    status: 'succeeded',
    command: ['python', 'train.py', '--variant', 'paris'],
    started_at: '2026-11-27T09:00:00Z',
    ended_at: '2026-11-27T10:15:00Z',
    exit_code: 0,
    cost: { amount: 6.4, currency: 'CNY', gpu_hours: 1.25 },
    provenance: prov({ seeds: { seed: 1 } }),
    backend: { id: 'gpu-box', kind: 'ssh', host: 'gpu-box.lab.example.edu' },
    labels: { variant: 'paris' },
    notes: null,
    files: [{ path: 'metrics.jsonl', bytes: 260, sha256: fakeSha('r3-metrics') }],
    provenance_status: 'complete',
    missing_provenance: [],
  },
};

const entry = (over: Partial<LedgerEntry> & Pick<LedgerEntry, 'id' | 'run_id' | 'name' | 'value'>): LedgerEntry => ({
  schema_version: 1,
  experiment_id: 'E0001',
  point_id: 'P0001',
  import_id: `imp_${over.run_id}`,
  unit: null,
  split: null,
  seed: null,
  step: null,
  origin: 'import',
  source: { file: `experiments/E0001-fno-surrogate/runs/${over.run_id}/metrics.jsonl`, sha256: fakeSha(`${over.run_id}-metrics`), line: 1 },
  imported_at: '2026-11-26T12:00:00Z',
  ...over,
});

/** Ledger entries in append order (oldest first): R0001, then R0002, then R0003. */
export const ledgerEntries: LedgerEntry[] = [
  entry({ id: 'led_0001', run_id: 'R0001', name: 'rel_l2', value: 0.31, seed: 1, source: { file: 'experiments/E0001-fno-surrogate/runs/R0001/metrics.jsonl', sha256: fakeSha('r1-metrics'), line: 2 } }),
  entry({ id: 'led_0002', run_id: 'R0002', name: 'rel_l2', value: 0.0123, split: 'test', seed: 2, step: 200, source: { file: 'experiments/E0001-fno-surrogate/runs/R0002/metrics.jsonl', sha256: fakeSha('r2-metrics'), line: 20 } }),
  entry({ id: 'led_0003', run_id: 'R0002', name: 'speedup', value: 412.5, seed: 2, unit: 'x', source: { file: 'experiments/E0001-fno-surrogate/runs/R0002/metrics.json', sha256: fakeSha('r2-final'), key: 'speedup' } }),
  entry({ id: 'led_0004', run_id: 'R0003', name: 'mae', value: 0.042, split: 'test', seed: 1, step: 150, imported_at: '2026-11-27T10:30:00Z', source: { file: 'experiments/E0001-fno-surrogate/runs/R0003/metrics.jsonl', sha256: fakeSha('r3-metrics'), line: 15 } }),
];

const series = (name: string, over: Partial<CurveSeries> & Pick<CurveSeries, 'points'>): CurveSeries => ({
  name,
  split: null,
  seed: null,
  unit: null,
  x: 'step',
  count: over.points.length,
  downsampled: false,
  ...over,
});

const lossPoints = (start: number, end: number, n: number): [number, number][] =>
  Array.from({ length: n }, (_, i) => [i * 10, Number((start + ((end - start) * i) / (n - 1)).toFixed(4))]);

/** Metric curves per run (the run's own metrics.jsonl). */
export const runCurves: Record<string, RunCurves> = {
  R0001: {
    run: 'R0001',
    source: { file: 'experiments/E0001-fno-surrogate/runs/R0001/metrics.jsonl', sha256: fakeSha('r1-metrics') },
    metrics: ['rel_l2'],
    series: [series('rel_l2', { seed: 1, points: lossPoints(0.9, 0.31, 12) })],
    truncated: false,
    skipped: 0,
    lines: 12,
  },
  R0002: {
    run: 'R0002',
    source: { file: 'experiments/E0001-fno-surrogate/runs/R0002/metrics.jsonl', sha256: fakeSha('r2-metrics') },
    metrics: ['rel_l2', 'speedup'],
    series: [
      series('rel_l2', { split: 'test', seed: 2, points: lossPoints(0.5, 0.0123, 20) }),
      series('rel_l2', { split: 'val', seed: 2, points: lossPoints(0.55, 0.015, 20) }),
      series('speedup', { seed: 2, unit: 'x', x: 'index', points: [[1, 100], [2, 250], [3, 412.5]] }),
    ],
    truncated: false,
    skipped: 0,
    lines: 60,
  },
  R0003: {
    run: 'R0003',
    source: { file: 'experiments/E0001-fno-surrogate/runs/R0003/metrics.jsonl', sha256: fakeSha('r3-metrics') },
    metrics: ['mae'],
    series: [series('mae', { split: 'test', seed: 1, points: lossPoints(0.2, 0.042, 15) })],
    truncated: false,
    skipped: 0,
    lines: 15,
  },
};
