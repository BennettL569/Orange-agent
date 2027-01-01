/**
 * Realistic fixture data for the dev mock backend (`VITE_ORANGE_MOCK=1`) and the tests.
 * One workspace on neural-operator surrogates for structural mechanics; points in many statuses
 * (incl. one reasoning-verified), inbox questions and a running explore job.
 */
import type {
  ApiInfo,
  AppConfig,
  BudgetSummary,
  ComputeBackend,
  CrashReport,
  DataFlowReport,
  Direction,
  Job,
  ModelInfo,
  ModelRouting,
  PermissionToolRow,
  ProjectConfig,
  ProviderInfo,
  Question,
  RankList,
  ReasoningReview,
  ReviewDefect,
  ResearchPoint,
  RollbackChangedFile,
  RunSummary,
  SnapshotEntry,
  UpdateRelease,
  VenuesResponse,
  WorkspaceRef,
  BudgetReport,
  Distribution,
} from '@orange/sdk';

export const WS_ID = '6f1c2a4e-3b7d-4c1a-9e2f-0a8b7c6d5e4f';

export const workspaces: WorkspaceRef[] = [
  {
    id: WS_ID,
    name: 'Neural operators for structural mechanics',
    path: '~/research/neural-operators',
    ui_locale: 'en',
    storage_warnings: [],
    cache_location: 'workspace',
    schema_version: 1,
    read_only: false,
    read_only_reason: null,
    last_opened_at: '2026-11-27T08:10:00Z',
  },
  {
    id: '0b9d7e2c-55aa-4f0e-8c61-3d2f9a7b1e00',
    name: 'Old thesis notes',
    path: '~/Documents/thesis-2024',
    missing: true,
  },
];

const noRigor = {
  preregistered_metric: null,
  fair_baseline: null,
  no_leakage: null,
  sealed_evaluator: null,
  no_post_hoc_metric_swap: null,
};
const noFlags = { needs_input: false, paused: false, failed: false, stale: false };
const noResources = { datasets: [], compute: '', est_cost_cny: null };
const agent = (id: string) => ({ kind: 'agent' as const, id });
const system = { kind: 'system' as const, id: 'points' };
const user = (via: 'web' | 'cli') => ({ kind: 'user' as const, id: via });

const judges = (vals: [number, number, number], why: string[] = []) => [
  { model: 'anthropic:claude-sonnet-4-5-20250929', family: 'claude', value: vals[0], rationale: why[0] ?? null },
  { model: 'deepseek:deepseek-v3.2', family: 'deepseek', value: vals[1], rationale: why[1] ?? null },
  { model: 'qwen:qwen3-max-2025-09-23', family: 'qwen', value: vals[2], rationale: why[2] ?? null },
];

const FNO = {
  key: 'arxiv:2010.08895',
  title: 'Fourier Neural Operator for Parametric Partial Differential Equations',
  year: 2021,
  venue: 'ICLR',
  url: 'https://arxiv.org/abs/2010.08895',
  verified: true,
};
const PINN = {
  key: 'doi:10.1016/j.jcp.2018.10.045',
  title: 'Physics-informed neural networks: A deep learning framework for solving forward and inverse problems involving nonlinear PDEs',
  year: 2019,
  venue: 'Journal of Computational Physics',
  url: null,
  verified: true,
};
const DEEPONET = {
  key: 'arxiv:1910.03193',
  title: 'DeepONet: Learning nonlinear operators for identifying differential equations based on the universal approximation theorem of operators',
  year: 2021,
  venue: 'Nature Machine Intelligence',
  url: 'https://arxiv.org/abs/1910.03193',
  verified: true,
};

export type MockPoint = ResearchPoint & {
  /** Stored old-rule answers and new-rule arguments (drives `can_revise` and the review section). */
  reasoning_reviews?: ReasoningReview[];
  refuted_by?: { key: string; title: string; verified: boolean } | null;
  ethics_block?: string | null;
};

function point(p: Partial<MockPoint> & Pick<ResearchPoint, 'id' | 'title' | 'status' | 'origin'>): MockPoint {
  return {
    slug: p.title
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .slice(0, 48)
      .replace(/-$/, ''),
    problem: null,
    hypothesis: null,
    motivation: null,
    closest_work: [],
    claimed_delta: null,
    method: null,
    validation: { kind: 'undecided' },
    resources: noResources,
    risks: [],
    scores: {},
    rigor: noRigor,
    rubric_version: '2026.11',
    venue_fit: [],
    stage: null,
    flags: noFlags,
    evidence_type: null,
    conclusion: null,
    cost_usd: 0,
    pinned: false,
    composite: null,
    history: [],
    created_at: '2026-11-25T10:00:00Z',
    updated_at: '2026-11-26T10:00:00Z',
    revision: 1,
    ...p,
  };
}

function reviewDefect(d: Partial<ReviewDefect> & Pick<ReviewDefect, 'id' | 'statement'>): ReviewDefect {
  return {
    severity: 'fixable',
    kind: 'other',
    proof: '',
    work_key: '',
    quote: '',
    repair: '',
    raised_by: ['claude'],
    note: '',
    check: null,
    state: 'todo',
    done: false,
    ...d,
  };
}

