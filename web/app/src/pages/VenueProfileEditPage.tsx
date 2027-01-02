import { createContext, useContext, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { useIntl } from 'react-intl';
import {
  isApiError,
  type OwnProfileDetail,
  type OwnProfileLayer,
  type ProfileDraft,
  type ProfileFieldError,
  type ProfileLayer,
  type WorkspaceId,
} from '@orange/sdk';
import { useProfilesChanged, useVenueProfile, useVenues } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { PAGE_COUNTS } from '../components/PaperFormatDialog';
import { Dialog, ErrorState, Loading, NotCurrentNotice, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { useClient } from '../services';
import {
  defaultExpiry,
  getPath,
  repeatedRanks,
  list,
  obj,
  setPath,
  setSource,
  sourceOf,
  stateOwnReport,
  text,
  toForm,
  toProfile,
  type Obj,
  type SOURCED_FIELDS,
  type SystemRow,
} from '../lib/profileForm';

const ARTICLE_TYPES = ['full_paper', 'short_paper', 'workshop_paper', 'research_article', 'short_communication', 'review_article', 'preprint'];
const PLACEMENTS = ['acknowledgements', 'methods', 'dedicated_section', 'submission_form', 'cover_letter'];
const DIMENSIONS = ['N', 'S', 'F', 'V', 'C', 'E'];
const DISCIPLINES = ['cs', 'engineering', 'science', 'general'];

const today = () => new Date().toISOString().slice(0, 10);

interface Form {
  doc: Obj;
  set: (path: string, value: unknown) => void;
  update: (change: (doc: Obj) => Obj) => void;
  errors: ProfileFieldError[];
}
const FormContext = createContext<Form>(null as unknown as Form);

/** The errors of a whole group (a list of rows, a set of boxes): the message and what describes the group. */
function useGroupErrors(path: string) {
  const { errors } = useContext(FormContext);
  const mine = errorsAt(errors, path);
  const id = `pf-${path}-error`;
  return {
    describedBy: mine.length ? id : undefined,
    message: mine.length > 0 && (
      <p id={id} className="mt-1 text-xs text-red-700 dark:text-red-300" data-testid={`error-${path}`}>
        {mine.map((e) => e.message).join(' ')}
      </p>
    ),
  };
}

/** Errors shown at the input of `path` (`name` belongs to the input of `name.en`). */
const errorsAt = (errors: ProfileFieldError[], path: string) =>
  errors.filter((e) => e.field === path || (path.endsWith('.en') && e.field === path.slice(0, -3)));

function Control({
  path,
  label,
  hint,
  children,
}: {
  path: string;
  label: ReactNode;
  hint?: ReactNode;
  children: (props: { id: string; 'aria-invalid'?: boolean; 'aria-describedby'?: string }) => ReactNode;
}) {
  const { errors } = useContext(FormContext);
  const mine = errorsAt(errors, path);
  const id = `pf-${path}`;
  const described = [hint ? `${id}-hint` : '', mine.length ? `${id}-error` : ''].filter(Boolean).join(' ');
  return (
    <div className="min-w-0">
      <label className="label" htmlFor={id}>
        {label}
      </label>
      {children({ id, 'aria-invalid': mine.length ? true : undefined, 'aria-describedby': described || undefined })}
      {hint && (
        <p id={`${id}-hint`} className="muted mt-1 text-xs">
          {hint}
        </p>
      )}
      {mine.length > 0 && (
        <p id={`${id}-error`} className="mt-1 text-xs text-red-700 dark:text-red-300" data-testid={`error-${path}`}>
          {mine.map((e) => e.message).join(' ')}
        </p>
      )}
    </div>
  );
}

function Text({
  path,
  label,
  hint,
  type = 'text',
  multiline = false,
}: {
  path: string;
  label: ReactNode;
  hint?: ReactNode;
  type?: string;
  multiline?: boolean;
}) {
  const { doc, set } = useContext(FormContext);
  const value = text(getPath(doc, path));
  return (
    <Control path={path} label={label} hint={hint}>
      {(props) =>
        multiline ? (
          <textarea {...props} className="input" rows={3} value={value} onChange={(e) => set(path, e.target.value)} />
        ) : (
          <input {...props} className="input" type={type} value={value} onChange={(e) => set(path, e.target.value)} />
        )
      }
    </Control>
  );
}

/** One entry per line. */
function Lines({ path, label }: { path: string; label: ReactNode }) {
  const { doc, set } = useContext(FormContext);
  const { t } = useT();
  return (
    <Control path={path} label={label} hint={t('web.venues.hint.lines')}>
      {(props) => (
        <textarea {...props} className="input" rows={3} value={list(getPath(doc, path)).join('\n')} onChange={(e) => set(path, e.target.value.split('\n'))} />
      )}
    </Control>
  );
}

function Choose({ path, label, options, empty }: { path: string; label: ReactNode; options: [string, string][]; empty?: string }) {
  const { doc, set } = useContext(FormContext);
  return (
    <Control path={path} label={label}>
      {(props) => (
        <select {...props} className="input" value={text(getPath(doc, path))} onChange={(e) => set(path, e.target.value)}>
          {empty !== undefined && <option value="">{empty}</option>}
          {options.map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </select>
      )}
    </Control>
  );
}

/** Yes / no / not stated. */
function Tri({ path, label }: { path: string; label: ReactNode }) {
  const { doc, set } = useContext(FormContext);
  const { t } = useT();
  const value = getPath(doc, path);
  return (
    <Control path={path} label={label}>
      {(props) => (
        <select
          {...props}
          className="input"
          value={value === true ? 'yes' : value === false ? 'no' : ''}
          onChange={(e) => set(path, e.target.value === '' ? undefined : e.target.value === 'yes')}
        >
          <option value="">{t('web.venues.not_stated')}</option>
          <option value="yes">{t('common.yes')}</option>
          <option value="no">{t('common.no')}</option>
        </select>
      )}
    </Control>
  );
}

function Checks({ path, label, options }: { path: string; label: string; options: [string, string][] }) {
  const { doc, set } = useContext(FormContext);
  const chosen = list(getPath(doc, path)) as string[];
  const group = useGroupErrors(path);
  return (
    <fieldset id={`pf-${path}`} tabIndex={-1} aria-describedby={group.describedBy}>
      <legend className="label">{label}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {options.map(([value, name]) => (
          <label key={value} className="flex items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              checked={chosen.includes(value)}
              onChange={(e) => set(path, e.target.checked ? [...chosen, value] : chosen.filter((x) => x !== value))}
            />
            {name}
          </label>
        ))}
      </div>
      {group.message}
    </fieldset>
  );
}

/** Where a value comes from: a web page, the user's own statement, or nothing (shown as unconfirmed). */
function SourceFields({
  field,
  title,
  entry,
  onChange,
}: {
  field: string;
  title: string;
  entry: Obj | undefined;
  onChange: (entry: Obj | undefined) => void;
}) {
  const { t } = useT();
  const { doc, errors } = useContext(FormContext);
  const id = useId();
  const fallback = entry && !entry.expires_at ? defaultExpiry(field, doc.venue_type, text(entry.retrieved_at)) : null;
  const path = `field_provenance.${field}`;
  const mine = errors.filter((e) => e.field === path || e.field.startsWith(`${path}.`));
  const kind = !entry ? 'none' : entry.own_statement ? 'own' : 'url';
  const keep = (next: Obj): Obj => {
    const { source_url: _s, own_statement: _o, ...rest } = entry ?? {};
    return { retrieved_at: today(), ...rest, ...next };
  };
  return (
    <fieldset id={`pf-${path}`} tabIndex={-1} className="mt-3 rounded-md border border-stone-200 p-3 dark:border-stone-700">
      <legend className="px-1 text-xs font-medium">{t('web.venues.source.legend', { field: title })}</legend>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        {(['url', 'own', 'none'] as const).map((value) => (
          <label key={value} className="flex items-center gap-1.5">
            <input
              type="radio"
              name={id}
              checked={kind === value}
              onChange={() => onChange(value === 'none' ? undefined : keep(value === 'own' ? { own_statement: true } : { source_url: '' }))}
            />
            {t(`web.venues.source.${value}`)}
          </label>
        ))}
      </div>
      {entry && (
        <div className="mt-2 grid gap-2 sm:grid-cols-3">
          {kind === 'url' && (
            <label className="text-xs sm:col-span-3">
              {t('web.venues.source.address')}
              <input className="input" type="url" value={text(entry.source_url)} onChange={(e) => onChange({ ...entry, source_url: e.target.value })} />
            </label>
          )}
          <label className="text-xs">
            {t('web.venues.source.checked')}
            <input className="input" type="date" value={text(entry.retrieved_at)} onChange={(e) => onChange({ ...entry, retrieved_at: e.target.value })} />
          </label>
          <label className="text-xs sm:col-span-2">
            {t('web.venues.source.expires')}
            <input className="input" type="date" value={text(entry.expires_at)} onChange={(e) => onChange({ ...entry, expires_at: e.target.value })} />
          </label>
          {fallback && <p className="muted text-xs sm:col-span-3">{t('web.venues.source.default_expiry', { date: fallback })}</p>}
        </div>
      )}
      {mine.length > 0 && (
        <p className="mt-1 text-xs text-red-700 dark:text-red-300" data-testid={`error-${path}`}>
          {mine.map((e) => e.message).join(' ')}
        </p>
      )}
    </fieldset>
  );
}

function Source({ field }: { field: (typeof SOURCED_FIELDS)[number] }) {
  const { doc, update } = useContext(FormContext);
  const { t } = useT();
  return (
    <SourceFields field={field} title={t(`web.venues.field.${field}`)} entry={sourceOf(doc, field)} onChange={(entry) => update((d) => setSource(d, field, entry))} />
  );
}

function Rows({
  path,
  add,
  blank,
  children,
}: {
  path: string;
  add: string;
  blank: (n: number) => unknown;
  children: (at: string, index: number) => ReactNode;
}) {
  const { doc, set } = useContext(FormContext);
  const { t } = useT();
  const rows = list(getPath(doc, path));
  const group = useGroupErrors(path);
  return (
    <div className="grid gap-3" id={`pf-${path}`} tabIndex={-1} role="group" aria-describedby={group.describedBy}>
      {group.message}
      {rows.map((_, i) => (
        <div key={i} className="rounded-md border border-stone-200 p-3 dark:border-stone-700">
          {children(`${path}.${i}`, i)}
          <button type="button" className="btn btn-ghost btn-sm mt-2" onClick={() => set(path, rows.filter((__, j) => j !== i))}>
            {t('web.venues.remove_row', { n: i + 1 })}
          </button>
        </div>
      ))}
      <div>
        <button type="button" className="btn btn-sm" onClick={() => set(path, [...rows, blank(rows.length + 1)])}>
          {add}
        </button>
      </div>
    </div>
  );
}

const grid = 'grid gap-3 sm:grid-cols-2';

function Fields({ editing }: { editing: boolean }) {
  const { t, label } = useT();
  const { doc, set } = useContext(FormContext);
  const tier = doc.kind === 'tier';
  const field = (name: string) => t(`web.venues.field.${name}`);
  return (
    <>
      <Section title={t('web.venues.section.basics')}>
        <div className={grid}>
          <Text path="name.en" label={field('name_en')} />
          <Text path="name.zh" label={field('name_zh')} />
          <Choose
            path="venue_type"
            label={field('venue_type')}
            options={['journal', 'conference'].map((v) => [v, t(`web.venues.venue_type.${v}`)])}
          />
          <Choose path="discipline" label={field('discipline')} options={DISCIPLINES.map((v) => [v, t(`web.venues.discipline.${v}`)])} />
          <Text path="issn" label={field('issn')} />
          <Text path="eissn" label={field('eissn')} />
          <Text path="publisher" label={field('publisher')} />
          <Control path="id" label={field('id')} hint={t('web.venues.hint.id')}>
            {(props) => <input {...props} className="input font-mono" value={text(doc.id)} readOnly={editing} onChange={(e) => set('id', e.target.value)} />}
          </Control>
          {tier && (
            <>
              <Text path="disclaimer.en" label={field('disclaimer_en')} multiline />
              <Text path="disclaimer.zh" label={field('disclaimer_zh')} multiline />
            </>
          )}
        </div>
      </Section>
      <Section title={t('web.venues.section.ranks')}>
        <Ranks />
      </Section>
      <Section title={t('web.venues.field.scope')}>
        <div className={grid}>
          <Text path="scope.summary.en" label={field('summary_en')} multiline />
          <Text path="scope.summary.zh" label={field('summary_zh')} multiline />
          <Lines path="scope.topics" label={field('topics')} />
          <Text path="scope.url" label={field('scope_url')} type="url" />
        </div>
        <Source field="scope" />
      </Section>
      <Section title={t('web.venues.section.format')}>
        <Checks path="article_types" label={field('article_types')} options={ARTICLE_TYPES.map((v) => [v, t(`web.venues.article_type.${v}`)])} />
        <Source field="article_types" />
        <div className={`${grid} mt-4`}>
          <Text path="length.pages" label={field('pages')} />
          <Text path="length.words" label={field('words')} />
          <Choose
            path="length.counts"
            label={field('length_counts')}
            empty={t('web.venues.not_stated')}
            options={PAGE_COUNTS.map((v) => [v, t(`venues.page_count.${v}`)])}
          />
          <Lines path="length.uncounted_sections" label={field('uncounted_sections')} />
          <Text path="length.notes" label={field('length_notes')} />
        </div>
        <Source field="length" />
        <div className="mt-4">
          <Lines path="languages" label={field('languages')} />
        </div>
        <Source field="languages" />
        <div className="mt-4">
          <Text path="template" label={field('template')} />
        </div>
        <Source field="template" />
        <div className="mt-4">
          <Lines path="contribution_types" label={field('contribution_types')} />
        </div>
        <Source field="contribution_types" />
      </Section>
      <Section title={t('web.venues.field.review_criteria')}>
        <Rows path="review_criteria" add={t('web.venues.add_criterion')} blank={(n) => ({ id: `criterion_${n}`, name: {}, weight: 1 })}>
          {(at) => (
            <div className={grid}>
              <Text path={`${at}.name.en`} label={field('criterion_name')} />
              <Text path={`${at}.name.zh`} label={field('criterion_name_zh')} />
              <Text path={`${at}.weight`} label={field('weight')} />
              <Text path={`${at}.id`} label={field('criterion_id')} />
              <Text path={`${at}.description`} label={field('description')} multiline />
            </div>
          )}
        </Rows>
        <Source field="review_criteria" />
        <div className={`${grid} mt-4`}>
          <Choose
            path="author_names"
            label={field('author_names')}
            empty={t('web.venues.not_stated')}
            options={(['shown', 'hidden'] as const).map((v) => [v, t(`venues.author_names.${v}`)])}
          />
        </div>
        <Source field="author_names" />
      </Section>
      <Section title={t('web.venues.field.evidence_bar')}>
        <p className="muted mb-3 text-sm">{t('web.venues.hint.bar')}</p>
        <div className={grid}>
          {(['N_min', 'S_min', 'E_min'] as const).map((k) => (
            <Text key={k} path={`evidence_bar.${k}`} label={field(k)} />
          ))}
          <Text path="evidence_bar.min_seeds" label={field('min_seeds')} />
          <Tri path="evidence_bar.requires_experiment" label={field('requires_experiment')} />
          <Text path="evidence_bar.notes" label={field('bar_notes')} multiline />
        </div>
        <Source field="evidence_bar" />
      </Section>
      <Section title={t('web.venues.field.weights')}>
        <div className="grid gap-3 sm:grid-cols-3">
          {DIMENSIONS.map((d) => (
            <Text key={d} path={`weights.${d}`} label={label(`points.dimension.${d}`)} />
          ))}
        </div>
        <Source field="weights" />
      </Section>
      <Section title={t('web.venues.section.numbers')}>
        <div className={grid}>
          <Text path="acceptance_rate.value" label={field('rate')} hint={t('web.venues.hint.rate')} />
          <Text path="acceptance_rate.year" label={field('year')} />
        </div>
        <Source field="acceptance_rate" />
        <div className="mt-4">
          <Text path="review_cycle" label={field('review_cycle')} />
        </div>
        <Source field="review_cycle" />
        <div className={`${grid} mt-4`}>
          <Text path="apc.amount" label={field('apc_amount')} />
          <Text path="apc.currency" label={field('currency')} />
          <Text path="apc.notes" label={field('apc_notes')} />
        </div>
        <Source field="apc" />
      </Section>
      <Section title={t('web.venues.field.ai_policy')}>
        <div className={grid}>
          <Text path="ai_policy.summary" label={field('ai_summary')} multiline />
          <Tri path="ai_policy.disclosure_required" label={field('disclosure_required')} />
          <Tri path="ai_policy.ai_text_allowed" label={field('ai_text_allowed')} />
          <Tri path="ai_policy.ai_authorship_allowed" label={field('ai_authorship_allowed')} />
        </div>
        <div className="mt-3">
          <Checks path="ai_policy.disclosure_placement" label={field('placement')} options={PLACEMENTS.map((v) => [v, t(`web.venues.placement.${v}`)])} />
        </div>
        <Source field="ai_policy" />
      </Section>
      <Section title={t('web.venues.field.warnings')}>
        <Rows path="warnings" add={t('web.venues.add_warning')} blank={(n) => ({ code: `warning_${n}` })}>
          {(at) => (
            <div className={grid}>
              <Text path={`${at}.code`} label={field('warning_code')} />
              <Text path={`${at}.note`} label={field('warning_note')} />
              <Text path={`${at}.source`} label={field('warning_source')} />
            </div>
          )}
        </Rows>
        <Source field="warnings" />
      </Section>
      <Section title={t('web.venues.field.default_confidence')}>
        <Choose
          path="default_confidence"
          label={field('default_confidence')}
          options={(doc.default_confidence === 'high' ? ['low', 'medium', 'high'] : ['low', 'medium']).map((v) => [v, label(`venues.confidence.${v}`)])}
        />
        <p className="muted mt-1 text-xs">{t('web.venues.hint.confidence')}</p>
      </Section>
    </>
  );
}

function Ranks() {
  const { doc, update } = useContext(FormContext);
  const { t } = useT();
  const rows = list(doc.systems) as SystemRow[];
  const change = (i: number, next: Partial<SystemRow>) =>
    update((d) => ({ ...d, systems: (list(d.systems) as SystemRow[]).map((r, j) => (j === i ? { ...r, ...next } : r)) }));
  return (
    <Rows path="systems" add={t('web.venues.add_rank')} blank={() => ({ id: '', tier: '', edition: '' })}>
      {(_, i) => {
        const row = rows[i]!;
        return (
          <>
            <div className="grid gap-3 sm:grid-cols-3">
              {(['id', 'tier', 'edition'] as const).map((k) => (
                <RankInput key={k} row={row} index={i} name={k} onChange={(v) => change(i, { [k]: v })} />
              ))}
            </div>
            <SourceFields field={`systems.${row.id}`} title={row.id || t('web.venues.section.ranks')} entry={row.source} onChange={(source) => change(i, { source, inline: undefined })} />
          </>
        );
      }}
    </Rows>
  );
}

function RankInput({ row, index, name, onChange }: { row: SystemRow; index: number; name: 'id' | 'tier' | 'edition'; onChange: (v: string) => void }) {
  const { t } = useT();
  const { errors } = useContext(FormContext);
  // a repeated system has an error of its own row: rows with one id share every other path
  const repeated = name === 'id' && errors.some((e) => e.field === `systems.#${index}`);
  return (
    <Control path={repeated ? `systems.#${index}` : `systems.${row.id}${name === 'id' ? '' : `.${name}`}`} label={t(`web.venues.field.system_${name}`)}>
      {(props) => <input {...props} className="input" value={row[name]} onChange={(e) => onChange(e.target.value)} />}
    </Control>
  );
}

// ------------------------------------------------------------------------------------------ the editor

function Editor({
  ws,
  initial,
  detail,
  copied = false,
  onReload,
}: {
  ws: WorkspaceId;
  initial: Obj;
  detail: OwnProfileDetail | null;
  copied?: boolean;
  onReload?: () => void;
}) {
  const { t, label } = useT();
  const { locale } = useIntl();
  const client = useClient();
  const changed = useProfilesChanged(ws);
  const navigate = useNavigate();
  const errorText = useErrorText();
  const { readOnly, hint } = useReadOnly(ws);
  const [doc, setDoc] = useState(initial);
  const [layer, setLayer] = useState<OwnProfileLayer>(detail && detail.layer !== 'builtin' ? detail.layer : readOnly ? 'user' : 'workspace');
  const [errors, setErrors] = useState<ProfileFieldError[]>([]);
  const [failure, setFailure] = useState<unknown>(null);
  const [collision, setCollision] = useState<string[] | null>(null);
  const [stateOwnLeftAlone, setStateOwnLeftAlone] = useState(0);
  const [saving, setSaving] = useState(false);
  const summary = useRef<HTMLDivElement>(null);
  const layerId = useId();
  const editing = detail !== null;
  const blocked = readOnly && layer === 'workspace';

  useEffect(() => {
    if (errors.length) summary.current?.focus();
  }, [errors]);

  const save = async (replace = false) => {
    if (blocked) return;
    setSaving(true);
    setErrors([]);
    setFailure(null);
    setCollision(null);
    setStateOwnLeftAlone(0);
    const profile = toProfile(doc);
    const id = text(profile.id);
    try {
      if (!/^(venue|tier)\/[a-z0-9-]+$/.test(id)) {
        setErrors([{ field: 'id', code: 'invalid_id', message: t('web.venues.bad_id') }]);
        return;
      }
      const kind = text(profile.kind);
      if ((kind === 'tier' || kind === 'venue') && !id.startsWith(`${kind}/`)) {
        const code = copied ? 'copy_kind_mismatch' : 'id_kind_mismatch';
        setErrors([{ field: 'id', code, message: t(`venues.profile.error.${code}`, { kind }) }]);
        return;
      }
      const repeated = repeatedRanks(list(doc.systems) as SystemRow[]);
      if (repeated.length) {
        setErrors(repeated.map((i) => ({ field: `systems.#${i}`, code: 'system_twice', message: t('web.venues.duplicate_rank') })));
        return;
      }
      await client.saveVenueProfile(
        id,
        { layer, workspace: ws, profile, replace, expected_revision: detail?.revision ?? undefined },
        locale,
      );
      await changed();
      void navigate(`/w/${ws}/venues/${id}?layer=${layer}`);
    } catch (error) {
      if (isApiError(error) && error.code === 'venues.profile_invalid') setErrors(list(error.details.errors) as ProfileFieldError[]);
      else if (isApiError(error) && error.code === 'venues.profile_collision') setCollision(list(error.details.layers) as string[]);
      else setFailure(error);
    } finally {
      setSaving(false);
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void save();
  };
  const focusField = (path: string) => {
    const parts = path.split('.');
    for (let n = parts.length; n > 0; n -= 1) {
      const at = parts.slice(0, n).join('.');
      const found = document.getElementById(`pf-${at}`) ?? document.getElementById(`pf-${at}.en`);
      if (found) {
        found.focus();
        found.scrollIntoView?.({ block: 'center' });
        return;
      }
    }
  };
  const conflict = isApiError(failure) && failure.code === 'venues.profile_conflict';
  const fileExists = conflict && failure.details?.reason === 'file_exists';
  const value: Form = { doc, errors, set: (path, v) => setDoc((d) => setPath(d, path, v)), update: (change) => setDoc(change) };

  return (
    <FormContext.Provider value={value}>
      <form onSubmit={submit} noValidate>
        {errors.length > 0 && (
          <div ref={summary} tabIndex={-1} role="alert" className={`mb-4 rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.danger}`} data-testid="profile-errors">
            <p>{t('web.venues.errors', { count: errors.length })}</p>
            <ul className="mt-1 list-disc pl-5">
              {errors.map((e, i) => (
                <li key={`${e.field}-${i}`}>
                  <button type="button" className="underline" onClick={() => focusField(e.field)}>
                    {e.field ? label(`web.venues.field.${e.field.split('.')[0]}`) : t('web.venues.profile')}
                  </button>
                  : {e.message}
                </li>
              ))}
            </ul>
          </div>
        )}
        {detail?.has_comments && (
          <p className={`mb-4 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>{t('web.venues.comments_lost')}</p>
        )}
        {!editing && (
          <div className="mb-4 max-w-sm">
            <label className="label" htmlFor={layerId}>
              {t('web.venues.store')}
            </label>
            <select id={layerId} className="input" value={layer} onChange={(e) => setLayer(e.target.value as OwnProfileLayer)} title={readOnly ? hint : undefined}>
              <option value="workspace" disabled={readOnly}>
                {t('web.venues.store_project')}
              </option>
              <option value="user">{t('web.venues.store_user')}</option>
            </select>
          </div>
        )}
        <Fields editing={editing} />
        {failure !== null && (
          <div role="alert" className={`mb-3 rounded-md border px-4 py-3 text-sm ${TONE_CLASSES.danger}`} data-testid="profile-failure">
            <p>{conflict && !fileExists ? t('web.venues.conflict') : errorText(failure)}</p>
            {conflict && !fileExists && onReload && (
              <button type="button" className="btn btn-sm mt-2" onClick={onReload}>
                {t('web.venues.load_saved')}
              </button>
            )}
          </div>
        )}
        {stateOwnLeftAlone > 0 && (
          <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="state-own-note">
            {t('web.venues.state_own_skipped', { count: stateOwnLeftAlone })}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <button type="submit" className="btn btn-primary" disabled={saving || blocked} title={blocked ? hint : undefined} aria-busy={saving}>
            {t('common.save')}
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => {
              const res = stateOwnReport(doc, today());
              setDoc(res.doc);
              setStateOwnLeftAlone(res.leftAlone);
            }}
          >
            {t('web.venues.state_own')}
          </button>
          <Link className="btn btn-ghost" to={`/w/${ws}/venues`}>
            {t('common.cancel')}
          </Link>
        </div>
      </form>
      {collision && (
        <Dialog
          open
          onClose={() => setCollision(null)}
          title={t('web.venues.collision.title')}
          footer={
            <>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setCollision(null);
                  setTimeout(() => focusField('id'), 0);
                }}
              >
                {t('web.venues.collision.other')}
              </button>
              <button type="button" className="btn btn-primary" onClick={() => void save(true)}>
                {t('web.venues.collision.replace')}
              </button>
            </>
          }
        >
          <p className="text-sm">
            {collision.includes(layer)
              ? t('web.venues.collision.body_overwrite', { id: text(doc.id), layer: label(`web.venues.layer.${layer}`) })
              : t('web.venues.collision.body', { id: text(doc.id), layers: collision.map((l) => label(`web.venues.layer.${l}`)).join(', ') })}
          </p>
        </Dialog>
      )}
    </FormContext.Provider>
  );
}

// ------------------------------------------------------------------------------------- starting points

function Start({ ws, onDraft }: { ws: WorkspaceId; onDraft: (doc: Obj, copied: boolean) => void }) {
  const { t, label } = useT();
  const client = useClient();
  const errorText = useErrorText();
  const venues = useVenues(ws);
  const [from, setFrom] = useState<'blank' | 'copy' | 'openalex'>('blank');
  const [kind, setKind] = useState<'venue' | 'tier'>('venue');
  const [name, setName] = useState('');
  const [source, setSource] = useState('');
  const [query, setQuery] = useState('');
  const [candidates, setCandidates] = useState<ProfileDraft['candidates'] | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const ids = { kind: useId(), name: useId(), source: useId(), query: useId() };

  const draft = async (openalexId?: string) => {
    setBusy(true);
    setFailure(null);
    try {
      const answer = await client.draftVenueProfile(
        from === 'blank'
          ? { from, kind, name, workspace: ws }
          : from === 'copy'
            ? { from, source_id: source, name, workspace: ws }
            : { from, query, openalex_id: openalexId, workspace: ws },
      );
      if (answer.profile) onDraft(answer.profile, from === 'copy');
      else setCandidates(answer.candidates);
    } catch (error) {
      setFailure(error);
    } finally {
      setBusy(false);
    }
  };
  const ready = from === 'blank' ? true : from === 'copy' ? source !== '' : query.trim() !== '';
  return (
    <form
      className="grid max-w-xl gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) void draft();
      }}
    >
      <fieldset className="grid gap-1 text-sm">
        <legend className="label">{t('web.venues.start.legend')}</legend>
        {(['blank', 'copy', 'openalex'] as const).map((value) => (
          <label key={value} className="flex items-center gap-2">
            <input type="radio" name="from" checked={from === value} onChange={() => setFrom(value)} />
            {t(`web.venues.start.${value}`)}
          </label>
        ))}
      </fieldset>
      {from === 'blank' && (
        <div>
          <label className="label" htmlFor={ids.kind}>
            {t('web.venues.field.kind')}
          </label>
          <select id={ids.kind} className="input" value={kind} onChange={(e) => setKind(e.target.value as 'venue' | 'tier')}>
            {(['venue', 'tier'] as const).map((k) => (
              <option key={k} value={k}>
                {label(`venues.kind.${k}`)}
              </option>
            ))}
          </select>
        </div>
      )}
      {from === 'copy' && (
        <div>
          <label className="label" htmlFor={ids.source}>
            {t('web.venues.start.source')}
          </label>
          <select id={ids.source} className="input" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">—</option>
            {(venues.data?.profiles ?? []).map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
      )}
      {from !== 'openalex' ? (
        <div>
          <label className="label" htmlFor={ids.name}>
            {t('web.venues.start.name')}
          </label>
          <input id={ids.name} className="input" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
      ) : (
        <div>
          <label className="label" htmlFor={ids.query}>
            {t('web.venues.start.query')}
          </label>
          <input id={ids.query} className="input" value={query} onChange={(e) => setQuery(e.target.value)} />
          <p className="muted mt-1 text-xs">{t('web.venues.start.openalex_note')}</p>
        </div>
      )}
      {candidates && (
        <div data-testid="openalex-candidates">
          <p className="text-sm">{candidates.length ? t('web.venues.start.several') : t('web.venues.start.nothing')}</p>
          <ul className="mt-1 grid gap-1">
            {candidates.map((c) => (
              <li key={c.openalex_id}>
                <button type="button" className="btn btn-sm w-full justify-start text-left" disabled={busy} onClick={() => void draft(c.openalex_id)}>
                  {[c.name, c.issn, c.publisher, c.openalex_id].filter(Boolean).join(' · ')}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {failure !== null && (
        <p role="alert" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {errorText(failure)}
        </p>
      )}
      <div>
        <button type="submit" className="btn btn-primary" disabled={!ready || busy} aria-busy={busy}>
          {t(from === 'openalex' ? 'web.venues.start.search' : 'web.venues.start.go')}
        </button>
      </div>
    </form>
  );
}

export function VenueProfileNewPage() {
  const ws = useParams().ws as WorkspaceId;
  const { t } = useT();
  const client = useClient();
  const [params] = useSearchParams();
  const copyOf = params.get('from');
  const copyLayer = (params.get('layer') as ProfileLayer | null) ?? undefined;
  const [draft, setDraft] = useState<Obj | null>(null);
  const [copied, setCopied] = useState(Boolean(copyOf));
  const [failure, setFailure] = useState<unknown>(null);
  useEffect(() => {
    if (!copyOf) return;
    let live = true;
    client.draftVenueProfile({ from: 'copy', source_id: copyOf, source_layer: copyLayer, workspace: ws }).then(
      (answer) => {
        if (live && answer.profile) {
          setCopied(true);
          setDraft(toForm(answer.profile));
        }
      },
      (error: unknown) => live && setFailure(error),
    );
    return () => {
      live = false;
    };
  }, [client, copyOf, copyLayer, ws]);
  return (
    <>
      <PageHeader title={t('web.venues.new')} />
      {draft ? (
        <Editor ws={ws} initial={draft} detail={null} copied={copied} />
      ) : failure !== null ? (
        <ErrorState error={failure} />
      ) : copyOf ? (
        <Loading />
      ) : (
        <Start
          ws={ws}
          onDraft={(profile, isCopy) => {
            setCopied(isCopy);
            setDraft(toForm({ default_confidence: 'low', ...obj(profile) }));
          }}
        />
      )}
    </>
  );
}

export function VenueProfileEditPage() {
  const { ws, kind, slug } = useParams() as { ws: WorkspaceId; kind: string; slug: string };
  const [params] = useSearchParams();
  const { t } = useT();
  const id = `${kind}/${slug}`;
  const profile = useVenueProfile(ws, id, (params.get('layer') as OwnProfileLayer | null) ?? undefined);
  const [version, setVersion] = useState(0);
  // the form keeps what was loaded: a refetch in the background, also one that fails, must not take away what is being typed
  const [loaded, setLoaded] = useState<OwnProfileDetail | null>(null);
  useEffect(() => {
    if (!loaded && profile.data && !profile.isFetching) setLoaded(profile.data);
  }, [loaded, profile.data, profile.isFetching]);
  const reload = () => {
    void profile.refetch().then((r) => {
      if (r.data) {
        setLoaded(r.data);
        setVersion((v) => v + 1);
      }
    });
  };
  return (
    <>
      <PageHeader title={t('web.venues.edit_title', { id })} />
      {loaded && profile.isError && <NotCurrentNotice error={profile.error} onRetry={() => void profile.refetch()} className="mb-4" />}
      {!loaded ? (
        profile.isError ? <ErrorState error={profile.error} onRetry={() => void profile.refetch()} /> : <Loading />
      ) : loaded.layer === 'builtin' ? (
        <p className="text-sm">
          {t('web.venues.builtin_no_edit')}{' '}
          <Link className="underline" to={`/w/${ws}/venues/new?from=${id}&layer=builtin`}>
            {t('web.venues.copy')}
          </Link>
        </p>
      ) : (
        <Editor key={version} ws={ws} initial={toForm(loaded.profile)} detail={loaded} onReload={reload} />
      )}
    </>
  );
}
