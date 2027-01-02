/**
 * Card drafts (plan §5.2.1): a point the user adds starts as a `draft`; a `draft` job resolves the
 * papers / PDFs they gave and fills the empty card fields; the user reviews, edits and confirms it
 * (`draft` → `unverified`). Also: importing ideas from notes / a PDF as drafts, editing a card with
 * the revision the form was opened on, and syncing the user's edits of `point.md`.
 */
import { Fragment, useId, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { ACTIVE_JOB_STATES, type DraftJobProgress, type ImportPointsRequest, type Job, type PointPatch, type ResearchPoint, type WorkspaceId } from '@orange/sdk';
import { useConfirmPoints, useDraftJob, useEditPoint, useImportPoints, usePoint, usePoints, useRedraftPoint, useSyncPoint, useVenues } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { IMPORT_ACCEPT, importFileProblem, isPdfName } from '../lib/files';
import { draftState } from '../lib/points';
import { safeHttpUrl, workKeyUrl } from '../lib/safeUrl';
import { ReplacedByPlan } from './plan/PlanStatus';
import { useToast } from './Toasts';
import { Badge, Dialog, Field, isStaleConflict, Section, TONE_CLASSES, useErrorText } from './ui';
import { useVenueName } from './venueNames';

const STATE_TONE = { pending: 'info', waiting: 'warning', ready: 'success', error: 'danger', not_started: 'neutral' } as const;

/** Draft status, the papers / PDFs Orange resolved, and Confirm / Draft again (draft points only). */
export function DraftPanel({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t, label } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  // "Draft again" starts a new job; the point names it once the job takes the point over
  const [redraftJob, setRedraftJob] = useState<string | undefined>();
  const jobId = redraftJob ?? p.draft?.job_id ?? p.draft_job ?? undefined;
  const job = useDraftJob(ws, jobId, p.id);
  // until the job is loaded, a point with a draft job counts as being drafted
  const jobActive = job.data ? ACTIVE_JOB_STATES.includes(job.data.state) : Boolean(jobId) && !job.isError;
  const state = redraftJob && jobActive ? 'pending' : draftState(p, jobActive);
  const confirm = useConfirmPoints(ws);
  const redraft = useRedraftPoint(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const base = `/w/${encodeURIComponent(ws)}`;
  const references = p.user_inputs?.references ?? [];

  const onConfirm = () =>
    confirm.mutate(
      { points: [p] },
      {
        onSuccess: (res) => {
          const done = res.confirmed[0];
          if (done) toast.push({ kind: 'success', message: t('web.point.draft.confirmed', { id: done.id, status: label(`points.status.${done.status}`) }) });
        },
      },
    );
  const onRedraft = () =>
    redraft.mutate(p.id, {
      onSuccess: (j) => {
        setRedraftJob(j.id);
        toast.push({ kind: 'info', message: t('web.point.draft.redraft_started', { id: j.id }) });
      },
    });

  return (
    <Section
      title={t('web.point.section.draft')}
      actions={<Badge tone={STATE_TONE[state]}>{t(`web.point.draft.state.${state}`)}</Badge>}
    >
      <div className="grid gap-3 text-sm" data-testid="draft-panel">
        <p className={`rounded-md border px-3 py-2 ${TONE_CLASSES[STATE_TONE[state]]}`} data-testid="draft-state">
          {state === 'error' && p.draft?.error
            ? label(`points.draft.error.${p.draft.error}`)
            : state === 'not_started'
              ? t('web.point.draft.not_started')
              : label(`points.draft.${state}`)}{' '}
          {state === 'waiting' && <Link to={`${base}/inbox?point=${encodeURIComponent(p.id)}`}>{t('web.point.go_inbox')}</Link>}
        </p>
        {jobActive && job.data && (
          <p className="muted text-xs">
            <Link to={`${base}/explore/${encodeURIComponent(job.data.id)}`}>{t('web.point.draft.job', { id: job.data.id })}</Link>
          </p>
        )}
        {references.length > 0 && (
          <div>
            <h3 className="label">{t('web.point.draft.references')}</h3>
            <ul className="grid gap-1" data-testid="draft-references">
              {references.map((r) => {
                const href = r.work ? (safeHttpUrl(r.work.url) ?? workKeyUrl(r.work.key)) : null;
                return (
                  <li key={`${r.kind}:${r.input}`} className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-mono text-xs">{r.input}</span>
                    <Badge tone={r.status === 'resolved' || r.status === 'read' ? 'success' : r.status === 'retracted' ? 'danger' : 'warning'}>
                      {label(`points.reference.status.${r.status}`)}
                    </Badge>
                    {r.work &&
                      (href ? (
                        <a href={href} target="_blank" rel="noreferrer noopener">
                          {r.work.title}
                        </a>
                      ) : (
                        <span>{r.work.title}</span>
                      ))}
                    {!r.work && r.pdf_title && <span>{r.pdf_title}</span>}
                    {r.hidden_text_removed && <span className="muted text-xs">({label('points.view.reference_hidden_text')})</span>}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {(!p.hypothesis?.trim() || !p.method?.trim()) && (
          <p className="text-xs" data-testid="draft-incomplete">
            {t('web.point.draft.incomplete')}
          </p>
        )}
        <p className="muted text-xs">{t('web.point.draft.confirm_hint')}</p>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn btn-primary" onClick={onConfirm} disabled={confirm.isPending || readOnly} title={readOnly ? hint : undefined}>
            {t('web.point.draft.confirm')}
          </button>
          {(state === 'error' || state === 'not_started') && (
            <button type="button" className="btn" onClick={onRedraft} disabled={redraft.isPending || readOnly} title={readOnly ? hint : undefined}>
              {t('web.point.draft.redraft')}
            </button>
          )}
        </div>
        {(confirm.isError || redraft.isError) && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {errorText(confirm.error ?? redraft.error)}
          </p>
        )}
      </div>
    </Section>
  );
}

type FormFields = {
  title: string;
  problem: string;
  hypothesis: string;
  motivation: string;
  method: string;
  claimed_delta: string;
  datasets: string;
  compute: string;
  mve_plan: string;
  success_threshold: string;
  kill_criteria: string;
  risks: string;
};
const TEXT_FIELDS = ['title', 'problem', 'hypothesis', 'motivation', 'method', 'claimed_delta'] as const;
const VALIDATION_FIELDS = ['mve_plan', 'success_threshold', 'kill_criteria'] as const;
const RESOURCE_FIELDS: readonly (keyof FormFields)[] = ['datasets', 'compute'];

/** The card field a form field is sent in (`resources` / `validation` go as whole objects). */
const patchFieldOf = (k: keyof FormFields): string =>
  RESOURCE_FIELDS.includes(k) ? 'resources' : (VALIDATION_FIELDS as readonly string[]).includes(k) ? 'validation' : k;

function formOf(p: ResearchPoint): FormFields {
  return {
    title: p.title,
    problem: p.problem ?? '',
    hypothesis: p.hypothesis ?? '',
    motivation: p.motivation ?? '',
    method: p.method ?? '',
    claimed_delta: p.claimed_delta ?? '',
    datasets: p.resources.datasets.join('\n'),
    compute: p.resources.compute ?? '',
    mve_plan: p.validation?.mve_plan ?? '',
    success_threshold: p.validation?.success_threshold ?? '',
    kill_criteria: p.validation?.kill_criteria ?? '',
    risks: p.risks.join('\n'),
  };
}

const lines = (text: string): string[] =>
  text
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean);

/** The fields of `form` that differ from `base` as a card patch (only what the user changed is sent). */
export function cardPatch(base: ResearchPoint, form: FormFields): PointPatch {
  const before = formOf(base);
  const patch: PointPatch = {};
  for (const k of TEXT_FIELDS) if (form[k].trim() !== before[k].trim()) patch[k] = form[k].trim();
  if (form.datasets !== before.datasets || form.compute !== before.compute)
    patch.resources = { datasets: lines(form.datasets), compute: form.compute.trim(), est_cost_cny: base.resources.est_cost_cny ?? null };
  // The whole plan, every text field a string: the SDK reads an empty field as `null`, which the
  // server's model refuses (422), so the fields the form does not show are sent as they are, or `''`.
  if (VALIDATION_FIELDS.some((k) => form[k].trim() !== before[k].trim()))
    patch.validation = {
      kind: base.validation.kind,
      mve_plan: form.mve_plan.trim(),
      success_threshold: form.success_threshold.trim(),
      kill_criteria: form.kill_criteria.trim(),
      upgrade_experiment: base.validation.upgrade_experiment ?? '',
    };
  if (form.risks !== before.risks) patch.risks = lines(form.risks);
  return patch;
}

/**
 * Edit card fields against the revision the dialog was opened on. On a 409 (someone, e.g. the
 * drafting job, changed the point meanwhile) the latest version is loaded, the fields changed on
 * both sides are listed, and saving again applies the user's values over the new revision.
 */
export function EditCardDialog({ ws, point, onClose }: { ws: WorkspaceId; point: ResearchPoint; onClose: () => void }) {
  const { t } = useT();
  const fieldLabel = (k: keyof FormFields) =>
    (VALIDATION_FIELDS as readonly string[]).includes(k) ? t(`web.point.validation.${k}`) : t(`web.point.field.${k}`);
  const toast = useToast();
  const errorText = useErrorText();
  const edit = useEditPoint(ws);
  const latest = usePoint(ws, point.id);
  const { readOnly, hint } = useReadOnly(ws);
  const [base, setBase] = useState(point);
  const [form, setForm] = useState<FormFields>(() => formOf(point));
  const [conflict, setConflict] = useState<(keyof FormFields)[] | null>(null);
  const ids = useId();

  const set = (k: keyof FormFields) => (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setForm({ ...form, [k]: e.target.value });
  /** After a conflict: drop the user's edits and show the current version. */
  const discard = () => {
    setForm(formOf(base));
    setConflict(null);
    edit.reset();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    const patch = cardPatch(base, form);
    if (Object.keys(patch).length === 0) return onClose();
    edit.mutate(
      { pid: point.id, revision: base.revision, patch },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.point.edit.saved', { id: point.id }) });
          onClose();
        },
        onError: async (err) => {
          if (!isStaleConflict(err)) return;
          const fresh = (await latest.refetch()).data;
          if (!fresh) return;
          const theirs = formOf(fresh);
          const opened = formOf(base);
          const mine = Object.keys(patch);
          setConflict((Object.keys(theirs) as (keyof FormFields)[]).filter((k) => theirs[k] !== opened[k] && form[k] !== opened[k] && mine.includes(patchFieldOf(k))));
          // keep the user's values for the fields they changed, take the rest from the new version
          const next = { ...theirs };
          for (const k of Object.keys(form) as (keyof FormFields)[]) if (form[k] !== opened[k]) next[k] = form[k];
          setForm(next);
          setBase(fresh);
        },
      },
    );
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.point.edit.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          {conflict && (
            <button type="button" className="btn" onClick={discard}>
              {t('web.point.edit.discard')}
            </button>
          )}
          <button type="submit" form="edit-card" className="btn btn-primary" disabled={edit.isPending || readOnly} title={readOnly ? hint : undefined}>
            {conflict ? t('web.point.edit.save_over') : t('web.point.edit.save')}
          </button>
        </>
      }
    >
      <form id="edit-card" onSubmit={submit} className="grid gap-2">
        {conflict && (
          <p role="status" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="edit-conflict">
            {conflict.length
              ? t('web.point.edit.conflict_fields', { fields: conflict.map(fieldLabel).join(', ') })
              : t('web.point.edit.conflict')}
          </p>
        )}
        {TEXT_FIELDS.map((k) => (
          <Field key={k} label={t(`web.point.field.${k}`)} htmlFor={`${ids}-${k}`}>
            {k === 'title' ? (
              <input id={`${ids}-${k}`} className="input" value={form[k]} onChange={set(k)} />
            ) : (
              <textarea id={`${ids}-${k}`} className="input" rows={2} value={form[k]} onChange={set(k)} />
            )}
          </Field>
        ))}
        <Field label={t('web.point.field.datasets')} htmlFor={`${ids}-datasets`} hint={t('web.point.edit.one_per_line')}>
          <textarea id={`${ids}-datasets`} className="input" rows={2} value={form.datasets} onChange={set('datasets')} />
        </Field>
        <Field label={t('web.point.field.compute')} htmlFor={`${ids}-compute`}>
          <input id={`${ids}-compute`} className="input" value={form.compute} onChange={set('compute')} />
        </Field>
        {VALIDATION_FIELDS.map((k) => (
          <Fragment key={k}>
            {k === 'success_threshold' && (
              <p className="text-sm empty:hidden">
                <ReplacedByPlan ws={ws} pid={point.id} fields={[fieldLabel('success_threshold'), fieldLabel('kill_criteria')]} />
              </p>
            )}
            <Field label={fieldLabel(k)} htmlFor={`${ids}-${k}`}>
              <textarea id={`${ids}-${k}`} className="input" rows={2} value={form[k]} onChange={set(k)} />
            </Field>
          </Fragment>
        ))}
        <Field label={t('web.point.field.risks')} htmlFor={`${ids}-risks`} hint={t('web.point.edit.one_per_line')}>
          <textarea id={`${ids}-risks`} className="input" rows={2} value={form.risks} onChange={set('risks')} />
        </Field>
        {edit.isError && !isStaleConflict(edit.error) && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {errorText(edit.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/** "Edit card" and "Sync point.md" buttons of the point page. */
export function CardEditButtons({ ws, point }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const sync = useSyncPoint(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [editing, setEditing] = useState(false);
  const onSync = () =>
    sync.mutate(point.id, {
      onSuccess: (res) => {
        const conflicts = res.result.conflicts ?? [];
        const changed = Object.keys(res.result.patch ?? {});
        if (conflicts.length)
          toast.push({ kind: 'error', message: t('web.point.sync.conflicts', { fields: conflicts.map((c) => c.field).join(', ') }) });
        else if (changed.length) toast.push({ kind: 'success', message: t('web.point.sync.done', { fields: changed.join(', ') }) });
        else toast.push({ kind: 'info', message: t('web.point.sync.nothing') });
      },
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  if (point.status === 'archived') return null;
  return (
    <div className="flex flex-wrap gap-2">
      <button type="button" className="btn btn-sm" onClick={() => setEditing(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
        {t('web.point.edit.button')}
      </button>
      <button type="button" className="btn btn-sm" onClick={onSync} disabled={sync.isPending || readOnly} title={readOnly ? hint : t('web.point.sync.hint')}>
        {t('web.point.sync.button')}
      </button>
      {editing && <EditCardDialog ws={ws} point={point} onClose={() => setEditing(false)} />}
    </div>
  );
}

/** Import research ideas from notes (Markdown / text) or a PDF as card drafts: a `draft` job. */
export function ImportPointsDialog({ ws, onClose }: { ws: WorkspaceId; onClose: () => void }) {
  const { t, label } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const navigate = useNavigate();
  const start = useImportPoints(ws);
  const venues = useVenues(ws);
  const venueName = useVenueName(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState('');
  const [venue, setVenue] = useState('');
  const [max, setMax] = useState(10);
  const [problem, setProblem] = useState<string | null>(null);
  const ids = { file: useId(), text: useId(), venue: useId(), max: useId() };

  const onFile = (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0] ?? null;
    const reason = f ? importFileProblem(f) : null;
    setProblem(reason ? label(`errors.points.import_rejected.reason.${reason}`) : null);
    setFile(reason ? null : f);
  };

  // One job per submit, also when Import is clicked again while the file is read (inside the mutation).
  const sending = useRef(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || (!file && !text.trim()) || start.isPending || sending.current) return;
    sending.current = true;
    const body: ImportPointsRequest & { file?: File } = { max_points: max, ...(venue ? { venue } : {}) };
    if (file) body.file = file;
    else {
      body.text = text;
      body.name = 'notes.md';
    }
    start.mutate(body, {
      onSuccess: (job) => {
        toast.push({ kind: 'success', message: t('web.points.import.started', { id: job.id }) });
        onClose();
        void navigate(`/w/${encodeURIComponent(ws)}/explore/${encodeURIComponent(job.id)}`);
      },
      onSettled: () => {
        sending.current = false;
      },
    });
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.import.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="import-points" className="btn btn-primary" disabled={readOnly || (!file && !text.trim()) || start.isPending} title={readOnly ? hint : undefined}>
            {t('web.points.import.submit')}
          </button>
        </>
      }
    >
      <form id="import-points" onSubmit={submit} className="grid gap-2">
        <p className="muted text-sm">{t('web.points.import.intro')}</p>
        <Field label={t('web.points.import.file')} htmlFor={ids.file} hint={t('web.points.import.file_hint')}>
          <input id={ids.file} type="file" accept={IMPORT_ACCEPT} onChange={onFile} />
        </Field>
        {file && isPdfName(file.name) && <p className="muted text-xs">{t('web.points.import.pdf_note')}</p>}
        <Field label={t('web.points.import.text')} htmlFor={ids.text}>
          <textarea id={ids.text} className="input font-mono text-xs" rows={5} value={text} onChange={(e) => setText(e.target.value)} disabled={Boolean(file)} />
        </Field>
        <Field label={t('web.points.add.venue')} htmlFor={ids.venue}>
          <select id={ids.venue} className="input" value={venue} onChange={(e) => setVenue(e.target.value)}>
            <option value="">{t('web.points.add.venue_default')}</option>
            {(venues.data?.targets ?? []).map((target) => (
              <option key={target.id} value={target.id}>
                {venueName(target.id)}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.points.import.max')} htmlFor={ids.max}>
          <input
            id={ids.max}
            type="number"
            min={1}
            max={30}
            className="input w-24"
            value={max}
            onChange={(e) => setMax(Math.min(30, Math.max(1, Number(e.target.value) || 1)))}
          />
        </Field>
        {(problem || start.isError) && (
          <p role="alert" className="text-sm text-red-700 dark:text-red-300">
            {problem ?? errorText(start.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/** Characters of an import source the extraction reads (core `drafting.MAX_IMPORT_CHARS`). */
const MAX_IMPORT_CHARS = 60_000;

type Duplicate = NonNullable<DraftJobProgress['duplicates']>[number];
const isDuplicate = (d: unknown): d is Duplicate =>
  Boolean(d) && typeof (d as Duplicate).title === 'string' && typeof (d as Duplicate).duplicate_of === 'string';

/**
 * What an import (a `draft` job with a source) did, from its `progress`: the drafts it added, the ideas it
 * left out as duplicates (of which point, or of an earlier idea of the same file) and whether the source
 * was cut. Nothing for a draft job of points the user added (no source, nothing created).
 */
export function DraftJobResult({ ws, job }: { ws: WorkspaceId; job: Job }) {
  const { t, formatNumber } = useT();
  const points = usePoints(ws, true);
  const progress = (job.progress ?? {}) as DraftJobProgress;
  const created = Array.isArray(progress.created) ? progress.created.filter((x): x is string => typeof x === 'string') : [];
  const duplicates = Array.isArray(progress.duplicates) ? progress.duplicates.filter(isDuplicate) : [];
  const isImport = Boolean(job.params?.source);
  if (!isImport && created.length === 0 && duplicates.length === 0) return null;
  const titles = new Map((points.data ?? []).map((p) => [p.id, p.title]));
  const base = `/w/${encodeURIComponent(ws)}/points`;
  const pointLink = (id: string) => (
    <Link to={`${base}/${encodeURIComponent(id)}`} className="font-mono">
      {id}
    </Link>
  );
  const none = job.state === 'completed' && created.length === 0 && duplicates.length === 0;
  return (
    <div className="grid gap-3" data-testid="draft-job-result">
      <h3 className="label">{t('web.points.import.result.title')}</h3>
      {progress.truncated === true && (
        <p role="status" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="draft-job-truncated">
          {t('web.points.import.result.truncated', { max: formatNumber(MAX_IMPORT_CHARS) })}
        </p>
      )}
      {progress.hidden_text_removed === true && <p className="muted text-sm">{t('web.points.import.result.hidden_text')}</p>}
      {none && <p className="muted text-sm">{t('web.points.import.result.none')}</p>}
      {created.length > 0 && (
        <div>
          <p className="text-sm font-medium">{t('web.points.import.result.created', { count: created.length })}</p>
          <ul className="mt-1 grid gap-1 text-sm" data-testid="draft-job-created">
            {created.map((id) => (
              <li key={id} className="flex flex-wrap items-baseline gap-2">
                {pointLink(id)} <span>{titles.get(id) ?? ''}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {duplicates.length > 0 && (
        <div>
          <p className="text-sm font-medium">{t('web.points.import.result.duplicates', { count: duplicates.length })}</p>
          <ul className="mt-1 grid gap-1 text-sm" data-testid="draft-job-duplicates">
            {duplicates.map((d, i) => (
              <li key={`${d.duplicate_of}-${i}`} className="flex flex-wrap items-baseline gap-2">
                <span>{d.title}</span>
                {d.duplicate_of.startsWith('file:') ? (
                  <span className="muted">{t('web.points.import.result.duplicate_in_file')}</span>
                ) : (
                  <span className="muted">
                    {t('web.points.import.result.duplicate_of')} {pointLink(d.duplicate_of)}
                    {titles.get(d.duplicate_of) ? ` ${titles.get(d.duplicate_of)}` : ''}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