export const points: MockPoint[] = [
  point({
    id: 'P0001',
    origin: 'agent',
    title: 'Physics-consistent neural operator for fatigue crack growth from sparse strain gauges',
    status: 'verified',
    evidence_type: 'reasoning',
    pinned: true,
    composite: 64,
    cost_usd: 1.28,
    problem:
      'Data-driven crack-growth surrogates ignore Paris-law consistency and degrade sharply when only a handful of strain gauges are installed.',
    hypothesis:
      'Adding the Paris-law residual as a soft constraint to a Fourier neural operator reduces crack-length prediction error by ≥20% (relative L2) versus an unconstrained FNO when ≤8 sensors are available.',
    motivation: 'Structural health monitoring of bridges and airframes rarely has dense sensing; physics consistency could replace missing data.',
    claimed_delta: 'First operator-learning surrogate that enforces a fatigue growth law during training, evaluated under sensor sparsity.',
    method: 'FNO backbone over the strain field; differentiable Paris-law residual on predicted crack length; curriculum over sensor counts (32 → 4).',
    resources: { datasets: ['Synthetic FEM crack-growth plates (2D, public)'], compute: '1 GPU for ≈6 h', est_cost_cny: 35 },
    risks: ['Paris-law constants vary with material and load ratio', 'Synthetic-to-real gap for sensor noise'],
    closest_work: [
      {
        ...FNO,
        differences: {
          problem: 'Generic parametric PDEs, not fatigue or fracture.',
          method: 'No physical law enforced during training.',
          data: 'Dense grids; no sensor sparsity.',
          finding: null,
        },
      },
      {
        ...PINN,
        differences: {
          problem: 'Forward/inverse PDE solving, not crack growth.',
          method: 'Point-wise PINN, not operator learning.',
          data: 'Collocation points instead of sensors.',
          finding: 'Shows physics residuals help with scarce data.',
        },
      },
    ],
    validation: {
      kind: 'reasoning',
      mve_plan:
        'Literature evidence chain (12 papers) + complexity argument that the residual adds O(N) cost; counter-example search found no prior operator model with a growth-law constraint.',
      success_threshold: '≥20% lower relative L2 error at 8 sensors, 3 seeds.',
      kill_criteria: 'No improvement at ≤8 sensors in the MVE, or the constraint destabilises training.',
      upgrade_experiment: '3-seed MVE on the synthetic 2D plate dataset: FNO vs FNO + Paris residual at 4/8/16 sensors (≈2 GPU h).',
    },
    scores: {
      N: {
        value: 3.3,
        disagreement: 0.5,
        evidence: [
          'No operator-learning work with a fatigue growth-law constraint found in OpenAlex, arXiv and DBLP (5 query rewrites).',
          'Closest: FNO (arXiv:2010.08895) and PINNs (10.1016/j.jcp.2018.10.045) differ in problem and method.',
        ],
        judges: judges([3, 4, 3], ['Clear method delta.', 'Novel pairing for SHM.', 'Incremental on PINN ideas.']),
      },
      S: { value: 3.0, disagreement: 0.3, evidence: ['Sparse-sensor SHM is a recognised open problem (3 surveys 2024–2026).'], judges: judges([3, 3, 3]) },
      F: { value: 4.0, disagreement: 0.0, evidence: ['Public synthetic data; FNO baselines available in two libraries.'], judges: judges([4, 4, 4]) },
      V: { value: 3.7, disagreement: 0.5, evidence: ['Falsifiable within the MVE limit with an explicit threshold.'], judges: judges([4, 4, 3]) },
      C: { value: 3.7, disagreement: 0.5, evidence: ['Problem, method, data, metric and baseline are stated.'], judges: judges([4, 3, 4]) },
      E: { value: null, evidence: [], judges: [] },
    },
    venue_fit: [
      {
        target_id: 'ccf-b',
        level: 'borderline',
        gaps: ['Needs a 3-seed experiment, not only reasoning', 'Add an ablation on the constraint weight'],
        confidence: 'medium',
        disagreement: 0.4,
        rationale: 'Method is new for the field; evidence strength below typical CCF-B papers.',
        scope_match: 0.71,
        notes: [
          {
            code: 'ai_disclosure_required',
            severity: 'warning',
            message: 'This target requires a disclosure of AI use. https://example.org/ai-policy',
            params: { url: 'https://example.org/ai-policy' },
          },
        ],
        record: {
          scope: { fit: 4, verdict: 'in_scope', matched_topics: ['operator learning'], concerns: [], rationale: '', similarity: 0.62 },
          judges: [
            {
              model: 'anthropic:claude-sonnet-4-5-20250929',
              stance: 0,
              level: 'borderline',
              rationale: 'Sound idea; the evidence is reasoning only.',
              strengths: ['Clear physical constraint'],
              weaknesses: ['Single material'],
              missing: ['3-seed experiment'],
            },
            { model: 'deepseek:deepseek-v3.2', stance: 1, level: null, error: 'timeout' },
          ],
          caps: ['threshold_minor'],
          composite: 64,
          prompt_refs: ['venue_assessor@3'],
          review_skipped: false,
          ranks: [
            { system: 'ccf', tier: 'B', origin: 'profile' },
            { system: 'jcr', tier: 'Q2', edition: 'JCR 2025', source: 'csv:jcr2025.csv', origin: 'import' },
          ],
          systems: ['ccf', 'cas2025'],
        },
      },
      {
        target_id: 'ccf-a',
        level: 'below',
        gaps: ['Real-world dataset', 'Multiple materials', 'Statistical significance', 'Comparison with 3+ strong baselines'],
        confidence: 'low',
        disagreement: 0.8,
        scope_match: 0.55,
        stale_fields: ['review_criteria'],
      },
      {
        target_id: 'cas-q2',
        level: 'meets',
        gaps: ['Discussion of load-ratio sensitivity'],
        confidence: 'low',
        disagreement: 0.2,
        scope_match: 0.82,
        low_confidence_only: true,
      },
    ],
    // Core CardConclusion: message keys + args (target ids are shown with their venue names).
    conclusion: {
      value: 'doable_with_gaps',
      reason_key: 'points.reason.borderline_target',
      next_step_key: 'points.next_step.close_gap',
      args: { target: 'ccf-b', gaps: 2, gap: 'Needs a 3-seed experiment, not only reasoning' },
      note: 'Run the 3-seed MVE at 4/8/16 sensors to aim for CCF-B.',
    },
    // Core Transition entries: action ids from points.action.*, actor {kind, id}.
    history: [
      { from: null, to: 'candidate', action: 'create', actor: agent('explorer.gap'), reason: 'Round 1 card', ts: '2026-11-25T21:14:00Z' },
      { from: 'candidate', to: 'queued', action: 'enqueue', actor: system, reason: 'Top-k in round 1', ts: '2026-11-25T21:40:00Z' },
      { from: 'queued', to: 'verifying', action: 'start_verify', actor: system, reason: null, ts: '2026-11-25T21:41:00Z' },
      {
        from: 'verifying',
        to: 'verified',
        action: 'finish_verify',
        actor: agent('judge'),
        reason: 'Reasoning verification passed (2 model families)',
        ts: '2026-11-25T22:30:00Z',
      },
    ],
    created_at: '2026-11-25T21:14:00Z',
    updated_at: '2026-11-26T08:02:00Z',
    revision: 5,
    reasoning_reviews: [
      {
        model: 'anthropic:claude-sonnet-4-5-20250929',
        family: 'claude',
        passed: true,
        rationale: 'The Paris-law residual gives the surrogate a concrete mechanism that can offset sparse strain observations.',
      },
      {
        model: 'deepseek:deepseek-v3.2',
        family: 'deepseek',
        passed: true,
        rationale: 'The proposed comparison is bounded to a measurable sensor-sparsity regime and a standard FNO baseline.',
      },
    ],
    assumptions: [
      {
        id: 'A0001',
        text: 'Report the error as mean ± std over 3 seeds.',
        category: 'default_param',
        basis: { kind: 'paper', ref: 'doi:10.1016/j.ijfatigue.2024.108123', quote: 'All results are averaged over three seeds.' },
        point_id: 'P0001',
        job_id: 'J0002',
        created_at: '2026-11-25T21:50:00Z',
        recorded_by: 'explorer',
      },
    ],
  }),
  point({
    id: 'P0002',
    origin: 'agent',
    title: 'Graph neural surrogate for topology optimisation with manufacturability constraints',
    status: 'candidate',
    composite: 51,
    cost_usd: 0.31,
    hypothesis: 'A mesh-graph surrogate trained with overhang penalties reaches 95% of SIMP compliance at 10× lower cost.',
    scores: {
      N: { value: 2.7, disagreement: 0.5, evidence: ['Several GNN topology-optimisation papers since 2023.'], judges: judges([3, 3, 2]) },
      S: { value: 3.0, disagreement: 0, evidence: [], judges: judges([3, 3, 3]) },
      F: { value: 3.3, disagreement: 0.5, evidence: [], judges: judges([3, 4, 3]) },
      V: { value: 3.0, disagreement: 0, evidence: [], judges: judges([3, 3, 3]) },
      // Judges 2 points apart: needs human review (plan §5.3).
      C: {
        value: 2.7,
        disagreement: 2,
        needs_human_review: true,
        evidence: ['The overhang penalty is described, the compliance target is not.'],
        judges: judges([4, 2, 2], ['Clear enough to implement.', 'Metric missing.', 'Baseline unclear.']),
      },
    },
    conclusion: {
      value: 'doable_with_gaps',
      reason_key: 'points.reason.judges_disagree',
      next_step_key: 'points.next_step.review_scores',
      args: { dimension: 'C' },
    },
    created_at: '2026-11-26T22:05:00Z',
    updated_at: '2026-11-26T22:05:00Z',
  }),
  point({
    id: 'P0003',
    origin: 'user',
    title: 'Transfer learning of constitutive models across titanium alloys',
    status: 'unverified',
    flags: { ...noFlags, needs_input: true },
    cost_usd: 0.12,
    hypothesis: 'Fine-tuning a Ti-6Al-4V constitutive network on 10% of Ti-5553 data matches a model trained from scratch.',
    history: [{ from: null, to: 'unverified', action: 'create', actor: user('cli'), reason: null, ts: '2026-11-26T09:00:00Z' }],
    created_at: '2026-11-26T09:00:00Z',
    updated_at: '2026-11-26T09:05:00Z',
    revision: 2,
  }),
  point({
    id: 'P0004',
    origin: 'agent',
    title: 'Uncertainty-aware DeepONet for real-time digital twins of steel bridges',
    status: 'verifying',
    composite: 58,
    cost_usd: 0.94,
    closest_work: [{ ...DEEPONET, differences: { problem: 'No bridge digital twin.', method: 'No calibrated uncertainty.', data: null, finding: null } }],
    created_at: '2026-11-26T22:30:00Z',
    updated_at: '2026-11-27T07:50:00Z',
    revision: 3,
  }),
  point({
    id: 'P0005',
    origin: 'agent',
    title: 'Fourier neural operator for 2D linear elasticity',
    status: 'rejected',
    composite: 0,
    cost_usd: 0.4,
    scores: {
      N: { value: 0, disagreement: 0, evidence: ['Negated by arXiv:2010.08895 (same operator, elasticity benchmark included).'], judges: judges([0, 0, 0]) },
    },
    conclusion: {
      value: 'not_recommended',
      reason_key: 'points.reason.novelty_refuted_by',
      next_step_key: 'points.next_step.archive',
      args: { work: 'Fourier Neural Operator for Parametric Partial Differential Equations' },
    },
    created_at: '2026-11-25T21:20:00Z',
    updated_at: '2026-11-25T23:00:00Z',
  }),
  point({
    id: 'P0006',
    origin: 'user',
    title: 'Mesh-independent defect localisation in composite laminates via neural operators',
    status: 'selected',
    stage: 'planning',
    evidence_type: 'experiment',
    composite: 78,
    cost_usd: 6.75,
    rigor: { preregistered_metric: true, fair_baseline: true, no_leakage: true, sealed_evaluator: true, no_post_hoc_metric_swap: true },
    scores: {
      N: { value: 3.7, disagreement: 0.5, evidence: [], judges: judges([4, 4, 3]) },
      S: { value: 3.7, disagreement: 0.5, evidence: [], judges: judges([4, 3, 4]) },
      F: { value: 4.0, disagreement: 0, evidence: [], judges: judges([4, 4, 4]) },
      V: { value: 4.3, disagreement: 0.5, evidence: [], judges: judges([4, 5, 4]) },
      C: { value: 4.0, disagreement: 0, evidence: [], judges: judges([4, 4, 4]) },
      E: { value: 3.3, disagreement: 0.5, evidence: ['3 seeds, +7.9% localisation F1 over the CNN baseline (σ = 1.1).'], judges: judges([3, 4, 3]) },
    },
    venue_fit: [
      { target_id: 'ccf-b', level: 'meets', gaps: [], confidence: 'high' },
      { target_id: 'ccf-a', level: 'borderline', gaps: ['Ablation on mesh resolution'], confidence: 'medium' },
    ],
    primary_venue: 'ccf-b',
    conclusion: {
      value: 'recommend',
      reason_key: 'points.reason.meets_target',
      next_step_key: 'points.next_step.start_work',
      args: { target: 'ccf-b' },
    },
    created_at: '2026-11-20T10:00:00Z',
    updated_at: '2026-11-26T18:00:00Z',
    revision: 9,
  }),
  point({
    id: 'P0007',
    origin: 'agent',
    title: 'Self-supervised pre-training on FEM meshes for weld defect detection',
    status: 'inconclusive',
    composite: 41,
    cost_usd: 2.1,
    scores: { E: { value: 2, disagreement: 0.5, evidence: ['Gain within seed noise (+1.2 ± 1.5 F1).'], judges: judges([2, 2, 2]) } },
    reasoning_reviews: [
      {
        model: 'anthropic:claude-sonnet-4-5-20250929',
        family: 'claude',
        passed: false,
        rationale: 'Pre-training objective does not isolate weld-seam geometry from mesh density artifacts.',
      },
      {
        model: 'deepseek:deepseek-v3.2',
        family: 'deepseek',
        passed: false,
        rationale: 'Missing ablation separating self-supervised representation gain from data augmentation.',
      },
    ],
    // Scored under the previous rubric: marked and ranked after current scores.
    rubric_version: '2026.08',
    legacy_scores: true,
    conclusion: {
      value: 'not_recommended',
      reason_key: 'points.reason.legacy_scores',
      next_step_key: 'points.next_step.rescore',
      args: {},
    },
    created_at: '2026-11-24T10:00:00Z',
    updated_at: '2026-11-25T10:00:00Z',
  }),
  point({
    id: 'P0008',
    origin: 'agent',
    title: 'Operator learning for creep in nickel superalloys',
    status: 'archived',
    cost_usd: 0.2,
    created_at: '2026-11-22T10:00:00Z',
    updated_at: '2026-11-23T10:00:00Z',
  }),
  point({
    id: 'P0009',
    origin: 'user',
    title: 'Neural-operator surrogate for wind loads on tall buildings',
    status: 'below_bar',
    composite: 36,
    cost_usd: 0.88,
    venue_fit: [{ target_id: 'ccf-b', level: 'below', gaps: ['Out-of-domain for the selected venues'], confidence: 'medium' }],
    conclusion: {
      value: 'not_recommended',
      reason_key: 'points.reason.below_bar',
      next_step_key: 'points.next_step.retarget',
      args: {},
      note: 'Consider a civil-engineering journal target instead.',
    },
    created_at: '2026-11-23T10:00:00Z',
    updated_at: '2026-11-24T10:00:00Z',
  }),
  point({
    id: 'P0010',
    origin: 'agent',
    title: 'Equivariant operator learning for anisotropic lattice metamaterials',
    status: 'queued',
    composite: 55,
    cost_usd: 0.27,
    created_at: '2026-11-27T07:10:00Z',
    updated_at: '2026-11-27T07:12:00Z',
  }),
];

