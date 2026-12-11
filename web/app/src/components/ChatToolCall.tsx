/**
 * One expandable tool-call row in the chat transcript (replaces the old name-only badge).
 *
 * The row shows a state icon, the localized tool label (`capabilities.tool.<name>`, falling back to
 * the name), the plain name in monospace and the state text. A disclosure button reveals the
 * arguments and the result (pretty-printed JSON when it parses, else raw text), clipped at 4000
 * characters with a "Show all" toggle. Everything is rendered as text in `<pre>`, never as HTML or
 * Markdown. A result naming a `job_id` gets a live job card underneath (ChatJobCard).
 */
import { useId, useState } from 'react';
import { useT } from '../i18n/useT';
import ChatJobCard from './ChatJobCard';
import { Badge, TONE_CLASSES, type Tone } from './ui';

export type ToolCallState = 'done' | 'failed' | 'waiting' | 'running' | 'no_result';

export interface ToolCallView {
  id: string;
  name: string;
  args: string;
}

export interface ToolResultView {
  content: string;
  error?: string;
}

const CLIP = 4000;
const STATE_ICON: Record<ToolCallState, string> = { done: '✓', failed: '⚠', waiting: '?', running: '…', no_result: '–' };
const STATE_TONE: Record<ToolCallState, Tone> = { done: 'success', failed: 'danger', waiting: 'warning', running: 'progress', no_result: 'neutral' };

/** Pretty-print JSON when it parses; otherwise return the text unchanged. */
function pretty(text: string): string {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

/** The top-level string `job_id` of a tool result, when it parses to an object that has one. */
export function resultJobId(content: string | undefined): string | null {
  if (!content) return null;
  try {
    const parsed = JSON.parse(content) as Record<string, unknown>;
    return parsed && typeof parsed === 'object' && typeof parsed.job_id === 'string' ? parsed.job_id : null;
  } catch {
    return null;
  }
}

function ValueBlock({ title, text, danger }: { title: string; text: string; danger?: boolean }) {
  const { t } = useT();
  const [showAll, setShowAll] = useState(false);
  const long = text.length > CLIP;
  const shown = showAll || !long ? text : text.slice(0, CLIP) + '…';
  return (
    <div className="mt-2">
      <p className="label mb-1">{title}</p>
      <pre
        className={`max-h-64 overflow-auto rounded border p-2 font-mono text-xs whitespace-pre-wrap ${
          danger ? TONE_CLASSES.danger : 'border-stone-200 bg-stone-50 dark:border-stone-700 dark:bg-stone-900'
        }`}
      >
        {shown}
      </pre>
      {long && (
        <button type="button" className="btn btn-sm mt-1" aria-pressed={showAll} onClick={() => setShowAll((v) => !v)}>
          {showAll ? t('web.chat.tool_show_less') : t('web.chat.tool_show_all')}
        </button>
      )}
    </div>
  );
}

export default function ChatToolCall({
  call,
  result,
  state,
  ws,
}: {
  call: ToolCallView;
  result: ToolResultView | undefined;
  state: ToolCallState;
  ws: string;
}) {
  const { t, has } = useT();
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const labelKey = `capabilities.tool.${call.name}`;
  const label = has(labelKey) ? t(labelKey) : call.name;
  const jobId = resultJobId(result?.content);
  let alreadyRunning = false;
  if (result) {
    try {
      const parsed = JSON.parse(result.content) as { started?: boolean; reason?: string };
      alreadyRunning = parsed?.started === false && parsed?.reason === 'already_running';
    } catch {
      /* not JSON */
    }
  }

  const noResultText =
    state === 'running'
      ? t('web.chat.tool_no_result_yet')
      : state === 'waiting'
        ? t('web.chat.tool_waiting_answer')
        : t('web.chat.tool_not_run');

  return (
    <div className="rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid="tool-call">
      <div className="flex flex-wrap items-center gap-2">
        <span aria-hidden="true">{STATE_ICON[state]}</span>
        <span>{label}</span>
        <span className="font-mono text-xs">{call.name}</span>
        <Badge tone={STATE_TONE[state]}>{t(`web.chat.tool_${state}`)}</Badge>
        <button
          type="button"
          className="btn btn-sm ml-auto"
          aria-expanded={open}
          aria-controls={detailsId}
          aria-label={t('web.chat.tool_details_named', { tool: label })}
          onClick={() => setOpen((v) => !v)}
        >
          <span aria-hidden="true">{open ? '▾' : '▸'}</span>
        </button>
      </div>
      {jobId && <ChatJobCard ws={ws} jid={jobId} alreadyRunning={alreadyRunning} />}
      {/* Always mounted so aria-controls resolves; hidden until expanded. */}
      <div id={detailsId} hidden={!open} className="mt-1">
        <ValueBlock title={t('web.chat.tool_arguments')} text={pretty(call.args)} />
        {result ? (
          <ValueBlock title={t('web.chat.tool_result')} text={pretty(result.content)} danger={Boolean(result.error)} />
        ) : (
          <p className="muted mt-2 text-xs">{noResultText}</p>
        )}
        <p className="muted mt-2 text-xs">{t('web.chat.tool_masked_note')}</p>
      </div>
    </div>
  );
}