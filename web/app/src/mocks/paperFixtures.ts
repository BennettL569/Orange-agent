/**
 * Paper projects of the mock backend (docs/dev/WRITING.md): one paper in revision with a build, a
 * self-check round, a proposed reference and AI-use entries, and one whose outline waits for the user.
 * Shapes follow `orange_core.papers` (`PaperService.detail`, `outline_view`, `review_round` …).
 */
import type {
  AiUseView,
  CiteReport,
  CiteSupportView,
  LintReport,
  OutlineView,
  PaperDetail,
  PaperAuthorNames,
  PaperFormatView,
  PaperGate,
  PaperSection,
  PaperStatus,
  PaperUserAction,
  ReviewRoundDetail,
  ReviewRoundSummary,
} from '@orange/sdk';

/** User actions per status (`orange_core.papers.states.allowed_actions` over the user actions). */
export const PAPER_ACTIONS: Record<PaperStatus, PaperUserAction[]> = {
  draft: ['archive', 'cancel', 'confirm_outline'],
  outline_pending: ['archive', 'cancel', 'confirm_outline'],
  outline_confirmed: ['archive', 'cancel'],
  drafting: ['archive', 'cancel'],
  built: ['archive', 'cancel', 'mark_submittable'],
  reviewing: ['archive', 'cancel'],
  revising: ['archive', 'cancel', 'mark_submittable'],
  submittable: ['archive', 'cancel', 'reopen'],
  cancelled: ['archive', 'resume'],
  archived: ['restore'],
};

const USER = { kind: 'user', id: 'web' } as const;
const SYSTEM = { kind: 'system', id: 'orange' } as const;
const agent = (id: string) => ({ kind: 'agent', id }) as const;

/** Everything the mock knows about one paper besides its detail. */
export interface MockPaper {
  detail: PaperDetail;
  outline: string;
  /** The scaffold `create` wrote (outline.md still equal to it: nothing to confirm). */
  scaffold?: string;
  questionId: string | null;
  /** `link`: the file is a link in the paper folder (the server refuses it: 422 `papers.file_link`). */
  sections: (PaperSection & { text: string; link?: boolean })[];
  gates: PaperGate[];
  lint: LintReport;
  cite: CiteReport;
  aiUse: AiUseView;
  buildLog: string | null;
  /** A build of the paper is running (its partial log is not served). */
  buildRunning?: boolean;
  reviews: ReviewRoundDetail[];
  citeSupport: CiteSupportView;
}

const W1 = 'papers/W0001-ccf-b';

const outlineW1 = `# Physics-consistent neural operators for fatigue crack growth {#outline}

**Main message.** A neural operator constrained by Paris' law predicts crack growth from sparse strain gauges.

## Introduction {#introduction}
- Goal: motivate monitoring with few sensors.
- Claims: C1, C2

## Claims
- **C1** (quantitative): the operator lowers the prediction error against the FNO baseline — support: \`\\ov{R0003.mae.test.s1}\`
- **C2** (comparative, weakened): it generalises to unseen loading spectra.
`;

/** `PaperDetail.author_names` of a paper whose venue says nothing about them. */
export const AUTHOR_NAMES: PaperAuthorNames = {
  setting: 'auto',
  venue: null,
  blind: false,
  case: 'printed',
  accepted: false,
  outdated: false,
  acknowledgements_left_out: false,
};

/** `PaperDetail.format` of a build without facts: what the other views start from. */
export const NO_BUILD_FACTS: PaperFormatView = {
  verdict: 'outdated',
  state: 'not_compared',
  venue: null,
  limit: null,
  own_limit: false,
  profile_limit: null,
  counts: null,
  template: 'article-en',
  template_name: 'General article',
  template_layer: 'builtin',
};

const outlineW2 = `# Graph surrogates for topology optimisation {#outline}

**Main message.** A graph neural surrogate keeps manufacturability constraints during optimisation.

## Introduction {#introduction}
- Goal: why surrogates fail under manufacturing constraints.

## Method {#method}
- Message passing on the design mesh; constraint layer.
`;