export const questions: Question[] = [
  {
    id: 'Q0001',
    text: 'Which alloy datasets may be used for the transfer experiments in P0003?',
    why: 'The dataset choice changes the hypothesis and the data licence, so Orange will not pick one for you.',
    options: ['Public NIMS fatigue database only', "NIMS plus your lab's Ti-6Al-4V tests", 'Synthetic data from crystal-plasticity FEM'],
    category: 'dataset',
    blocking: true,
    point_id: 'P0003',
    job_id: null,
    status: 'open',
    created_at: '2026-11-26T09:05:00Z',
  },
  {
    id: 'Q0002',
    text: 'Should the exploration report list dropped points with full reasons?',
    why: 'Only affects the report layout; Orange will keep the short form until you answer.',
    options: ['Short reasons', 'Full reasons'],
    category: 'wording',
    blocking: false,
    point_id: null,
    job_id: 'J0003',
    status: 'open',
    created_at: '2026-11-27T06:40:00Z',
  },
  {
    id: 'Q0003',
    text: 'The exploration has used 82% of its budget. Extend it by ¥20?',
    why: 'Budget changes always need your approval.',
    options: ['Extend by ¥20', 'Stop after this round'],
    category: 'budget',
    blocking: true,
    point_id: null,
    job_id: 'J0003',
    status: 'open',
    created_at: '2026-11-27T07:55:00Z',
  },
  {
    id: 'Q0004',
    text: 'Which error metric defines success for crack-length prediction?',
    why: 'The metric is part of the hypothesis and must be fixed before verification.',
    options: ['Relative L2 error', 'Mean absolute error (mm)'],
    category: 'metric',
    blocking: true,
    point_id: 'P0001',
    job_id: null,
    status: 'answered',
    answer: 'Relative L2 error',
    answered_at: '2026-11-25T21:35:00Z',
    created_at: '2026-11-25T21:30:00Z',
  },
];

