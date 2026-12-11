import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router';
import { ACTIVE_JOB_STATES, CHECKLIST_ITEMS, type ChecklistEntry, type Direction, type WorkspaceId } from '@orange/sdk';
import { useDirection, useJobs, usePutDirection, useScanDirection, useSelectSubdirections } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useToast } from '../components/Toasts';
import { Badge, ErrorState, isStaleConflict, Loading, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';

/** Direction text (PUT with revision) + 6-item clarification checklist + domain scan (plan §5.5). */
export function DirectionPage() {
  const { ws = '' } = useParams();
  const { t, label } = useT();
  const direction = useDirection(ws);
  const jobs = useJobs(ws);
  const save = usePutDirection(ws);
  const scan = useScanDirection(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [text, setText] = useState('');
  /**
   * Revision the draft is based on (captured on the first keystroke); `null` = not editing. Saving
   * sends this, not the latest fetched revision, so a concurrent change (CLI, agent) is refused
   * with 409 instead of being overwritten silently.
   */
  const [baseRevision, setBaseRevision] = useState<number | null>(null);
  const dirty = baseRevision !== null;
  usePageTitle(t('web.direction.title'), ws);

  useEffect(() => {
    if (direction.data && !dirty) setText(direction.data.text);
  }, [direction.data, dirty]);

  if (direction.isPending) return <Loading />;
  if (direction.isError) return <ErrorState error={direction.error} onRetry={() => void direction.refetch()} />;
  const d = direction.data;
  const entries: ChecklistEntry[] = CHECKLIST_ITEMS.map(
    (item) => d.checklist.find((c) => c.item === item) ?? { item, present: false },
  );
  const missing = entries.filter((e) => !e.present).length;
  // Not analyzed yet (no checklist, no kind): the analysis job fills it in (direction.analyzed).
  const analyzed = Boolean(d.kind) || d.checklist.length > 0;
  const rough = d.kind ? d.kind === 'rough' : missing >= 3;
  const activeJobs = (jobs.data ?? []).filter((j) => ACTIVE_JOB_STATES.includes(j.state) && j.state !== 'orphaned');
  const analyzing = activeJobs.find((j) => j.kind === 'analyze');
  const scanning = activeJobs.find((j) => j.kind === 'scan');
  const conflict = save.isError && isStaleConflict(save.error);
  const changedElsewhere = dirty && d.revision !== baseRevision;
  const base = `/w/${encodeURIComponent(ws)}`;

  const onSave = () => {
    if (readOnly) return;
    save.mutate(
      { text, revision: baseRevision ?? d.revision },
      {
        onSuccess: () => {
          setBaseRevision(null);
          toast.push({ kind: 'success', message: t('web.direction.saved') });
        },
      },
    );
  };

  const onScan = () => {
    if (readOnly) return;
    scan.mutate(undefined, {
      onSuccess: (job) =>
        toast.push({
          kind: 'success',
          message: t('web.direction.scan_started', { id: job.id }),
        }),
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  };

  return (
    <>
      <PageHeader title={t('web.direction.title')} subtitle={t('web.direction.subtitle')} />
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-5">
        <Section title={t('web.direction.text')} className="lg:col-span-3">
          <label htmlFor="direction-text" className="sr-only">
            {t('web.direction.text')}
          </label>
          <textarea
            id="direction-text"
            className="input min-h-48 font-serif text-base leading-relaxed"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              if (baseRevision === null) setBaseRevision(d.revision);
            }}
            placeholder={t('web.direction.placeholder')}
            rows={10}
          />
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button type="button" className="btn btn-primary" onClick={onSave} disabled={!dirty || save.isPending || !text.trim() || readOnly} title={readOnly ? hint : undefined}>
              {t('common.save')}
            </button>
            {dirty && (
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setText(d.text);
                  setBaseRevision(null);
                  save.reset();
                }}
              >
                {t('web.direction.discard')}
              </button>
            )}
            <span className="muted text-xs">{t('web.point.revision', { revision: baseRevision ?? d.revision })}</span>
          </div>
          {changedElsewhere && !save.isError && (
            <p role="status" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="direction-changed">
              {t('web.direction.changed_while_editing')}
            </p>
          )}
          {save.isError && (
            <div role="alert" className={`mt-3 flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES[conflict ? 'warning' : 'danger']}`}>
              <span>{conflict ? t('web.direction.conflict') : errorText(save.error)}</span>
              {conflict && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setBaseRevision(null);
                    save.reset();
                    void direction.refetch();
                  }}
                >
                  {t('web.common.refresh')}
                </button>
              )}
            </div>
          )}
        </Section>

        <Section
          title={t('web.direction.checklist')}
          className="lg:col-span-2"
          actions={
            analyzed ? (
              <Badge tone={rough ? 'warning' : 'success'}>{t(rough ? 'web.direction.kind.rough' : 'web.direction.kind.detailed')}</Badge>
            ) : (
              <Badge tone="neutral">{t('web.direction.kind.unknown')}</Badge>
            )
          }
        >
          {analyzing && (
            <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="direction-analyzing">
              {t('web.direction.analyzing')}{' '}
              <Link to={`${base}/explore/${encodeURIComponent(analyzing.id)}`}>{analyzing.id}</Link>
            </p>
          )}
          <ul
            className={`grid gap-2 ${analyzing ? 'opacity-60' : ''}`}
            aria-label={t('web.direction.checklist')}
            aria-busy={analyzing ? true : undefined}
          >
            {entries.map((e) => (
              <li key={e.item} className="flex items-start gap-2 text-sm" data-testid={`check-${e.item}`}>
                <span aria-hidden="true" className={`mt-0.5 ${e.present ? 'text-emerald-700 dark:text-emerald-400' : 'text-amber-700 dark:text-amber-400'}`}>
                  {e.present ? '✓' : '○'}
                </span>
                <div className="min-w-0">
                  <p>
                    <span className="font-medium">
                      {label([`explore.checklist.${e.item}`, `direction.checklist.${e.item}`, `web.direction.item.${e.item}`])}
                    </span>{' '}
                    <span className="muted">
                      — {t(!analyzed ? 'web.direction.not_checked' : e.present ? 'web.direction.present' : 'web.direction.missing')}
                    </span>
                  </p>
                  {e.value && <p className="muted text-xs">{e.value}</p>}
                </div>
              </li>
            ))}
          </ul>
          <p className="muted mt-3 text-xs">
            {analyzed ? t(rough ? 'web.direction.rough_hint' : 'web.direction.detailed_hint', { missing }) : t('web.direction.unknown_hint')}
          </p>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button type="button" className="btn btn-primary" onClick={onScan} disabled={scan.isPending || dirty || Boolean(scanning) || readOnly} title={readOnly ? hint : undefined}>
              {t('web.direction.scan')}
            </button>
            {(scan.data ?? scanning) && (
              <Link to={`${base}/explore/${encodeURIComponent((scan.data ?? scanning)!.id)}`} className="text-sm">
                {t('web.direction.view_scan', { id: (scan.data ?? scanning)!.id })}
              </Link>
            )}
          </div>
          {dirty && <p className="muted mt-2 text-xs">{t('web.direction.save_first')}</p>}
        </Section>
        <SubDirections ws={ws} direction={d} />
      </div>
    </>
  );
}