const sectionText = (title: string, body: string) => `\\section{${title}}\n${body}\n`;

export function createMockPapers(): MockPaper[] {
  const w1: MockPaper = {
    detail: {
      id: 'W0001',
      dir: W1,
      title: 'Physics-consistent neural operators for fatigue crack growth',
      type: 'empirical',
      paper_language: 'en',
      venue: 'ccf-b',
      template: 'article-en',
      points: ['P0001'],
      experiments: ['E0001'],
      runs: [],
      authors: 1,
      status: 'revising',
      status_before: null,
      review_round: 1,
      sections_written: ['abstract', 'introduction', 'method', 'experiments', 'related-work', 'conclusion'],
      ai_use_entries: 3,
      reference_proposals: [
        {
          id: 'RP1',
          description: 'neural operator Paris law crack growth',
          reason: 'prior work on physics-constrained crack growth surrogates',
          section: 'related-work',
          job_id: 'J0011',
          status: 'pending',
          candidates: [
            { key: 'doi:10.1016/j.ijfatigue.2024.108123', title: 'Physics-guided operator learning for fatigue crack growth', year: 2024, venue: 'International Journal of Fatigue', authors: ['Chen, L.', 'Wang, Y.'], doi: '10.1016/j.ijfatigue.2024.108123' },
            { key: 'arxiv:2402.01234', title: 'Sparse-sensor crack monitoring with neural operators', year: 2024, venue: 'arXiv', authors: ['Kim, S.'], arxiv: '2402.01234' },
          ],
          citekey: null,
        },
        { id: 'RP0', description: 'Fourier neural operator', reason: '', section: 'related-work', status: 'accepted', candidates: [], citekey: 'li2021fourier', accepted: 1 },
      ],
      last_build: {
        ok: true,
        stage: 'done',
        engine: 'texlive',
        program: 'pdflatex',
        template: 'article-en',
        bibliography: 'natbib',
        errors: 0,
        warnings: 1,
        pages: 9,
        pdf: `${W1}/build/main.pdf`,
        duration_ms: 14200,
        undefined_citations: 0,
        undefined_references: 0,
        issues: [
          { severity: 'warning', stage: 'prepare', code: 'unsourced_number', file: `${W1}/sections/experiments.tex`, line: 14, column: 22, token: '72.4', key: 'R0003.mae.test.s1', detail: 'text' },
        ],
        at: '2026-11-28T10:05:00Z',
      },
      toml_file_sha256: 'c'.repeat(64),
      page_limit: { pages: null, counts: null, own: false },
      format: {
        ...NO_BUILD_FACTS,
        verdict: 'no_limit',
        venue: { id: 'ccf-b', name: 'CCF-B AI / ML conferences' },
        counted: 7,
        pages: { total: 9, main: 7, with_references: 8, text_end: 7, used: 0.412, used_percent: 40, columns: 1 },
        issues: [
          { code: 'too_wide', kind: 'table', number: '2', what: 'Error of all variants', file: `${W1}/sections/experiments.tex`, line: 21, mm: 14.1 },
          { code: 'too_wide', kind: 'paragraph', what: 'The operator is trained on the mesh of …', file: `${W1}/sections/method.tex`, line: 31, mm: 3.2 },
        ],
        more: 0,
        unchecked: [],
      },
      author_names: { ...AUTHOR_NAMES, venue: 'CCF-B AI / ML conferences' },
      last_word: {
        ok: true,
        stage: 'done',
        file: `${W1}/export/W0001.docx`,
        sha256: 'a'.repeat(64),
        bytes: 12345,
        pandoc_version: '3.9.0.2',
        csl: 'chicago-author-date',
        reference_doc: 'default',
        figure_converter: 'pdftocairo',
        sources_sha256: 'b'.repeat(64),
        equations: 2,
        figures: 1,
        tables: 1,
        cited: ['li2021fourier'],
        layout_ignored: 3,
        timed_out: false,
        duration_ms: 1200,
        errors: 0,
        warnings: 1,
        issues: [
          { severity: 'warning', stage: 'word', code: 'figure_option_ignored', token: 'figures/chart.pdf', detail: 'trim=1 2 3 4', file: `${W1}/sections/experiments.tex`, line: 9 },
        ],
        at: '2026-11-28T10:06:00Z',
      },
      last_review: {
        round: 1,
        job_id: 'J0012',
        blockers: 1,
        majors: 1,
        minors: 1,
        open_blockers: ['K1'],
        accepted: [],
        accepted_reason: null,
        at: '2026-11-28T10:30:00Z',
      },
      review_waived: null,
      last_lint: { ok: false, findings: 1, raw_numbers: 1, files: 6, at: '2026-11-28T10:05:00Z' },
      last_cite_check: { ok: true, errors: 0, warnings: 1, todos: 1, cited: 4, at: '2026-11-28T10:05:00Z' },
      history: [
        { seq: 11, ts: '2026-11-28T09:00:00Z', type: 'created', actor: USER, data: { venue: 'ccf-b', type: 'empirical' } },
        { seq: 12, ts: '2026-11-28T09:02:00Z', type: 'outline_proposed', actor: agent('outliner'), data: {} },
        { seq: 13, ts: '2026-11-28T09:02:01Z', type: 'status_changed', actor: agent('outliner'), data: { from: 'draft', to: 'outline_pending', action: 'propose_outline' } },
        { seq: 14, ts: '2026-11-28T09:10:00Z', type: 'outline_confirmed', actor: USER, data: {} },
        { seq: 15, ts: '2026-11-28T09:10:00Z', type: 'status_changed', actor: USER, data: { from: 'outline_pending', to: 'outline_confirmed', action: 'confirm_outline' } },
        { seq: 16, ts: '2026-11-28T09:20:00Z', type: 'section_written', actor: agent('section_writer'), data: { section: 'introduction', job_id: 'J0011' } },
        { seq: 17, ts: '2026-11-28T09:40:00Z', type: 'references_proposed', actor: agent('section_writer'), data: { job_id: 'J0011', count: 2 } },
        { seq: 18, ts: '2026-11-28T10:05:00Z', type: 'built', actor: SYSTEM, data: { ok: true, stage: 'done', errors: 0, warnings: 1, pages: 9 } },
        { seq: 19, ts: '2026-11-28T10:30:00Z', type: 'reviewed', actor: SYSTEM, data: { round: 1, blockers: 1, majors: 1, minors: 1 } },
        { seq: 20, ts: '2026-11-28T10:30:01Z', type: 'status_changed', actor: SYSTEM, data: { from: 'reviewing', to: 'revising', action: 'finish_review' } },
      ],
      created_at: '2026-11-28T09:00:00Z',
      updated_at: '2026-11-28T10:30:01Z',
      revision: 20,
      toml: { title: 'Physics-consistent neural operators for fatigue crack growth', authors: [{ name: 'Ada Lovelace' }], sections: ['abstract', 'introduction', 'related-work', 'method', 'experiments', 'conclusion'] },
      files: { 'paper.toml': true, 'outline.md': true, 'orange-values.tex': true, 'library.bib': true, 'disclosure.tex': true, 'main.tex': true, 'ai-use.jsonl': true, 'build/main.pdf': true, 'export/W0001.docx': true },
      actions: PAPER_ACTIONS.revising,
    },
    outline: outlineW1,
    questionId: null,
    sections: [
      ['abstract', 'Abstract', 'We predict crack growth from sparse strain gauges.'],
      ['introduction', 'Introduction', 'Fatigue cracks grow slowly [@li2021fourier].'],
      ['related-work', 'Related work', 'Neural operators \\todo{citation needed: physics-constrained surrogates}.'],
      ['method', 'Method', 'The operator obeys Paris\' law.'],
      ['experiments', 'Experiments', 'The error drops to \\ov{R0003.mae.test.s1}; the baseline reaches 72.4.'],
      ['conclusion', 'Conclusion', 'Limitations: one alloy only.'],
    ].map(([name, title, body]) => ({
      name: name!,
      kind: 'section' as const,
      file: `${W1}/sections/${name}.tex`,
      exists: true,
      written_by_orange: true,
      bytes: 120,
      sha256: `sha-${name}`,
      text: sectionText(title!, body!),
    })),
    gates: [
      { gate: 'lint_numbers', count: 1 },
      { gate: 'todos', count: 1 },
      { gate: 'review_blockers', count: 1, round: 1, items: ['K1'] },
    ],
    lint: {
      ok: false,
      files: [`${W1}/sections/abstract.tex`, `${W1}/sections/experiments.tex`],
      findings: [{ file: `${W1}/sections/experiments.tex`, line: 2, column: 52, code: 'unsourced_number', number: '72.4', context: 'text', suggestion: null }],
      raw: [{ file: `${W1}/sections/method.tex`, line: 7, column: 12, text: '0.001' }],
      keys_used: ['R0003.mae.test.s1'],
    },
    cite: {
      ok: true,
      submittable: false,
      files: [`${W1}/sections/introduction.tex`, `${W1}/sections/related-work.tex`],
      cited: ['li2021fourier', 'lu2021learning'],
      bib_keys: ['li2021fourier', 'lu2021learning'],
      findings: [
        { file: `${W1}/sections/related-work.tex`, line: 2, column: 18, code: 'todo', severity: 'todo' },
        { file: `${W1}/sections/introduction.tex`, line: 2, column: 30, code: 'retraction_unknown', severity: 'warning', citekey: 'lu2021learning' },
      ],
      errors: 0,
      warnings: 1,
      todos: 1,
      bib: `${W1}/library.bib`,
    },
    aiUse: {
      paper: 'W0001',
      file: `${W1}/ai-use.jsonl`,
      items: [
        { id: 'aiu_1', target: 'outline', ref: 'outline.md', model: 'demo:deepseek-chat', prompt_id: 'outliner.outline', prompt_version: '1', date: '2026-11-28', action: 'generated' },
        { id: 'aiu_2', target: 'section', ref: 'sections/introduction.tex', model: 'demo:deepseek-chat', prompt_id: 'section_writer.write', prompt_version: '1', date: '2026-11-28', action: 'generated' },
        { id: 'aiu_3', target: 'section', ref: 'sections/method.tex', model: 'demo:deepseek-chat', prompt_id: 'section_writer.revise', prompt_version: '1', date: '2026-11-28', action: 'revised' },
      ],
      disclosure: {
        include: true,
        required: true,
        placements: ['dedicated_section', 'submission_form'],
        in_paper: ['dedicated_section'],
        outside: ['submission_form'],
        recorded: true,
        needs_statement: false,
        text: 'The authors used demo:deepseek-chat to draft the outline and the section “Introduction” and to revise the section “Method”. Generative AI tools are not authors of this work.',
      },
      submission_file: `${W1}/submission/ai-disclosure.txt`,
    },
    buildLog: 'This is pdfTeX, Version 3.141592653-2.6-1.40.26 (TeX Live 2026)\n(./main.tex\nOverfull \\hbox (3.2pt too wide) in paragraph at lines 31--33\n)\nOutput written on main.pdf (9 pages).\n',
    reviews: [
      {
        kind: 'pre_submission_self_check',
        paper_id: 'W0001',
        round: 1,
        job_id: 'J0012',
        created_at: '2026-11-28T10:30:00Z',
        reviewers: {
          methods: { status: 'ok', model: 'demo:gpt', summary: 'One run only.' },
          citations: { status: 'ok', model: 'demo:claude', summary: 'Citations mostly fit.' },
        },
        hidden_text: { pieces: {} },
        items: [
          {
            id: 'K1',
            origin: 'check',
            severity: 'blocker',
            section: 'related-work',
            quote: '',
            quote_found: false,
            issue: 'A citation or a number is still marked as needed (\\todo).',
            evidence: ['line:41'],
            required_change: 'Add the missing reference.',
            code: 'todo_left',
            args: {},
          },
          {
            id: 'M1',
            origin: 'methods',
            severity: 'major',
            section: 'experiments',
            quote: 'The error drops to',
            quote_found: true,
            issue: 'Only one seed: the spread over seeds is not reported.',
            evidence: ['ledger:R0003.mae.test.s1', 'line:12'],
            required_change: 'Report the spread over at least three seeds.',
          },
          {
            id: 'C1',
            origin: 'citations',
            severity: 'minor',
            proposed_severity: 'major',
            downgraded: 'quote_not_found',
            section: 'introduction',
            quote: 'cracks grow fast',
            quote_found: false,
            issue: 'The cited work does not support this sentence.',
            evidence: ['cite:li2021fourier'],
            required_change: 'Cite a fatigue study instead.',
          },
        ],
        checklist: [{ item: 'fair_baseline', verdict: 'pass', note: 'Same budget for the FNO baseline.' }],
        dropped: [],
        dir: `${W1}/reviews/round-1`,
        markdown: '# Pre-submission self-check, round 1\n',
        response: {
          sections: [{ section: 'experiments', status: 'revised', responses: [{ item_id: 'M1', action: 'changed', change: 'Added the spread over three seeds.' }] }],
          unassigned: ['K1'],
        },
        accepted: [],
        latest: true,
      },
    ],
    citeSupport: {
      report: {
        schema_version: 1,
        kind: 'citation_support_check',
        paper_id: 'W0001',
        job_id: 'J0015',
        created_at: '2026-11-28T11:00:00Z',
        prompt_ref: 'citation_reviewer.support@1#deadbeef',
        counts: {
          supported: 1,
          partly_supported: 1,
          contradicted: 1,
          not_found: 2,
          cannot_check: 1,
        },
        weak: 1,
        lowered: 1,
        pairs: 6,
        skipped: 0,
        calls: 6,
        cached: 0,
        items: [
          {
            id: 'S1',
            citekey: 'li2021fourier',
            title: 'Fourier Neural Operator',
            file: 'sections/introduction.tex',
            line: 14,
            section: 'introduction',
            sentence: 'The baseline diverges on all regular grids [@li2021fourier].',
            verdict: 'contradicted',
            basis: 'fulltext',
            quote: 'The operator converges across regular grid resolutions.',
            explanation: 'Stored passage reports convergence, not divergence [link](https://example.invalid) <script>alert(1)</script>.',
            reason: null,
            weak_reason: null,
            proposed_verdict: null,
            model: 'demo:claude',
            cached: false,
            key: '1'.repeat(64),
          },
          {
            id: 'S2',
            citekey: 'paris1963',
            title: 'Critical Analysis of Crack Propagation Laws',
            file: 'sections/method.tex',
            line: 22,
            section: 'method',
            sentence: 'The exponent is strictly bounded above by two [@paris1963].',
            verdict: 'not_found',
            basis: 'fulltext',
            quote: '',
            explanation: 'No retrieved full-text passage states an upper bound of two.',
            reason: null,
            weak_reason: null,
            proposed_verdict: null,
            model: 'demo:claude',
            cached: false,
            key: '2'.repeat(64),
          },
          {
            id: 'S3',
            citekey: 'gauge2024',
            title: 'Sparse Strain Monitoring',
            file: 'sections/method.tex',
            line: 30,
            section: 'method',
            sentence: 'Four gauges eliminate estimation error completely [@gauge2024].',
            verdict: 'partly_supported',
            basis: 'fulltext',
            quote: 'Four gauges lower estimation error under steady loading.',
            explanation: 'The cited work hedges to steady loading and lower error, not zero error.',
            reason: null,
            weak_reason: null,
            proposed_verdict: null,
            model: 'demo:claude',
            cached: false,
            key: '3'.repeat(64),
          },
          {
            id: 'S4',
            citekey: 'abstractonly2025',
            title: 'Abstract-only Baseline',
            file: 'sections/related-work.tex',
            line: 9,
            section: 'related-work',
            sentence: 'They use a cubic warm-up schedule [@abstractonly2025].',
            verdict: 'not_found',
            basis: 'abstract',
            quote: '',
            explanation: 'The abstract does not mention a warm-up schedule.',
            reason: null,
            weak_reason: 'abstract_only',
            proposed_verdict: null,
            model: 'demo:claude',
            cached: false,
            key: '4'.repeat(64),
          },
          {
            id: 'S5',
            citekey: 'unquoted2025',
            title: 'Unquoted Work',
            file: 'sections/experiments.tex',
            line: 18,
            section: 'experiments',
            sentence: 'The solver runs in linear time [@unquoted2025].',
            verdict: 'cannot_check',
            basis: 'fulltext',
            quote: '',
            explanation: 'Model proposed support without a verbatim passage quote.',
            reason: 'quote_not_found',
            weak_reason: null,
            proposed_verdict: 'supported',
            model: 'demo:claude',
            cached: false,
            key: '5'.repeat(64),
          },
          {
            id: 'S6',
            citekey: 'li2021fourier',
            title: 'Fourier Neural Operator',
            file: 'sections/introduction.tex',
            line: 6,
            section: 'introduction',
            sentence: 'Fourier neural operators learn mappings between function spaces [@li2021fourier].',
            verdict: 'supported',
            basis: 'fulltext',
            quote: 'We formulate a neural operator learning mappings between infinite-dimensional function spaces.',
            explanation: 'Directly supported by the stored full text.',
            reason: null,
            weak_reason: null,
            proposed_verdict: null,
            model: 'demo:claude',
            cached: true,
            key: '6'.repeat(64),
          },
        ],
      },
      markdown: '# Citation support check of W0001\n',
      fresh: ['S1', 'S2', 'S4', 'S5', 'S6'],
      estimate: {
        pairs: 6,
        calls: 1,
        cached: 5,
        skipped: 0,
        cannot_check: {},
        by_basis: { fulltext: 5, abstract: 1 },
      },
    },
  };

  const W2 = 'papers/W0002-neurips';
  const w2: MockPaper = {
    detail: {
      id: 'W0002',
      dir: W2,
      title: 'Graph surrogates for topology optimisation',
      type: 'empirical',
      paper_language: 'en',
      venue: 'neurips',
      template: 'article-en',
      points: ['P0006'],
      experiments: [],
      runs: [],
      authors: 0,
      status: 'outline_pending',
      status_before: null,
      review_round: 0,
      sections_written: [],
      ai_use_entries: 1,
      reference_proposals: [],
      last_build: null,
      last_review: null,
      review_waived: null,
      last_lint: null,
      last_cite_check: null,
      history: [
        { seq: 21, ts: '2026-11-28T11:00:00Z', type: 'created', actor: USER, data: { venue: 'neurips' } },
        { seq: 22, ts: '2026-11-28T11:01:00Z', type: 'outline_proposed', actor: agent('outliner'), data: {} },
        { seq: 23, ts: '2026-11-28T11:01:00Z', type: 'status_changed', actor: agent('outliner'), data: { from: 'draft', to: 'outline_pending', action: 'propose_outline' } },
      ],
      created_at: '2026-11-28T11:00:00Z',
      updated_at: '2026-11-28T11:01:00Z',
      revision: 3,
      toml: { title: 'Graph surrogates for topology optimisation', authors: [], sections: ['abstract', 'introduction', 'method'] },
      files: { 'paper.toml': true, 'outline.md': true, 'build/main.pdf': false },
      actions: PAPER_ACTIONS.outline_pending,
    },
    outline: outlineW2,
    questionId: null,
    sections: ['abstract', 'introduction', 'method'].map((name) => ({
      name,
      kind: 'section' as const,
      file: `${W2}/sections/${name}.tex`,
      exists: true,
      written_by_orange: false,
      bytes: 40,
      sha256: `sha-${name}`,
      text: `% ${name}: written after the outline is confirmed\n`,
    })),
    gates: [{ gate: 'authors' }, { gate: 'todos', count: 3 }, { gate: 'disclosure_not_placed' }, { gate: 'build' }, { gate: 'review_missing' }],
    lint: { ok: true, files: [], findings: [], raw: [], keys_used: [] },
    cite: { ok: true, submittable: false, files: [], cited: [], bib_keys: [], findings: [], errors: 0, warnings: 0, todos: 3 },
    aiUse: {
      paper: 'W0002',
      file: `${W2}/ai-use.jsonl`,
      items: [{ id: 'aiu_4', target: 'outline', ref: 'outline.md', model: 'demo:deepseek-chat', prompt_id: 'outliner.outline', prompt_version: '1', date: '2026-11-28', action: 'generated' }],
      disclosure: {
        include: true,
        required: true,
        placements: ['methods'],
        in_paper: ['methods'],
        outside: [],
        recorded: true,
        needs_statement: false,
        text: 'The authors used demo:deepseek-chat to draft the outline.',
      },
      submission_file: null,
    },
    buildLog: null,
    reviews: [],
    citeSupport: {
      report: null,
      markdown: null,
      fresh: [],
      estimate: {
        pairs: 3,
        calls: 2,
        cached: 0,
        skipped: 0,
        cannot_check: { no_text: 1 },
        by_basis: { fulltext: 1, abstract: 1 },
      },
    },
  };
  return [w1, w2];
}