export const jobs: Job[] = [
  {
    id: 'J0003',
    kind: 'explore',
    state: 'running',
    params: { hours: 8, budget: 50, max_rounds: 10, depth: 'standard' },
    progress: {
      round: 3,
      max_rounds: 10,
      phase: 'scoring',
      // Older servers send only free text; current ones a stable `activity_key` (+ args).
      agents: [
        { role: 'explorer.gap', activity: 'Reading 12 papers on Paris-law surrogates' },
        { role: 'explorer.transfer', activity: 'Mapping DeepONet results from fluids to solid mechanics' },
        { role: 'explorer.data', activity: 'Checking licences of public prognostics datasets' },
        { role: 'novelty_critic', activity_key: 'screening', args: { cards: 4 }, activity: 'Neuheit von 4 Karten wird geprüft' },
        { role: 'judge', activity_key: 'not_in_catalog', activity: 'Scoring 3 candidates' },
      ],
      points_added: 4,
      points_dropped: 2,
      spent: 41.2,
      budget: 50,
      open_questions: 2,
    },
    has_report: false,
    created_at: '2026-11-26T21:00:00Z',
    updated_at: '2026-11-27T07:58:00Z',
    created_by: { kind: 'user', id: 'web' },
    delegation: { via: 'user' },
    queued: false,
    contract: {
      version: 1,
      acceptance_criteria: [
        { id: 'report_written', description_key: 'jobs.criterion.report_written' },
        { id: 'needs_input_asked', description_key: 'jobs.criterion.needs_input_asked' },
        { id: 'within_budget', description_key: 'jobs.criterion.within_budget' },
      ],
    },
    receipt: null,
  },
  {
    id: 'J0002',
    kind: 'verify',
    state: 'completed',
    params: { ids: 'P0001,P0005', depth: 'standard' },
    progress: { round: 1, max_rounds: 1, phase: 'done', agents: [], points_added: 0, points_dropped: 1, spent: 3.4, budget: 20, open_questions: 0 },
    has_report: true,
    created_at: '2026-11-25T21:40:00Z',
    created_by: { kind: 'system', id: 'auto_verify' },
    delegation: { via: 'auto_verify' },
    receipt: {
      contract_version: 1,
      state: 'completed',
      passed: false,
      status: 'ok',
      checked_at: '2026-11-25T22:10:00Z',
      criteria: [
        { id: 'points_settled', status: 'passed', evidence: { points: ['P0001', 'P0005'] } },
        { id: 'scores_have_evidence', status: 'failed', evidence: { missing: ['P0005:F'] } },
        { id: 'needs_input_asked', status: 'passed', evidence: {} },
        { id: 'within_budget', status: 'passed', evidence: { spent: 3.4, limit: 20 } },
      ],
    },
  },
  {
    // The workspace folder was unreachable when the server restarted (plan D5): resume or cancel.
    id: 'J0004',
    kind: 'verify',
    state: 'orphaned',
    reason: 'jobs.orphaned',
    params: { ids: 'P0004', depth: 'quick' },
    progress: { round: 1, max_rounds: 1, phase: 'verifying', agents: [], points_added: 0, points_dropped: 0, spent: 1.2, budget: 10, open_questions: 0 },
    has_report: false,
    created_at: '2026-11-25T20:30:00Z',
    updated_at: '2026-11-25T20:45:00Z',
  },
  {
    id: 'J0001',
    kind: 'scan',
    state: 'completed',
    params: {},
    progress: { round: 1, max_rounds: 1, phase: 'done', agents: [], points_added: 0, points_dropped: 0, spent: 8.1, budget: 15, open_questions: 0 },
    has_report: true,
    created_at: '2026-11-25T20:00:00Z',
  },
  {
    // Paused because its budget ran out (plan §5.9): "add budget and continue" on the job page.
    id: 'J0005',
    kind: 'verify',
    state: 'paused',
    reason: 'budget',
    params: { ids: 'P0001', depth: 'standard' },
    progress: { round: 1, max_rounds: 1, phase: 'paused', agents: [], points_added: 0, points_dropped: 0, spent: 20, budget: 20, currency: 'CNY', open_questions: 0 },
    has_report: false,
    created_at: '2026-11-26T10:00:00Z',
    updated_at: '2026-11-26T12:00:00Z',
  },
  {
    // The latest finished exploration: its new research points wait to be rated blind (`ratingsMock.ts`).
    id: 'J0006',
    kind: 'explore',
    state: 'completed',
    params: { hours: 8, budget: 50, max_rounds: 3, depth: 'quick' },
    progress: { round: 3, max_rounds: 3, phase: 'done', agents: [], points_added: 2, points_dropped: 1, spent: 12.4, budget: 50, open_questions: 0 },
    has_report: true,
    created_at: '2026-11-24T20:00:00Z',
    updated_at: '2026-11-24T23:00:00Z',
  },
];

export const reports: Record<string, string> = {
  J0001: `# Domain scan — neural operators for structural mechanics

**Sub-directions** (heat = citations in the last 3 years, competition = active groups):

| Sub-direction | Heat | Competition | Compute | Venue match |
|---|---|---|---|---|
| Fatigue & fracture surrogates | medium | low | 1 GPU | CCF-B, CAS Q2 |
| Digital twins of bridges | high | medium | 1 GPU | CAS Q1 |
| Topology optimisation | high | high | 2 GPU | CCF-A |

Common datasets: synthetic FEM plates, public prognostics collections. Open problem: *sparse sensing*.

<script>alert('raw HTML is never rendered')</script>
`,
  J0002: `# Verification report

- **P0001** — verified (reasoning). Next: 3-seed MVE.
- **P0005** — rejected: novelty negated by [arXiv:2010.08895](https://arxiv.org/abs/2010.08895).
`,
  J0006: `# Exploration report

- **P0002** — 51 of 100, doable with clear gaps.
- **P0005** — 0 of 100, not recommended.
`,
  J0003: `# Exploration report (in progress)

Round 3 of 10. 4 points added, 2 dropped. Spent ¥41.20 of ¥50.00.
`,
};

export const direction: Direction = {
  text: 'Neural-operator surrogates for structural mechanics, focusing on fatigue and fracture under sparse sensing. Prefer public data; one GPU.',
  checklist: [
    { item: 'domain', present: true, value: 'Computational solid mechanics' },
    { item: 'problem', present: true, value: 'Fatigue and fracture prediction under sparse sensing' },
    { item: 'method', present: true, value: 'Neural operators (FNO / DeepONet)' },
    { item: 'data', present: false },
    { item: 'metric', present: false },
    { item: 'compute', present: true, value: '1 GPU' },
  ],
  kind: 'detailed',
  revision: 3,
  updated_at: '2026-11-25T19:50:00Z',
  last_scan_job_id: 'J0001',
  subdirections: [
    {
      id: 'fatigue-fracture',
      title: 'Fatigue & fracture surrogates',
      summary: 'Crack growth and remaining-life prediction under sparse sensing.',
      heat: 'medium',
      competition: 'low',
      compute: '1 GPU',
      venue_match: 'CCF-B, CAS Q2',
      selected: true,
    },
    {
      id: 'bridge-twins',
      title: 'Digital twins of bridges',
      summary: 'Real-time structural state estimation for steel and concrete bridges.',
      heat: 'high',
      competition: 'medium',
      compute: '1 GPU',
      venue_match: 'CAS Q1',
      selected: false,
    },
    {
      id: 'topology-optimisation',
      title: 'Topology optimisation',
      summary: 'Learned surrogates replacing the inner FEM loop.',
      heat: 'high',
      competition: 'high',
      compute: '2 GPU',
      venue_match: 'CCF-A',
      selected: false,
    },
  ],
};

export const budget: BudgetSummary = {
  currency: 'CNY',
  limit: 200,
  spent: 63.75,
  by_role: { explorer: 21.4, judge: 15.2, novelty_critic: 11.0, literature_scout: 9.8, venue_assessor: 6.35 },
  by_stage: { scan: 8.1, explore: 41.2, verify: 14.45 },
  by_point: { P0001: 9.2, P0006: 48.6, P0004: 6.8 },
};

const dist = (p50: number | null, p90: number | null, total: number, n: number): Distribution => ({
  n,
  p50,
  p90,
  mean: n ? total / n : null,
  max: p90,
  total,
});

/** `GET …/budget/report` (cost baseline, plan P1-4). */
export const budgetReport: BudgetReport = {
  version: 1,
  generated_at: '2026-11-28T12:00:00Z',
  currency: 'CNY',
  usd_to_cny: 7.2,
  job: null,
  since: null,
  totals: { calls: 214, cost: 63.75, unknown_cost_calls: 0, unshared_cost: 8.1, literature: { openalex: 46, crossref: 61, arxiv: 58 }, cache_hits: { openalex: 9 }, jobs: 4, points: 23 },
  per_point: {
    units: 23,
    tokens: dist(14200, 30100, 380000, 23),
    cost: dist(1.9, 3.8, 46.2, 23),
    calls: dist(7, 9, 160, 23),
    literature: dist(6, 9, 140, 23),
    literature_by_source: { openalex: dist(2, 2, 40, 23) },
  },
  per_point_all_in: {
    units: 23,
    tokens: dist(18100, 34000, 470000, 23),
    cost: dist(2.6, 4.5, 55.6, 23),
    calls: dist(7, 9, 160, 23),
    literature: dist(7.4, 10.2, 165, 23),
    literature_by_source: { openalex: dist(2.3, 2.4, 46, 23) },
  },
  per_verification: {
    units: 12,
    tokens: dist(16000, 29000, 200000, 12),
    cost: dist(3.1, 4.6, 38.4, 12),
    calls: dist(8, 9, 98, 12),
    literature: dist(9, 9, 108, 12),
    literature_by_source: { openalex: dist(2, 2, 24, 12) },
  },
  stages: [],
  points: [],
  target: { target: 5, currency: 'CNY', p50: 3.1, verifications: 12, status: 'pass' },
  sources: ['arxiv', 'crossref', 'openalex'],
  notes: [],
};

