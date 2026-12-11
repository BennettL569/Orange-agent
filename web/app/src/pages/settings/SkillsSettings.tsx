/**
 * Skills (plan §5.8, §5.17 item 9): the effective skills by layer, builtin overrides with their update
 * diffs, and script consent. A builtin can be copied to your skills or to this project (the copy then
 * replaces it); when the builtin changes, Orange shows the differences and you follow the update or
 * keep your copy. A skill with scripts needs your confirmation before any run — Orange never runs
 * skill scripts automatically, and the confirmation covers exactly the current files.
 *
 * Diff text is untrusted: it is rendered as monospace text with `+` / `-` lines coloured (the signs
 * stay, so the meaning is not carried by colour alone), never as HTML.
 */
import { useState } from 'react';
import type { SkillInfo, SkillScope, WorkspaceId } from '@orange/sdk';
import {
  useConfirmSkillScripts,
  useKeepSkill,
  useOverrideSkill,
  useRevokeSkillScripts,
  useSkillDiff,
  useSkillOverrides,
  useSkillScripts,
  useSkills,
} from '../../api/hooks';
import { useReadOnly } from '../../api/useReadOnly';
import { useToast } from '../../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';

/** Unified diff as text: `+` lines green, `-` lines red, the signs kept (never HTML). File headers
 * (`--- ` / `+++ `) and hunk markers (`@@`) are not coloured as removed / added. */
function DiffText({ text }: { text: string }) {
  if (!text) return null;
  return (
    <pre className="max-h-64 overflow-auto rounded border border-stone-200 bg-stone-50 p-2 font-mono text-xs whitespace-pre-wrap dark:border-stone-700 dark:bg-stone-900">
      {text.split('\n').map((line, i) => (
        <span
          key={i}
          className={
            line.startsWith('--- ') || line.startsWith('+++ ') || line.startsWith('@@')
              ? undefined
              : line.startsWith('+')
                ? 'text-emerald-700 dark:text-emerald-300'
                : line.startsWith('-')
                  ? 'text-red-700 dark:text-red-300'
                  : undefined
          }
        >
          {line}
          {'\n'}
        </span>
      ))}
    </pre>
  );
}

function scriptsStatus(skill: SkillInfo): 'none' | 'needs' | 'confirmed' {
  if (skill.scripts_confirmed) return 'confirmed';
  if (skill.requires_confirmation) return 'needs';
  return 'none';
}