/** Sub-directions proposed by the domain scan; exploration covers only the ticked ones (plan §5.5). */
function SubDirections({ ws, direction: d }: { ws: WorkspaceId; direction: Direction }) {
  const { t, has } = useT();
  /** `low|medium|high` → `explore.level.*`; free text as it is. */
  const level = (value: string) => (has(`explore.level.${value}`) ? t(`explore.level.${value}`) : value);
  const save = useSelectSubdirections(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const subs = d.subdirections ?? [];
  const [picked, setPicked] = useState<string[] | null>(null);
  const current = picked ?? subs.filter((x) => x.selected).map((x) => x.id);
  const base = `/w/${encodeURIComponent(ws)}`;
  if (subs.length === 0) return null;

  const toggle = (id: string) => setPicked(current.includes(id) ? current.filter((x) => x !== id) : [...current, id]);
  const submit = () => {
    if (readOnly) return;
    save.mutate(
      { selected: current, revision: d.revision },
      {
        onSuccess: () => {
          setPicked(null);
          toast.push({ kind: 'success', message: t('web.direction.sub.saved', { count: current.length }) });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <Section title={t('web.direction.sub.title')} className="lg:col-span-5" id="subdirections">
      <p className="muted mb-3 text-sm">{t('web.direction.sub.intro')}</p>
      <fieldset>
        <legend className="sr-only">{t('web.direction.sub.title')}</legend>
        <ul className="grid gap-2 md:grid-cols-2">
          {subs.map((sub) => (
            <li key={sub.id}>
              <label
                className={`flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 text-sm transition-colors ${
                  current.includes(sub.id)
                    ? 'border-accent-500 bg-accent-50 dark:border-accent-500/80 dark:bg-accent-700/15'
                    : 'border-stone-200 hover:bg-stone-50 dark:border-stone-700 dark:hover:bg-stone-800/70'
                }`}
                data-testid={`sub-${sub.id}`}
              >
                <input type="checkbox" className="mt-0.5" checked={current.includes(sub.id)} onChange={() => toggle(sub.id)} />
                <span>
                  <span className="font-medium">{sub.title}</span>
                  {sub.summary && <span className="muted block text-xs">{sub.summary}</span>}
                  <span className="muted block text-xs">
                    {[
                      sub.heat && t('web.direction.sub.heat', { value: level(sub.heat) }),
                      sub.competition && t('web.direction.sub.competition', { value: level(sub.competition) }),
                      sub.compute && t('web.direction.sub.compute', { value: level(sub.compute) }),
                      sub.venue_match && t('web.direction.sub.venue_match', { value: level(sub.venue_match) }),
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button type="button" className="btn btn-primary" disabled={save.isPending || picked === null || current.length === 0 || readOnly} title={readOnly ? hint : undefined} onClick={submit}>
          {t('web.direction.sub.save')}
        </button>
        <Link to={`${base}/explore`} className="text-sm">
          {t('web.direction.sub.go_explore')}
        </Link>
      </div>
    </Section>
  );
}