export const config: ProjectConfig = {
  schema_version: 1,
  project: { workspace_id: WS_ID, name: 'Neural operators for structural mechanics', created_at: '2026-11-20T09:00:00Z' },
  locale: { ui_locale: 'en', agent_language: 'en', paper_language: 'en' },
  budget: { currency: 'CNY', usd_to_cny: 7.2, project_limit: 200, explore_window: 50, per_point_verify: 10, verify_cost_target: 5, contract_approval_over: 20 },
  points: { verify_mode: 'auto', verify_depth: 'standard', ask_policy: 'balanced', revise_after_review: true },
  explore: { max_rounds: 10, max_hours: 8, top_k: 3, use_my_reasons: true },
  venues: {
    systems: ['ccf', 'cas'],
    save_threshold: 'borderline',
    targets: [
      { id: 'ccf-b', priority: 'primary' },
      { id: 'ccf-a', priority: 'secondary' },
      { id: 'cas-q2', priority: 'fallback' },
    ],
  },
  literature: {
    sources: ['openalex', 'crossref', 'arxiv', 'dblp', 'openreview', 'europepmc'],
    mailto: null,
    external_search: 'keywords_only',
    dblp_keyword_search: false,
    doi_cross_check: true,
    query_expansion: true,
  },
};

export const venues: VenuesResponse = {
  profiles: [
    { id: 'ccf-a', name: 'CCF-A', kind: 'tier', system: 'ccf', tier: 'A', systems: { ccf: 'A' }, stale_fields: ['review_criteria'] },
    { id: 'ccf-b', name: 'CCF-B', kind: 'tier', system: 'ccf', tier: 'B', systems: { ccf: 'B' } },
    { id: 'ccf-c', name: 'CCF-C', kind: 'tier', system: 'ccf', tier: 'C', systems: { ccf: 'C' } },
    { id: 'cas-q2', name: 'CAS Q2', kind: 'tier', system: 'cas', tier: 'Q2', systems: { cas2025: 'Q2' }, low_confidence_only: true },
    { id: 'neurips', name: 'NeurIPS', kind: 'venue', system: 'ccf', tier: 'A', systems: { ccf: 'A' }, verified: true },
    {
      id: 'cmame',
      name: 'Computer Methods in Applied Mechanics and Engineering',
      kind: 'venue',
      system: 'cas',
      tier: 'Q1',
      systems: { cas2025: 'Q1' },
      imported_ranks: [
        {
          name: 'Computer Methods in Applied Mechanics and Engineering',
          issn: '0045-7825',
          system: 'jcr',
          tier: 'Q1',
          edition: 'JCR 2025',
          source: 'csv:jcr2025.csv',
          in_basis: false,
        },
      ],
    },
  ],
  targets: config.venues!.targets.map((x) => ({
    ...x,
    profile_id: x.id,
    stale_fields: x.id === 'ccf-a' ? ['review_criteria'] : [],
    low_confidence_only: x.id === 'cas-q2',
  })),
  systems: ['ccf', 'cas2025'],
  available_systems: [
    { id: 'ccf', label: 'CCF recommended list', kind: 'ranked', tiers: ['A', 'B', 'C'], data: 'builtin', cs_only: true, imported: 0, custom: false },
    { id: 'cas2025', label: 'CAS journal ranking 2025 (final edition)', kind: 'ranked', tiers: ['Q1', 'Q2', 'Q3', 'Q4'], data: 'builtin', imported: 0, custom: false },
    { id: 'jcr', label: 'JCR quartile', kind: 'ranked', tiers: ['Q1', 'Q2', 'Q3', 'Q4'], data: 'user_import', imported: 1, custom: false },
    { id: 'sjr', label: 'SJR quartile (SCImago)', kind: 'ranked', tiers: ['Q1', 'Q2', 'Q3', 'Q4'], data: 'user_import', imported: 0, custom: false },
    { id: 'doaj', label: 'DOAJ', kind: 'membership', tiers: ['listed'], data: 'open_download', imported: 0, custom: false },
  ],
  save_threshold: 'borderline',
};

/** `GET /venues/imports`: the ranking lists in `~/.orange/venues/imports`. */
export const rankLists: RankList[] = [
  {
    key: 'jcr-jcr-2025',
    system: 'jcr',
    label: 'JCR quartile',
    edition: 'JCR 2025',
    count: 1,
    sources: ['csv:jcr2025.csv'],
    licenses: ['Clarivate, licensed'],
    retrieved_at: '2026-11-02T08:00:00Z',
    attributions: [],
    attribution_texts: [],
    unconfirmed: 0,
    custom: false,
  },
];

/** `~/.orange/config.toml` as `GET /config` returns it (no secrets). */
export const appConfig: AppConfig = {
  schema_version: 1,
  locale: { ui_locale: 'en', agent_language: 'en', paper_language: 'en' },
  models: { roles: { explorer: 'deepseek:deepseek-v3.2' }, panels: {}, fallbacks: {} },
  providers: { deepseek: { kind: 'openai-compatible', base_url: 'https://api.deepseek.com', region: 'cn', enabled: true } },
  apis: {},
  server: { port: 0 },
  telemetry: { crash_reports: false },
  notifications: { os: false },
  updates: { channel: 'stable', auto_check: false, remind: true, feed_url: null },
};

/** Version the mock server runs (`GET /updates` → `current_version`). */
export const installedVersion = '0.1.0';

/** Releases the mock release list offers to `POST /updates/check`, newest first (empty: none published yet). */
export const updateFeed: UpdateRelease[] = [
  {
    version: '0.3.0b1',
    tag: 'v0.3.0b1',
    prerelease: true,
    published_at: '2026-11-28T09:00:00Z',
    url: 'https://github.com/example/orange/releases/tag/v0.3.0b1',
  },
  {
    version: '0.2.0',
    tag: 'v0.2.0',
    prerelease: false,
    published_at: '2026-11-20T09:00:00Z',
    url: 'https://github.com/example/orange/releases/tag/v0.2.0',
  },
];