export function SkillsSettings({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  return (
    <Section id="settings-skills" title={t('web.settings.skills.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.skills.intro')}</p>
      <OverrideBanner ws={ws} />
      <SkillList ws={ws} />
    </Section>
  );
}

function OverrideBanner({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const overrides = useSkillOverrides(ws);
  // "Needs review" = the builtin changed and still ships; a removed builtin cannot be followed.
  const changed = (overrides.data ?? []).filter((o) => o.builtin_changed && !o.builtin_removed);
  if (changed.length === 0) return null;
  return (
    <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="skills-banner">
      {t('web.settings.skills.banner', { count: changed.length })}
    </p>
  );
}

function SkillList({ ws }: { ws: WorkspaceId }) {
  const { t, has } = useT();
  const skills = useSkills(ws);
  const overrides = useSkillOverrides(ws);
  const override = useOverrideSkill(ws);
  const keep = useKeepSkill(ws);
  const confirm = useConfirmSkillScripts(ws);
  const revoke = useRevokeSkillScripts(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [diffTarget, setDiffTarget] = useState<{ name: string; scope: SkillScope } | null>(null);
  const [scriptsTarget, setScriptsTarget] = useState<{ name: string; scope: SkillScope } | null>(null);
  const [takeTarget, setTakeTarget] = useState<{ name: string; scope: SkillScope; editsLost: boolean } | null>(null);

  if (skills.isPending) return <Loading />;
  if (skills.isError) return <ErrorState error={skills.error} onRetry={() => void skills.refetch()} />;
  const ovMap = new Map((overrides.data ?? []).map((o) => [o.name, o]));
  const overridesKnown = overrides.isSuccess;
  const busy = override.isPending || keep.isPending || confirm.isPending || revoke.isPending;

  const doOverride = (name: string, scope: SkillScope, overwrite: boolean, taken: boolean) => {
    if (readOnly && scope === 'project') return;
    override.mutate(
      { name, body: { scope, workspace: scope === 'project' ? ws : undefined, overwrite } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t(taken ? 'web.settings.skills.taken' : 'web.settings.skills.copied', { name }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  const doKeep = (name: string, scope: SkillScope) => {
    if (readOnly && scope === 'project') return;
    keep.mutate(
      { name, body: { scope, workspace: scope === 'project' ? ws : undefined } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.skills.kept', { name }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  const doRevoke = (name: string, scope: SkillScope) => {
    if (readOnly && scope === 'project') return;
    revoke.mutate(
      { name, scope },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.skills.withdrew', { name }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <div data-testid="skills-list">
      {skills.data.items.length === 0 ? (
        <EmptyState>{t('web.settings.skills.empty')}</EmptyState>
      ) : (
        <ul className="grid gap-3">
          {skills.data.items.map((skill) => {
            const ov = ovMap.get(skill.name);
            const isBuiltin = skill.layer === 'builtin';
            const isCopy = !isBuiltin && skill.origin?.kind === 'builtin';
            const scope = skill.layer as SkillScope;
            const status = scriptsStatus(skill);
            // the project layer lives in the workspace (refused read-only); the user layer in ~/.orange
            const blocked = readOnly && scope === 'project';
            return (
              <li key={`${skill.layer}-${skill.name}`} className="rounded-md border border-stone-200 p-3 dark:border-stone-700" data-testid="skill-row">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{skill.name}</span>
                  <Badge tone={isBuiltin ? 'neutral' : skill.layer === 'project' ? 'accent' : 'info'}>
                    {t(`web.settings.skills.layer.${skill.layer}`)}
                  </Badge>
                  {skill.stage && (
                    <Badge>
                      {t('web.settings.skills.stage', {
                        stage: has(`web.settings.skills.stage_name.${skill.stage}`)
                          ? t(`web.settings.skills.stage_name.${skill.stage}`)
                          : skill.stage,
                      })}
                    </Badge>
                  )}
                  <Badge tone={status === 'needs' ? 'warning' : status === 'confirmed' ? 'success' : 'neutral'}>
                    {t(`web.settings.skills.scripts_${status}`)}
                  </Badge>
                  {isCopy && ov?.builtin_changed && !ov?.builtin_removed && <Badge tone="warning">{t('web.settings.skills.badge_changed')}</Badge>}
                  {isCopy && ov?.builtin_removed && <Badge tone="danger">{t('web.settings.skills.badge_removed')}</Badge>}
                  {isCopy && ov?.locally_modified && <Badge tone="info">{t('web.settings.skills.badge_modified')}</Badge>}
                </div>
                <p className="muted mt-1 text-sm">{skill.description}</p>
                {isCopy && ov?.recorded_orange_version && (
                  <p className="muted mt-1 text-xs">{t('web.settings.skills.copied_from', { version: ov.recorded_orange_version })}</p>
                )}
                {(skill.warnings_localized ?? []).length > 0 && (
                  <ul className="mt-1 list-disc pl-5 text-xs text-amber-700 dark:text-amber-300">
                    {(skill.warnings_localized ?? []).map((w, i) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                )}
                <div className="mt-2 flex flex-wrap gap-2">
                  {isBuiltin && (
                    <>
                      <button type="button" className="btn btn-sm" disabled={busy || readOnly} title={readOnly ? hint : undefined} onClick={() => doOverride(skill.name, 'project', false, false)}>
                        {t('web.settings.skills.copy_project')}
                      </button>
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => doOverride(skill.name, 'user', false, false)}>
                        {t('web.settings.skills.copy_user')}
                      </button>
                      <span className="muted w-full text-xs">{t('web.settings.skills.copy_hint')}</span>
                    </>
                  )}
                  {isCopy && (
                    <>
                      <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setDiffTarget({ name: skill.name, scope })}>
                        {t('web.settings.skills.show_changes')}
                      </button>
                      {ov?.builtin_removed ? (
                        <span className="muted w-full text-xs" data-testid="skill-removed-note">
                          {t('web.settings.skills.removed_note')}
                        </span>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busy || blocked}
                            title={blocked ? hint : undefined}
                            onClick={() =>
                              setTakeTarget({
                                name: skill.name,
                                scope,
                                // edits are lost when the copy was edited here, or the override status
                                // is unknown (not loaded / failed) so we cannot rule edits out
                                editsLost: Boolean(ov?.locally_modified) || !overridesKnown || !ov,
                              })
                            }
                          >
                            {t('web.settings.skills.take_new')}
                          </button>
                          <button type="button" className="btn btn-sm" disabled={busy || blocked} title={blocked ? hint : undefined} onClick={() => doKeep(skill.name, scope)}>
                            {t('web.settings.skills.keep')}
                          </button>
                        </>
                      )}
                    </>
                  )}
                  {status === 'needs' && (
                    <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setScriptsTarget({ name: skill.name, scope })}>
                      {t('web.settings.skills.review_scripts')}
                    </button>
                  )}
                  {status === 'confirmed' && (
                    <button type="button" className="btn btn-sm" disabled={busy || blocked} title={blocked ? hint : undefined} onClick={() => doRevoke(skill.name, scope)}>
                      {t('web.settings.skills.withdraw')}
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <DiffDialog ws={ws} target={diffTarget} onClose={() => setDiffTarget(null)} />
      <ScriptsDialog
        ws={ws}
        target={scriptsTarget}
        onClose={() => setScriptsTarget(null)}
        onConfirm={(name, scope, sha) => {
          if (readOnly && scope === 'project') return;
          confirm.mutate(
            { name, body: { scope, workspace: scope === 'project' ? ws : undefined, expected_sha256: sha } },
            {
              onSuccess: () => {
                setScriptsTarget(null);
                toast.push({ kind: 'success', message: t('web.settings.skills.confirmed', { name }) });
              },
              onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
            },
          );
        }}
        pending={confirm.isPending}
        blocked={readOnly && scriptsTarget?.scope === 'project'}
        hint={hint}
      />
      <Dialog
        open={takeTarget !== null}
        title={t('web.settings.skills.take_confirm_title')}
        onClose={() => setTakeTarget(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setTakeTarget(null)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy || (readOnly && takeTarget?.scope === 'project')}
              title={readOnly && takeTarget?.scope === 'project' ? hint : undefined}
              onClick={() => {
                if (takeTarget) doOverride(takeTarget.name, takeTarget.scope, true, true);
                setTakeTarget(null);
              }}
            >
              {t('web.settings.skills.take_confirm')}
            </button>
          </>
        }
      >
        <p className="text-sm">
          {t(takeTarget?.editsLost ? 'web.settings.skills.take_confirm_body' : 'web.settings.skills.take_confirm_neutral', {
            name: takeTarget?.name ?? '',
          })}
        </p>
      </Dialog>
    </div>
  );
}

function DiffDialog({ ws, target, onClose }: { ws: WorkspaceId; target: { name: string; scope: SkillScope } | null; onClose: () => void }) {
  const { t } = useT();
  const diff = useSkillDiff(ws, target?.name ?? null, target?.scope);
  return (
    <Dialog open={target !== null} title={t('web.settings.skills.diff_title', { name: target?.name ?? '' })} onClose={onClose}>
      {diff.isPending ? (
        <Loading />
      ) : diff.isError ? (
        <ErrorState error={diff.error} />
      ) : (
        <div className="grid gap-3" data-testid="skill-diff">
          <div>
            <p className="label mb-1">{t('web.settings.skills.diff_upstream')}</p>
            {diff.data.upstream_diff ? <DiffText text={diff.data.upstream_diff} /> : <p className="muted text-xs">{t('web.settings.skills.diff_empty')}</p>}
          </div>
          <div>
            <p className="label mb-1">{t('web.settings.skills.diff_copy')}</p>
            {diff.data.diff ? <DiffText text={diff.data.diff} /> : <p className="muted text-xs">{t('web.settings.skills.diff_empty')}</p>}
          </div>
        </div>
      )}
    </Dialog>
  );
}

function ScriptsDialog({
  ws,
  target,
  onClose,
  onConfirm,
  pending,
  blocked,
  hint,
}: {
  ws: WorkspaceId;
  target: { name: string; scope: SkillScope } | null;
  onClose: () => void;
  onConfirm: (name: string, scope: SkillScope, sha: string) => void;
  pending: boolean;
  blocked?: boolean;
  hint?: string;
}) {
  const { t } = useT();
  const scripts = useSkillScripts(ws, target?.name ?? null, target?.scope);
  return (
    <Dialog
      open={target !== null}
      title={t('web.settings.skills.scripts_title', { name: target?.name ?? '' })}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={pending || scripts.isPending || !scripts.data || blocked}
            title={blocked ? hint : undefined}
            onClick={() => target && scripts.data && onConfirm(target.name, target.scope, scripts.data.files_sha256)}
          >
            {t('web.settings.skills.confirm_scripts')}
          </button>
        </>
      }
    >
      {scripts.isPending ? (
        <Loading />
      ) : scripts.isError ? (
        <ErrorState error={scripts.error} />
      ) : (
        <div className="grid gap-2 text-sm" data-testid="skill-scripts">
          {scripts.data.script_files.length === 0 ? (
            <p className="muted">{t('web.settings.skills.no_scripts')}</p>
          ) : (
            <ul className="list-disc pl-5 font-mono text-xs">
              {scripts.data.script_files.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          )}
          <p className="text-amber-700 dark:text-amber-300">{t('web.settings.skills.never_runs')}</p>
          <p className="muted text-xs">{t('web.settings.skills.covers_current')}</p>
        </div>
      )}
    </Dialog>
  );
}