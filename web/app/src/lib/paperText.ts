import type { BuildIssue, CiteFinding, LintFinding, PaperFormatIssue, PaperFormatView, PaperGate, PaperHistoryEntry, PaperNamePlace, PaperTemplateNote, ReviewItem } from '@orange/sdk';
import { humanizeKey, useT, type MessageValues, type Translator } from '../i18n/useT';

/**
 * Localized texts of paper projects. Domain messages (`papers.*`) are shared with the CLI and the
 * reports; findings travel as codes with arguments (docs/dev/WRITING.md §9), rendered here exactly as
 * `orange_cli.commands.papers` renders them.
 */

/** `file:line:col` of a finding (empty without a file). */
export function where(item: { file?: string | null; line?: number | null; column?: number | null }): string {
  if (!item.file) return '';
  let out = item.file;
  if (item.line) {
    out += `:${item.line}`;
    if (item.column) out += `:${item.column}`;
  }
  return out;
}

const s = (value: unknown): string => (value === null || value === undefined ? '' : String(value));

/** A build or gate issue: `papers.source.*` (sanitize), `papers.cite.*`, `papers.figure.*`, else `papers.build.*`. */
export function issueText(tr: Pick<Translator, 'tryT' | 't'>, item: BuildIssue): string {
  const args: MessageValues = {
    token: s(item.token),
    detail: s(item.detail),
    key: s(item.key),
    message: s(item.message),
    figure: s(item.token),
  };
  const code = item.code;
  const base = code.replace(/^template_/, '');
  let text: string | null;
  if (item.stage === 'sanitize') {
    text = tr.tryT(`papers.source.${base}`, args);
    if (text && code.startsWith('template_')) text = tr.t('web.paper.build.template_issue', { text });
  } else if (item.stage === 'citations') text = tr.tryT(`papers.cite.${code}`, args);
  else if (item.stage === 'figures') text = tr.tryT(`papers.figure.${code}`, args);
  else if (item.stage === 'word') text = tr.tryT(`papers.word.${code}`, args);
  else text = tr.tryT(`papers.build.${code}`, args);
  return text ?? (item.message || humanizeKey(code));
}

/** The pages of the last build and the page limit, in one sentence: `papers.format.<verdict>`. */
export function formatSentence(tr: Pick<Translator, 't' | 'tryT'>, f: PaperFormatView): string {
  return tr.t(`papers.format.${f.text_within ? 'over_float' : f.verdict}`, {
    main: f.pages?.main ?? 0,
    total: f.pages?.total ?? 0,
    page: f.pages?.text_end ?? 0,
    counted: f.counted ?? 0,
    counts: f.counts ?? 'main_text',
    venue: f.venue?.name ?? '',
    limit: f.limit ?? 0,
    own: String(f.own_limit),
    template: f.template_name ?? '',
    detail: gateDetail(tr, f.verdict, f),
  });
}

/** What is wrong with the template of a paper: why no build can use it, or the language it is not for. */
function gateDetail(tr: Pick<Translator, 'tryT'>, gate: string, { detail = '', problem }: Pick<PaperGate, 'detail' | 'problem'>): string {
  if (problem) return tr.tryT(`errors.papers.template_invalid.reason.${problem.reason}`, problem) ?? problem.reason;
  return (gate === 'template_language' && tr.tryT(`papers.language.${detail}`)) || detail;
}

/** Names in a sentence: the first eight, and how many more. */
export function joined(tr: Pick<Translator, 't'>, items: readonly string[], count = items.length, shown = 8): string {
  const text = items.slice(0, shown).join(tr.t('points.view.list_separator'));
  return count > shown ? tr.t('papers.template.and_more', { items: text, count: count - shown }) : text;
}