export const providers: ProviderInfo[] = [
  { id: 'deepseek', label: 'DeepSeek', kind: 'openai-compatible', base_url: 'https://api.deepseek.com', configured: true, key_present: true, enabled: true, region: 'cn', preset: 'deepseek', locality: 'remote' },
  { id: 'anthropic', label: 'Anthropic', kind: 'anthropic-compatible', base_url: 'https://api.anthropic.com', configured: true, key_present: true, enabled: true, region: 'intl', preset: 'anthropic' },
  { id: 'qwen', label: 'Qwen (DashScope)', kind: 'openai-compatible', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', configured: true, key_present: false, enabled: true, region: 'cn', preset: 'dashscope' },
  { id: 'ollama', label: 'Local (Ollama)', kind: 'local', base_url: 'http://127.0.0.1:11434/v1', configured: true, key_present: false, enabled: true, region: null, local: true, locality: 'this_machine', preset: 'ollama' },
];

export const models: ModelInfo[] = [
  { id: 'deepseek:deepseek-v3.2', provider: 'deepseek', name: 'DeepSeek V3.2', family: 'deepseek', protocol: 'openai-chat' },
  { id: 'deepseek:deepseek-reasoner-v3.2', provider: 'deepseek', name: 'DeepSeek V3.2 (thinking)', family: 'deepseek', protocol: 'openai-chat' },
  { id: 'anthropic:claude-sonnet-4-5-20250929', provider: 'anthropic', name: 'Claude Sonnet 4.5', family: 'claude', protocol: 'anthropic-messages' },
  { id: 'anthropic:claude-haiku-4-5-20251001', provider: 'anthropic', name: 'Claude Haiku 4.5', family: 'claude', protocol: 'anthropic-messages' },
  { id: 'qwen:qwen3-max-2025-09-23', provider: 'qwen', name: 'Qwen3 Max', family: 'qwen', protocol: 'openai-chat' },
  { id: 'ollama:qwen3-8b', provider: 'ollama', name: 'Qwen3 8B (local)', family: 'qwen', protocol: 'openai-chat' },
  { id: 'ollama:bge-m3', provider: 'ollama', name: 'BGE-M3 (local embeddings)', family: 'bge', protocol: 'openai-chat', type: 'embedding' },
  { id: 'ollama:bge-reranker-v2-m3', provider: 'ollama', name: 'BGE reranker v2 M3 (local)', family: 'bge', protocol: 'openai-chat', type: 'reranking' },
  // Orange's own local models (the reserved provider `local`, optional components; GET /models lists them last)
  { id: 'local:qwen3-embedding-0.6b', provider: 'local', name: 'qwen3-embedding-0.6b', family: 'qwen3', protocol: null, type: 'embedding', component: 'qwen3-embedding', installed: true, dimensions: 1024 },
  { id: 'local:qwen3-reranker-0.6b', provider: 'local', name: 'qwen3-reranker-0.6b', family: 'qwen3', protocol: null, type: 'reranking', component: 'qwen3-reranker', installed: false, dimensions: null },
];

export const routing: ModelRouting = {
  roles: [
    { role: 'orchestrator', model: 'anthropic:claude-sonnet-4-5-20250929', source: 'app', fallbacks: ['deepseek:deepseek-reasoner-v3.2'], fallback_source: 'app', fallbacks_at: { app: ['deepseek:deepseek-reasoner-v3.2'], project: null }, app: 'anthropic:claude-sonnet-4-5-20250929', project: null, warnings: [{ code: 'models.pin.exact', ref: 'anthropic:claude-sonnet-4-5-20250929', details: {} }] },
    { role: 'direction_clarifier', model: 'anthropic:claude-sonnet-4-5-20250929', source: 'app', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: 'anthropic:claude-sonnet-4-5-20250929', project: null },
    { role: 'explorer', model: 'deepseek:deepseek-v3.2', source: 'project', fallbacks: ['qwen:qwen3-max-2025-09-23'], fallback_source: 'project', fallbacks_at: { app: null, project: ['qwen:qwen3-max-2025-09-23'] }, app: 'anthropic:claude-haiku-4-5-20251001', project: 'deepseek:deepseek-v3.2', warnings: [{ code: 'models.pin.unpinned', ref: 'deepseek:deepseek-v3.2', details: { requested: 'deepseek:deepseek-v3.2' } }] },
    { role: 'literature_scout', model: 'deepseek:deepseek-v3.2', source: 'app', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: 'deepseek:deepseek-v3.2', project: null },
    { role: 'novelty_critic', model: 'deepseek:deepseek-reasoner-v3.2', source: 'project', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: null, project: 'deepseek:deepseek-reasoner-v3.2' },
    { role: 'judge', model: 'anthropic:claude-sonnet-4-5-20250929', source: 'app', fallbacks: ['deepseek:deepseek-v3.2', 'qwen:qwen3-max-2025-09-23'], fallback_source: 'app', fallbacks_at: { app: null, project: null }, from_panel: true, panel: { app: ['anthropic:claude-sonnet-4-5-20250929', 'deepseek:deepseek-v3.2', 'qwen:qwen3-max-2025-09-23'], project: null }, app: null, project: null, panel_rule: { min_size: 3, min_families: 2 } },
    { role: 'review_panel', model: null, source: 'unset', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, from_panel: false, panel: { app: null, project: null }, panel_rule: { min_size: 2, min_families: 2 }, app: null, project: null },
    { role: 'area_chair', model: null, source: 'unset', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: null, project: null },
    { role: 'venue_assessor', model: 'anthropic:claude-sonnet-4-5-20250929', source: 'app', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: 'anthropic:claude-sonnet-4-5-20250929', project: null },
    { role: 'experiment_designer', model: null, source: 'unset', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: null, project: null },
    { role: 'reviewer', model: null, source: 'unset', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: null, project: null },
    { role: 'embedder', model: 'ollama:bge-m3', source: 'app', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: 'ollama:bge-m3', project: null, kind: 'embedding' },
    { role: 'reranker', model: null, source: 'unset', fallbacks: [], fallback_source: 'unset', fallbacks_at: { app: null, project: null }, app: null, project: null, kind: 'reranking' },
  ],
  providers,
};

/** One literature service as `GET /apis` lists it (status of 2026-11-27, 10:15 UTC). */
function literatureApi(
  kind: string,
  label: string,
  role: 'source' | 'helper',
  interval: number,
  extra: Partial<ApiInfo> = {},
  status: Partial<NonNullable<ApiInfo['rate_limit']>> = {},
): ApiInfo {
  const requests = status.requests_today ?? 0;
  return {
    id: kind,
    kind,
    label,
    role,
    opt_in: false,
    terms: null,
    configured: false,
    key_present: false,
    mailto: null,
    enabled: true,
    ready: true,
    accepts_key: false,
    accepts_mailto: false,
    usage_today: requests,
    daily_limit: null,
    credits: null,
    ...extra,
    rate_limit: {
      service: kind,
      state: requests > 0 ? 'ok' : 'idle',
      requests_today: requests,
      rate_limited_today: 0,
      errors_today: 0,
      interval_s: interval,
      ...status,
    },
  };
}

export const apis: ApiInfo[] = [
  literatureApi(
    'openalex',
    'OpenAlex',
    'source',
    0.15,
    { configured: true, mailto: 'me@example.edu', accepts_key: true, key_optional: true, accepts_mailto: true, credits: { used: 1240, remaining: 98760, limit: 100000 } },
    { requests_today: 312, credits_used: 1240, credits_remaining: 98760, credits_limit: 100000 },
  ),
  literatureApi('crossref', 'Crossref', 'source', 0.1, { configured: true, mailto: 'me@example.edu', accepts_mailto: true }, { requests_today: 61 }),
  literatureApi('arxiv', 'arXiv', 'source', 3, {}, { requests_today: 58 }),
  literatureApi('dblp', 'dblp', 'source', 1),
  literatureApi(
    'openreview',
    'OpenReview',
    'source',
    3,
    {},
    { state: 'backing_off', requests_today: 14, rate_limited_today: 1, retry_after_s: 42, until: '2026-11-27T10:16:00Z', last_limited_at: '2026-11-27T10:15:18Z' },
  ),
  literatureApi('europepmc', 'Europe PMC (PubMed)', 'source', 0.5, {}, { requests_today: 9, remaining: 18, limit: 20, window_s: 60 }),
  literatureApi('semantic_scholar', 'Semantic Scholar', 'source', 3, { opt_in: true, terms: 'non_commercial', enabled: false, ready: false, accepts_key: true, key_optional: true }, { state: 'off' }),
  literatureApi('doi', 'doi.org (DOI registration agencies)', 'helper', 0.5, {}, { requests_today: 3 }),
  literatureApi('datacite', 'DataCite', 'helper', 0.5),
  literatureApi('opencitations', 'OpenCitations', 'helper', 1, { accepts_key: true, key_optional: true }),
  // no e-mail of its own: it uses the one of the Crossref / OpenAlex entries
  literatureApi('unpaywall', 'Unpaywall', 'helper', 1, { accepts_mailto: true, mailto_required: true, mailto_effective: 'me@example.edu', daily_limit: 100000 }),
];

/** `GET /compute/backends`: this computer + one SSH GPU server (execution is planned, not built). */
export const computeBackends: ComputeBackend[] = [
  { id: 'local', kind: 'local', builtin: true, configured: false, execution: 'planned', is_default: true },
  {
    id: 'gpu-box',
    kind: 'ssh',
    label: 'Lab A100',
    host: 'gpu-box.lab.example.edu',
    user: 'alice',
    port: 22,
    jump_host: null,
    identity_file: '~/.ssh/id_ed25519',
    remote_workdir: '/scratch/alice/orange',
    builtin: false,
    configured: true,
    execution: 'planned',
    is_default: false,
  },
];

/** Runs imported from the GPU server (`GET …/runs`), one of them for P0001's paper. */
export const runs: RunSummary[] = [
  {
    id: 'R0003',
    experiment_id: 'E0001',
    point_id: 'P0001',
    dir: 'experiments/E0001-fno-surrogate/runs/R0003',
    origin: 'import',
    status: 'succeeded',
    exit_code: 0,
    started_at: '2026-11-27T09:00:00Z',
    ended_at: '2026-11-27T10:15:00Z',
    backend_id: 'gpu-box',
    backend_host: 'gpu-box.lab.example.edu',
    provenance: 'complete',
    missing_provenance: [],
    seeds: { seed: 1 },
    labels: { variant: 'paris' },
    metrics: { mae: 0.042 },
    cost: { amount: 6.4, currency: 'CNY', gpu_hours: 1.25 },
    ledger_count: 1,
    mark: 'for_paper',
    mark_reason: null,
    imported_at: '2026-11-27T10:30:00Z',
    revision: 1,
    citable: true,
  },
  {
    id: 'R0002',
    experiment_id: 'E0001',
    point_id: 'P0001',
    dir: 'experiments/E0001-fno-surrogate/runs/R0002',
    origin: 'import',
    status: 'succeeded',
    exit_code: 0,
    started_at: '2026-11-26T08:00:00Z',
    ended_at: '2026-11-26T11:20:00Z',
    backend_id: 'gpu-box',
    backend_host: 'gpu-box.lab.example.edu',
    provenance: 'complete',
    missing_provenance: [],
    seeds: { seed: 2 },
    labels: {},
    metrics: { rel_l2: 0.0123, speedup: 412.5 },
    cost: { amount: 12.5, currency: 'CNY', gpu_hours: 3.33 },
    ledger_count: 2,
    mark: 'for_paper',
    mark_reason: null,
    imported_at: '2026-11-26T12:00:00Z',
    revision: 1,
    citable: true,
  },
  {
    id: 'R0001',
    experiment_id: 'E0001',
    point_id: 'P0001',
    dir: 'experiments/E0001-fno-surrogate/runs/R0001',
    origin: 'import',
    status: 'failed',
    exit_code: 1,
    started_at: null,
    ended_at: null,
    backend_id: null,
    backend_host: null,
    provenance: 'partial',
    missing_provenance: ['git_commit', 'seeds'],
    seeds: {},
    labels: {},
    metrics: { rel_l2: 0.31 },
    ledger_count: 1,
    mark: 'void',
    mark_reason: 'wrong boundary conditions',
    imported_at: '2026-11-25T18:00:00Z',
    revision: 1,
    citable: false,
  },
];

/** Automatic snapshots (`GET …/history`), newest first, with varied structured reasons + one user commit. */
export const historyEntries: SnapshotEntry[] = [
  {
    commit: 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678',
    short: 'a1b2c3d',
    at: '2026-11-27T07:58:00+00:00',
    subject: 'Orange snapshot: job J0002 completed, paper W0001 built',
    author_name: 'Orange',
    by_orange: true,
    reasons: [
      { kind: 'job', subject: 'J0002', value: 'completed' },
      { kind: 'paper_built', subject: 'W0001' },
    ],
  },
  {
    commit: 'e4f5a6b7c8d90123456789abcdef0123456789ab',
    short: 'e4f5a6b',
    at: '2026-11-26T18:10:00+00:00',
    subject: 'Orange snapshot: P0006 changed, run R0002 marked for_paper',
    author_name: 'Orange',
    by_orange: true,
    reasons: [
      { kind: 'point', subject: 'P0006' },
      { kind: 'run_marked', subject: 'R0002', value: 'for_paper' },
    ],
  },
  {
    commit: '9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d',
    short: '9c8d7e6',
    at: '2026-11-26T12:00:00+00:00',
    subject: 'Add baseline FEM plate notes',
    author_name: 'Alice Researcher',
    by_orange: false,
    reasons: [],
  },
  {
    commit: '1234abc5678def901234567890abcdef12345678',
    short: '1234abc',
    at: '2026-11-25T19:50:00+00:00',
    subject: 'Orange snapshot: research direction set',
    author_name: 'Orange',
    by_orange: true,
    reasons: [{ kind: 'direction' }],
  },
];

export const rollbackChangedFiles: RollbackChangedFile[] = [
  { status: 'revert', path: 'points/P0006.md' },
  { status: 'restore', path: 'notes/ablation-plan.md' },
  { status: 'remove', path: 'papers/W0001/sections/method.tex' },
];

// -- privacy & permissions (plan §5.18, D1′) ----------------------------------------------------

export const dataflow: DataFlowReport = {
  workspace: WS_ID,
  scope: 'project',
  external_search: 'keywords_only',
  local_models_only: false,
  zdr_only: false,
  telemetry: 'none',
  crash_reports: false,
  entries: [
    {
      feature: 'model.orchestrator',
      group: 'models',
      role: 'orchestrator',
      endpoints: ['api.anthropic.com', 'api.deepseek.com'],
      sends: ['project_text'],
      when: 'when_you_chat',
      status: 'active',
      models: [
        { ref: 'anthropic:claude-sonnet-4-5-20250929', provider: 'anthropic', position: 'primary', hosts: ['api.anthropic.com'], locality: 'remote', configured: true, enabled: true, zero_data_retention: false, zdr: false, data_policy: { basis: 'vendor_policy', training_use: 'no', retention: '30 days', source_url: 'https://www.anthropic.com/legal/commercial-terms', checked_at: '2026-11-01' } },
        { ref: 'deepseek:deepseek-reasoner-v3.2', provider: 'deepseek', position: 'fallback', hosts: ['api.deepseek.com'], locality: 'remote', configured: true, enabled: true, zero_data_retention: false, zdr: false, data_policy: { basis: 'vendor_policy', training_use: 'unknown', source_url: 'https://cdn.deepseek.com/policies/en-US/deepseek-privacy-policy.html', checked_at: '2026-12-27' } },
      ],
      detail: {},
    },
    {
      feature: 'model.explorer',
      group: 'models',
      role: 'explorer',
      endpoints: ['api.deepseek.com', 'dashscope.aliyuncs.com'],
      sends: ['project_text'],
      when: 'while_jobs_run',
      status: 'active',
      models: [
        { ref: 'deepseek:deepseek-v3.2', provider: 'deepseek', position: 'primary', hosts: ['api.deepseek.com'], locality: 'remote', configured: true, enabled: true, zero_data_retention: false, zdr: false },
        { ref: 'qwen:qwen3-max-2025-09-23', provider: 'qwen', position: 'fallback', hosts: ['dashscope.aliyuncs.com'], locality: 'remote', configured: true, enabled: true, zero_data_retention: false, zdr: false },
      ],
      detail: {},
    },
    { feature: 'model.reviewer', group: 'models', role: 'reviewer', endpoints: [], sends: ['project_text'], when: 'while_jobs_run', status: 'off', reason: 'not_routed', models: [], detail: {} },
    {
      feature: 'model.embedder',
      group: 'knowledge',
      role: 'embedder',
      endpoints: ['127.0.0.1'],
      sends: ['knowledge_text'],
      when: 'knowledge',
      status: 'active',
      models: [{ ref: 'ollama:bge-m3', provider: 'ollama', position: 'primary', hosts: ['127.0.0.1'], locality: 'this_machine', configured: true, enabled: true, zero_data_retention: false, zdr: true, data_policy: { basis: 'local_inference', training_use: 'no' } }],
      detail: { local: true },
    },
    { feature: 'literature.search.openalex', group: 'literature', endpoints: ['api.openalex.org'], sends: ['keywords'], when: 'while_jobs_run', status: 'active', contact_email: true, models: [], detail: {} },
    { feature: 'literature.semantic_search', group: 'literature', endpoints: ['api.openalex.org'], sends: ['abstract_text'], when: 'while_jobs_run', status: 'off', reason: 'needs_full', models: [], detail: {} },
    { feature: 'venues.facts', group: 'venues', endpoints: ['api.crossref.org', 'doaj.org'], sends: ['venue_names'], when: 'during_verification', status: 'active', models: [], detail: {} },
    { feature: 'telemetry.usage', group: 'telemetry', endpoints: [], sends: ['nothing'], when: 'never', status: 'off', reason: 'zero_telemetry', models: [], detail: {} },
    { feature: 'telemetry.crash_reports', group: 'telemetry', endpoints: [], sends: ['nothing'], when: 'never', status: 'off', reason: 'crash_reports_off', models: [], detail: {} },
  ],
};

export const crashReports: CrashReport[] = [
  {
    id: '3f9a0c1b2d4e',
    created_at: '2026-11-27T08:12:00Z',
    orange_version: '0.1.0',
    python_version: '3.12.7',
    os: 'Darwin 25.1',
    machine: 'arm64',
    exception_type: 'KeyError',
    error_code: null,
    causes: ['ValueError'],
    where: { kind: 'job', job_kind: 'explore' },
    frames: [
      { module: 'orange_core.explore.pipelines', function: 'explore_pipeline', line: 812 },
      { module: 'orange_core.points.service', function: 'record_scores', line: 455 },
    ],
  },
];

/** `tool_table` of the default policy for the chat role (orange_capabilities.permissions). */
export const permissionTools: PermissionToolRow[] = [
  { name: 'list_points', group: 'points', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'get_point', group: 'points', action: 'read', side_effects: false, requires_approval: false, resource: 'arg:point_id', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'add_point', group: 'points', action: 'edit', side_effects: true, requires_approval: false, resource: 'new', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'deny', bypass: 'allow' } },
  { name: 'update_point', group: 'points', action: 'edit', side_effects: true, requires_approval: true, resource: 'arg:point_id', decision: 'ask', decisions: { default: 'ask', accept_edits: 'allow', read_only: 'deny', bypass: 'allow' } },
  { name: 'request_verification', group: 'points', action: 'edit', side_effects: true, requires_approval: false, resource: 'arg:point_id', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'deny', bypass: 'allow' } },
  { name: 'list_open_questions', group: 'questions', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'search_literature', group: 'literature', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'verify_reference', group: 'literature', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'get_work', group: 'literature', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'search_knowledge', group: 'knowledge', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'grep_knowledge', group: 'knowledge', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'list_venue_profiles', group: 'venues', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'get_venue_profile', group: 'venues', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'get_targets', group: 'venues', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'lookup_venue_rank', group: 'venues', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'get_direction', group: 'direction', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'list_jobs', group: 'jobs', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
  { name: 'start_exploration', group: 'jobs', action: 'run', side_effects: true, requires_approval: true, resource: 'explore', decision: 'ask', decisions: { default: 'ask', accept_edits: 'ask', read_only: 'deny', bypass: 'allow' } },
  { name: 'budget_summary', group: 'budget', action: 'read', side_effects: false, requires_approval: false, resource: '*', decision: 'allow', decisions: { default: 'allow', accept_edits: 'allow', read_only: 'allow', bypass: 'allow' } },
];