/** `outline_view` of a mock paper (the SHA-256 is a stand-in: clients only echo it back). */
export function outlineView(p: MockPaper): OutlineView {
  return {
    paper: p.detail.id,
    status: p.detail.status,
    file: `${p.detail.dir}/outline.md`,
    markdown: p.outline,
    sha256: fakeSha(p.outline),
    proposed_sha256: null,
    confirmed: !['draft', 'outline_pending'].includes(p.detail.status),
    scaffold: Boolean(p.outline.trim()) && p.outline === p.scaffold,
    outline: null,
    question_id: p.questionId,
  };
}

/** The scaffold outline.md of a new paper (`orange_core.papers.scaffold.outline_md`, English). */
export function scaffoldOutline(title: string, id: string, sections: string[]): string {
  const lines = [`# Outline: ${title}`, '', `Outline of ${id}. Fill it in or change it, then confirm it with \`orange paper mark ${id} confirm-outline\`.`, ''];
  for (const name of sections) lines.push(`## ${name}`, '', '- Main message:', '- Evidence (claims → ledger values, figures, citations):', '');
  return lines.join('\n');
}

/** `review_rounds` summaries, newest first. */
export function roundSummaries(p: MockPaper): ReviewRoundSummary[] {
  return [...p.reviews].reverse().map((r) => ({
    round: r.round,
    kind: r.kind,
    job_id: r.job_id,
    created_at: r.created_at,
    blockers: r.items.filter((i) => i.severity === 'blocker').length,
    majors: r.items.filter((i) => i.severity === 'major').length,
    minors: r.items.filter((i) => i.severity === 'minor').length,
    open_blockers: r.items.filter((i) => i.severity === 'blocker').map((i) => i.id),
    dropped: r.dropped.length,
    hidden_pieces: Object.values(r.hidden_text.pieces ?? {}).reduce((a, b) => a + b, 0),
    dir: r.dir,
    response: Boolean(r.response),
    revised: Boolean(r.response?.sections?.some((s) => s.status === 'revised')),
  }));
}

/** A deterministic 64-hex stand-in for SHA-256 (FNV-1a, repeated). */
export function fakeSha(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, '0').repeat(8);
}