/** One thing to look at in an official template: `papers.template.note.<code>`. */
export function noteText(tr: Pick<Translator, 't' | 'tryT'>, note: PaperTemplateNote): string {
  return tr.tryT(`papers.template.note.${note.code}`, { items: joined(tr, note.items ?? []), main: note.main ?? 'main.tex' }) ?? humanizeKey(note.code);
}

/** One thing the last build is to be looked at for: `papers.format.issue.<code>` about `papers.format.what.<kind>`. */
export function formatIssueText(tr: Pick<Translator, 't'>, i: PaperFormatIssue): string {
  const what = tr.t(`papers.format.what.${i.kind}`, {
    number: i.number ?? 'none',
    words: i.what ?? 'none',
    key: i.key ?? 'none',
    page: i.page ?? 'none',
  });
  const form = i.inner ? '_inside' : i.chart ? '_orange' : '';
  const amounts = { mm: i.mm ?? 0, pt: i.pt ?? 0, dpi: i.dpi ?? 0, width: i.width_mm ?? 0, drawn: i.chart?.width_mm ?? 0 };
  return tr.t(`papers.format.issue.${i.code}${form}`, { what, font: i.font ?? '?', chart: i.chart?.state ?? 'none', scaled: String(i.scaled === true), ...amounts });
}

/** A place of the last build that shows who the authors are, or may do so: `papers.names.place.<code>`. */
export function placeText(tr: Pick<Translator, 't'>, p: PaperNamePlace): string {
  const text = tr.t(`papers.names.place.${p.code}`, { page: p.page ?? 'none', name: p.name ?? '?', count: p.count ?? 1, host: p.host ?? 'none', figure: p.file ? 'yes' : 'none' });
  return p.accepted ? tr.t('papers.names.accepted', { text }) : text;
}

/** A finding of lint-numbers (with the suggestion, as the CLI prints it). */
export function lintText(tr: Pick<Translator, 'tryT' | 't'>, f: LintFinding): string {
  if (f.code === 'unsourced_number') {
    const text = tr.tryT('papers.lint.unsourced_number', { number: s(f.number), context: s(f.context ?? 'text') }) ?? s(f.number);
    const hint = f.suggestion
      ? tr.tryT('papers.lint.suggest_key', { key: f.suggestion })
      : f.context === 'math'
        ? tr.tryT('papers.lint.suggest_math')
        : f.context === 'listing'
          ? tr.tryT('papers.lint.suggest_listing')
          : tr.tryT('papers.lint.suggest_generic');
    return hint ? `${text} — ${hint}` : text;
  }
  return tr.tryT(`papers.lint.${f.code}`, { key: s(f.key) }) ?? humanizeKey(f.code);
}

/** A finding of the citation gate. */
export function citeText(tr: Pick<Translator, 'tryT'>, f: CiteFinding): string {
  return tr.tryT(`papers.cite.${f.code}`, { key: s(f.citekey), token: s(f.token) }) ?? humanizeKey(f.code);
}

/** A failing gate of the submittable state (`papers.gate.<gate>`, with its count). */
export function gateText(tr: Pick<Translator, 'tryT'>, gate: PaperGate): string {
  return (
    tr.tryT(`papers.gate.${gate.gate}`, {
      count: gate.count ?? 0,
      items: gate.items?.join(', ') ?? '',
      detail: gateDetail(tr, gate.gate, gate),
      limit: gate.limit ?? 0,
      counts: gate.counts ?? 'main_text',
      own: String(gate.own === true),
    }) ?? humanizeKey(gate.gate)
  );
}

/** Section heading: `papers.section.<name>` (built-in names), else the name itself. */
export function useSectionLabel() {
  const { tryT } = useT();
  return (name: string): string => tryT(`papers.section.${name}`) ?? name;
}