points.push(
  point({
    id: 'P0011',
    origin: 'agent',
    title: 'Sensor-dropout robust operator learning for fatigue crack growth',
    status: 'verified',
    evidence_type: 'reasoning',
    composite: 68,
    cost_usd: 1.46,
    hypothesis: 'A sensor-dropout curriculum preserves the accuracy gain of a physics-constrained FNO when only four strain gauges remain.',
    revision: 3,
    reasoning_reviews: [
      {
        model: 'anthropic:claude-sonnet-4-5-20250929',
        family: 'claude',
        passed: true,
        rationale: 'The comparison isolates sensor dropout from the physics residual and keeps the baseline architecture fixed.',
      },
      {
        model: 'deepseek:deepseek-v3.2',
        family: 'deepseek',
        passed: true,
        rationale: 'The failure modes are actionable without changing the central hypothesis.',
      },
    ],
    reasoning_check: {
      rule: 'defects-1',
      outcome: 'passed',
      defects: [
        reviewDefect({
          id: 'D1',
          severity: 'fatal',
          kind: 'premise_contradicted',
          statement: 'Four collinear gauges cannot identify the crack-length field claimed by the hypothesis.',
          proof: 'With all four gauges on one straight line, two mirrored crack paths produce the same strain readings but different lengths.',
          repair: 'Report the result only for the gauge layouts used in the evaluation.',
          raised_by: ['claude'],
          check: {
            model: 'deepseek:deepseek-v3.2',
            family: 'deepseek',
            verdict: 'does_not_hold',
            reasoning: 'The mirrored paths do not share every residual term in the stated observation model, so the derivation does not establish identical readings.',
            repair: '',
          },
        }),
        reviewDefect({
          id: 'D2',
          kind: 'control',
          statement: 'The dropout ablation does not separate curriculum effects from random sensor selection.',
          repair: 'Repeat the same held-out layouts with and without the dropout curriculum over three seeds.',
          raised_by: ['deepseek'],
        }),
        reviewDefect({
          id: 'D3',
          kind: 'wording',
          statement: 'The claimed gain does not say whether it is relative to the mean of the three seeds.',
          note: 'no_repair',
          raised_by: ['claude', 'deepseek'],
          done: true,
        }),
      ],
      counterexamples: [
        {
          family: 'claude',
          case: 'A crack passes directly between two gauges while the measured strain stays below the noise floor.',
          effect: 'narrows',
        },
      ],
    },
  }),
  point({
    id: 'P0012',
    origin: 'agent',
    title: 'Fourier operator surrogate for the standard elasticity benchmark',
    status: 'rejected',
    evidence_type: 'reasoning',
    composite: 31,
    cost_usd: 1.04,
    hypothesis: 'The standard FNO architecture solves the existing 2D linear-elasticity benchmark without modification.',
    reasoning_reviews: [
      {
        model: 'anthropic:claude-sonnet-4-5-20250929',
        family: 'claude',
        passed: false,
        rationale: 'The named prior work already reports this exact operator and benchmark pairing.',
      },
      {
        model: 'deepseek:deepseek-v3.2',
        family: 'deepseek',
        passed: false,
        rationale: 'The contribution is indistinguishable from the cited result.',
      },
    ],
    reasoning_check: {
      rule: 'defects-1',
      outcome: 'failed',
      defects: [
        reviewDefect({
          id: 'D1',
          severity: 'fatal',
          kind: 'already_done',
          statement: 'The proposed contribution is already reported by the Fourier Neural Operator work.',
          proof: 'The cited work introduces the same FNO surrogate and evaluates it on the same 2D elasticity problem named in the card.',
          work_key: 'arxiv:2010.08895',
          quote: 'We propose the Fourier neural operator and show its effectiveness on a two-dimensional linear elasticity problem.',
          raised_by: ['claude', 'deepseek'],
          note: 'raised_by_two',
          check: {
            model: 'qwen:qwen3-max-2025-09-23',
            family: 'qwen',
            verdict: 'holds',
            reasoning: 'The quotation and the benchmark description match the contribution without leaving a distinct research delta.',
            repair: '',
          },
          state: 'fatal',
        }),
      ],
      counterexamples: [],
    },
  }),
  point({
    id: 'P0013',
    origin: 'agent',
    title: 'Adaptive resolution scheduling for nonlinear fracture operators',
    status: 'inconclusive',
    evidence_type: 'reasoning',
    composite: 44,
    cost_usd: 1.19,
    hypothesis: 'Adaptive mesh scheduling lowers nonlinear fracture simulation cost while preserving the accuracy of a fixed fine mesh.',
    reasoning_reviews: [
      {
        model: 'anthropic:claude-sonnet-4-5-20250929',
        family: 'claude',
        passed: false,
        rationale: 'The comparison may be unable to distinguish scheduler gains from a changed physical solution.',
      },
      {
        model: 'deepseek:deepseek-v3.2',
        family: 'deepseek',
        passed: false,
        rationale: 'The available derivation does not settle whether the scheduled mesh solves the same equations.',
      },
    ],
    reasoning_check: {
      rule: 'defects-1',
      outcome: 'undecided',
      defects: [
        reviewDefect({
          id: 'D1',
          severity: 'fatal',
          kind: 'test_cannot_tell',
          statement: 'The planned comparison cannot distinguish a faster solver from a solver that changes the physical problem.',
          proof: 'Both an accurate fixed-mesh solution and an arbitrarily coarse solution can be cheaper than the baseline, so cost alone gives the same outcome under either hypothesis.',
          raised_by: ['claude'],
          check: {
            model: 'deepseek:deepseek-v3.2',
            family: 'deepseek',
            verdict: 'cannot_tell',
            reasoning: 'The card does not include the proposed residual comparison, so the available text is insufficient to settle this claim.',
            repair: '',
          },
          state: 'undecided',
        }),
      ],
      counterexamples: [],
    },
  }),
);