/** Orange's own review findings (origin `check`): `papers.review.check.<code>` and `.fix`. */
export function checkItemText(tr: Pick<Translator, 'tryT'>, item: ReviewItem): { issue: string; fix: string } {
  const args = Object.fromEntries(
    Object.entries(item.args ?? {}).map(([k, v]) => [k, Array.isArray(v) ? v.join(', ') : typeof v === 'object' && v !== null ? JSON.stringify(v) : (v as string | number | boolean | null)]),
  ) as MessageValues;
  const code = item.code ?? '';
  return {
    issue: (code && tr.tryT(`papers.review.check.${code}`, args)) || item.issue,
    fix: (code && tr.tryT(`papers.review.check.${code}.fix`, args)) || item.required_change,
  };
}

/** One timeline entry (`Paper.history`): `web.paper.history.<type>` with its data. */
export function historyText(tr: Translator, h: PaperHistoryEntry, sectionLabel: (name: string) => string): string {
  const d = h.data ?? {};
  const status = (value: unknown) => tr.label([`web.paper.status.${s(value)}`, `papers.status.${s(value)}`]);
  const values: MessageValues = {};
  for (const [k, v] of Object.entries(d)) {
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') values[k] = v;
    else if (Array.isArray(v)) values[k] = v.join(', ');
  }
  switch (h.type) {
    case 'status_changed':
      values.from = status(d.from);
      values.to = status(d.to);
      break;
    case 'section_written':
      values.section = sectionLabel(s(d.section));
      break;
    case 'built':
      values.ok = d.ok === true ? 'yes' : 'no';
      values.stage = tr.label([`web.paper.build.stage.${s(d.stage)}`]);
      values.errors = Number(d.errors ?? 0);
      values.warnings = Number(d.warnings ?? 0);
      break;
    case 'word_exported':
      values.ok = d.ok === true ? 'yes' : 'no';
      values.stage = tr.label([`web.paper.build.stage.${s(d.stage)}`]);
      values.errors = Number(d.errors ?? 0);
      values.warnings = Number(d.warnings ?? 0);
      values.csl = s(d.csl);
      break;
    case 'reviewed':
      values.aborted = d.aborted === true ? 'yes' : 'no';
      values.blockers = Number(d.blockers ?? 0);
      values.majors = Number(d.majors ?? 0);
      values.minors = Number(d.minors ?? 0);
      break;
    case 'linted':
    case 'cite_checked':
      values.ok = d.ok === true ? 'yes' : 'no';
      values.findings = Number(d.findings ?? 0);
      values.errors = Number(d.errors ?? 0);
      values.todos = Number(d.todos ?? 0);
      break;
    case 'cite_support_checked':
      values.pairs = Number(d.pairs ?? 0);
      values.contradicted = Number(d.contradicted ?? 0);
      values.not_found = Number(d.not_found ?? 0);
      values.partly_supported = Number(d.partly_supported ?? 0);
      values.cannot_check = Number(d.cannot_check ?? 0);
      values.supported = Number(d.supported ?? 0);
      values.weak = Number(d.weak ?? 0);
      values.lowered = Number(d.lowered ?? 0);
      break;
    case 'references_proposed':
      values.count = Number(d.count ?? 0);
      break;
    case 'review_accepted':
      if (d.cause === 'format_changed') return tr.t('web.paper.history.review_kept', { round: Number(d.round ?? 0) });
      values.round = Number(d.round ?? 0);
      values.items = Number(d.items ?? 0);
      break;
    case 'format_accepted':
      values.places = Number(d.places ?? 0);
      break;
    default:
      break;
  }
  if (h.type === 'updated') {
    if (Array.isArray(d.changed) && typeof d.page_limit === 'number') {
      values.changed = d.changed.map((key) => (key === 'format.page_limit' ? `${key} = ${s(d.page_limit)}` : s(key))).join(', ');
    }
    const changed = typeof values.changed === 'string' ? values.changed.trim() : '';
    if (!changed) return tr.tryT('web.paper.history.updated_empty') ?? humanizeKey(h.type);
  }
  return tr.tryT(`web.paper.history.${h.type}`, values) ?? humanizeKey(h.type);
}
