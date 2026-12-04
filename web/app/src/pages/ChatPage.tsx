/**
 * Chat with the foreground orchestrator over AG-UI (lazy-loaded route: @ag-ui/client pulls in
 * rxjs, protobuf and zod). `POST /api/workspaces/{ws}/chat` with `HttpAgent`; the client holds the
 * history (resume path A in docs/dev/api-notes/agui-and-web-stack.md §6.1): an AskUser question
 * (`ask_user_question` tool call listed in `pendingToolCallIds`) is answered by appending a
 * `tool` message `{header: [labels]}` (or the harness's DECLINED sentence) and running again.
 * Tool approvals (`requires_approval=True` → RUN_FINISHED outcome `interrupt`) are answered with
 * `resume[]` entries `{approved}` (notes §6.2).
 *
 * Files attached to a conversation (ChatAttachments) belong to its `threadId`: the server searches
 * them for this conversation only, and "New conversation" deletes them with the old thread.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { useParams } from 'react-router';
import { buildResumeArray, HttpAgent, randomUUID, type Message, type RunAgentParameters } from '@ag-ui/client';
import { CLIENT_HEADER, CLIENT_ID } from '@orange/sdk';
import { authStore } from '../auth/authStore';
import ChatAttachments from '../components/ChatAttachments';
import Markdown from '../components/Markdown';
import { Badge, PageHeader, TONE_CLASSES } from '../components/ui';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';
import { useServices } from '../services';

export const ASK_USER_TOOL = 'ask_user_question';
/** pydantic_ai_harness `ask_user.DECLINED`: what the model expects when the user declines. */
export const ASK_USER_DECLINED = 'The user declined to answer. Continue without the answer, or ask differently if it is essential.';

type Interrupt = Parameters<typeof buildResumeArray>[0][number];
type ResumeResponse = Parameters<typeof buildResumeArray>[1][string];

interface AskOption {
  label: string;
  description?: string;
}
interface AskQuestion {
  header: string;
  question: string;
  options: AskOption[];
  multi_select?: boolean;
}

interface ToolCallView {
  id: string;
  name: string;
  args: string;
}

function parseAskArgs(args: string): AskQuestion[] {
  try {
    const parsed = JSON.parse(args) as { questions?: AskQuestion[] };
    return Array.isArray(parsed.questions) ? parsed.questions.filter((q) => q && typeof q.header === 'string') : [];
  } catch {
    return [];
  }
}

function textOf(content: unknown): string {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((part) => (part && typeof part === 'object' && 'text' in part ? String((part as { text: unknown }).text) : ''))
      .join('');
  }
  return '';
}

export default function ChatPage() {
  const { ws = '' } = useParams();
  const { client, chatFetch } = useServices();
  const { t } = useT();
  usePageTitle(t('web.chat.title'), ws);
  const [threadId, setThreadId] = useState(() => randomUUID());
  const agent = useMemo(
    () =>
      new HttpAgent({
        url: client.chatUrl(ws),
        threadId,
        headers: { [CLIENT_HEADER]: CLIENT_ID },
        // An expired session (401) shows the "run orange web again" page, like every other request.
        fetch: async (url: string, init: RequestInit) => {
          const res = await (chatFetch ?? globalThis.fetch)(url, init);
          if (res.status === 401) authStore.markUnauthorized();
          return res;
        },
      }),
    [client, ws, threadId, chatFetch],
  );
  const [messages, setMessages] = useState<Message[]>([]);
  const [pending, setPending] = useState<string[]>([]);
  const [interrupts, setInterrupts] = useState<Interrupt[]>([]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => () => agent.abortRun(), [agent]);
  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: 'end' });
  }, [messages, pending]);

  const run = useCallback(async (params: RunAgentParameters = {}) => {
    setRunning(true);
    setError(null);
    setPending([]);
    setInterrupts([]);
    try {
      await agent.runAgent(
        params,
        {
          onMessagesChanged: ({ messages: m }) => setMessages([...m]),
          onRunFinishedEvent: (finished) => {
            if (finished.outcome === 'success') setPending(finished.pendingToolCallIds ?? []);
            else if (finished.outcome === 'interrupt') setInterrupts(finished.interrupts ?? []);
          },
          onRunErrorEvent: ({ event }) => setError(event.message || t('web.chat.error')),
        },
      );
    } catch (err) {
      if (!(err instanceof DOMException && err.name === 'AbortError')) {
        setError(err instanceof Error && err.message ? err.message : t('web.chat.error'));
      }
    } finally {
      setMessages([...agent.messages]);
      setRunning(false);
    }
  }, [agent, t]);

  const send = (e?: FormEvent) => {
    e?.preventDefault();
    const text = input.trim();
    // An open AskUser question or approval must be answered first: a new user message would leave
    // a tool call without a result in the history (providers reject that).
    if (!text || running || askCards.length > 0 || interrupts.length > 0) return;
    agent.addMessage({ id: randomUUID(), role: 'user', content: text });
    setMessages([...agent.messages]);
    setInput('');
    void run();
  };

  const answer = (toolCallId: string, answers: Record<string, string[]> | 'declined') => {
    const content = answers === 'declined' ? ASK_USER_DECLINED : JSON.stringify(answers);
    agent.addMessage({ id: randomUUID(), role: 'tool', toolCallId, content });
    setMessages([...agent.messages]);
    void run();
  };

  /** All interrupts of a run are answered together (resume[] with `int-<toolCallId>` ids). */
  const resolveInterrupts = (decisions: Record<string, boolean>) => {
    const responses: Record<string, ResumeResponse> = {};
    for (const intr of interrupts) {
      responses[intr.id] = decisions[intr.id]
        ? { status: 'resolved', payload: { approved: true } }
        : { status: 'resolved', payload: { approved: false, reason: t('web.chat.denied_reason') } };
    }
    void run({ resume: buildResumeArray(interrupts, responses) });
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send();
    }
  };

  const toolResults = new Set(messages.filter((m) => m.role === 'tool').map((m) => (m as { toolCallId: string }).toolCallId));
  const calls = new Map<string, ToolCallView>();
  for (const m of messages) {
    if (m.role === 'assistant') for (const c of m.toolCalls ?? []) calls.set(c.id, { id: c.id, name: c.function.name, args: c.function.arguments });
  }
  const askCards = pending.map((id) => calls.get(id)).filter((c): c is ToolCallView => !!c && c.name === ASK_USER_TOOL && !toolResults.has(c.id));

  return (
    <div className="flex h-[calc(100vh-11rem)] min-h-[28rem] flex-col">
      <PageHeader
        title={t('web.chat.title')}
        subtitle={t('web.chat.subtitle')}
        actions={
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              agent.abortRun();
              // the old conversation's attached files go with it (best effort: unused ones expire anyway)
              void client.dropChatAttachments(ws, threadId).catch(() => undefined);
              setMessages([]);
              setPending([]);
              setInterrupts([]);
              setError(null);
              setThreadId(randomUUID());
            }}
          >
            {t('web.chat.new')}
          </button>
        }
      />
      <div className="card flex-1 overflow-y-auto p-4" role="log" aria-live="polite" aria-label={t('web.chat.log')}>
        {messages.length === 0 && <p className="muted py-10 text-center text-sm">{t('web.chat.empty')}</p>}
        <ol className="grid gap-4">
          {messages.map((m) => {
            if (m.role === 'user') {
              return (
                <li key={m.id} className="flex justify-end">
                  <div className="max-w-[80%] rounded-lg bg-accent-50 px-3 py-2 text-sm whitespace-pre-wrap dark:bg-stone-800">{textOf(m.content)}</div>
                </li>
              );
            }
            if (m.role === 'assistant') {
              const text = textOf(m.content);
              const toolCalls = m.toolCalls ?? [];
              if (!text && toolCalls.length === 0) return null;
              return (
                <li key={m.id} className="grid gap-2">
                  {text && <Markdown>{text}</Markdown>}
                  {toolCalls.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {toolCalls.map((c) => {
                        const done = toolResults.has(c.id);
                        const waiting = pending.includes(c.id) || interrupts.some((i) => i.toolCallId === c.id);
                        const state = done ? 'done' : waiting ? 'waiting' : running ? 'running' : 'no_result';
                        const icon = { done: '✓', waiting: '?', running: '…', no_result: '–' }[state];
                        const tone = ({ done: 'success', waiting: 'warning', running: 'progress', no_result: 'neutral' } as const)[state];
                        return (
                          <Badge key={c.id} tone={tone}>
                            <span aria-hidden="true">{icon}</span>
                            <span className="font-mono">{c.function.name}</span>
                            <span className="sr-only">{t(`web.chat.tool_${state}`)}</span>
                          </Badge>
                        );
                      })}
                    </div>
                  )}
                </li>
              );
            }
            return null;
          })}
        </ol>
        {askCards.map((c) => (
          <AskUserCard key={c.id} args={c.args} disabled={running} onSubmit={(a) => answer(c.id, a)} />
        ))}
        {interrupts.length > 0 && (
          <ApprovalCard interrupts={interrupts} calls={calls} disabled={running} onSubmit={resolveInterrupts} />
        )}
        {running && (
          <p className="muted mt-3 text-sm" role="status">
            {t('web.chat.thinking')}
          </p>
        )}
        {error && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {error}
          </p>
        )}
        <div ref={endRef} />
      </div>
      <form onSubmit={send} className="mt-3 flex items-end gap-2">
        <label htmlFor="chat-input" className="sr-only">
          {t('web.chat.input')}
        </label>
        <textarea
          id="chat-input"
          className="input min-h-12 flex-1 resize-y"
          rows={2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={t('web.chat.placeholder')}
        />
        {running ? (
          <button type="button" className="btn" onClick={() => agent.abortRun()}>
            {t('web.chat.stop')}
          </button>
        ) : (
          <button type="submit" className="btn btn-primary" disabled={!input.trim() || askCards.length > 0 || interrupts.length > 0}>
            {t('web.chat.send')}
          </button>
        )}
      </form>
      <ChatAttachments ws={ws} threadId={threadId} disabled={running} />
      {(askCards.length > 0 || interrupts.length > 0) && (
        <p className="muted mt-1 text-xs" data-testid="chat-answer-first">
          {t('web.chat.answer_first')}
        </p>
      )}
    </div>
  );
}

/**
 * AskUser question card: options per question (single or multi select) plus an "Other" free-text
 * answer → `{header: [labels]}`; "Decline" sends the DECLINED sentence. Arguments that cannot be
 * read are shown raw, with Decline as the way out.
 */
export function AskUserCard({
  args,
  disabled,
  onSubmit,
}: {
  args: string;
  disabled?: boolean;
  onSubmit: (answers: Record<string, string[]> | 'declined') => void;
}) {
  const { t } = useT();
  const questions = useMemo(() => parseAskArgs(args), [args]);
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [other, setOther] = useState<Record<string, string>>({});
  const answers = (q: AskQuestion) => {
    const text = (other[q.header] ?? '').trim();
    const picked = selected[q.header] ?? [];
    if (!text) return picked;
    return q.multi_select ? [...picked, text] : [text];
  };
  const complete = questions.length > 0 && questions.every((q) => answers(q).length > 0);

  const toggle = (q: AskQuestion, label: string) => {
    if (!q.multi_select) setOther((prev) => ({ ...prev, [q.header]: '' }));
    setSelected((prev) => {
      const cur = prev[q.header] ?? [];
      const next = q.multi_select ? (cur.includes(label) ? cur.filter((l) => l !== label) : [...cur, label]) : [label];
      return { ...prev, [q.header]: next };
    });
  };

  if (questions.length === 0) {
    return (
      <div className={`mt-4 rounded-lg border p-4 text-sm ${TONE_CLASSES.danger}`} role="alert" data-testid="ask-user-invalid">
        <p className="mb-2 font-medium">{t('web.chat.ask_invalid')}</p>
        <pre className="mb-3 max-h-40 overflow-auto rounded bg-white/60 p-2 font-mono text-xs whitespace-pre-wrap dark:bg-stone-900/60">
          {args.slice(0, 2000) || '—'}
        </pre>
        <button type="button" className="btn btn-sm" disabled={disabled} onClick={() => onSubmit('declined')}>
          {t('web.chat.decline')}
        </button>
      </div>
    );
  }

  return (
    <form
      className={`mt-4 rounded-lg border p-4 ${TONE_CLASSES.warning}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (!complete) return;
        onSubmit(Object.fromEntries(questions.map((q) => [q.header, answers(q)])));
      }}
      aria-label={t('web.chat.ask_title')}
      data-testid="ask-user"
    >
      <p className="mb-2 text-xs font-semibold tracking-wide">{t('web.chat.ask_title')}</p>
      {questions.map((q, qi) => (
        <fieldset key={q.header} className="mb-3">
          <legend className="mb-1 text-sm font-medium">
            <span className="muted mr-1">{q.header}:</span> {q.question}
          </legend>
          <div className="flex flex-wrap gap-2">
            {q.options.map((o) => {
              const on = (selected[q.header] ?? []).includes(o.label);
              return (
                <button
                  key={o.label}
                  type="button"
                  className={`btn btn-sm flex-col items-start text-left ${on ? 'btn-primary' : ''}`}
                  aria-pressed={on}
                  disabled={disabled}
                  onClick={() => toggle(q, o.label)}
                >
                  <span>{o.label}</span>
                  {o.description && <span className="text-[11px] font-normal opacity-90">{o.description}</span>}
                </button>
              );
            })}
          </div>
          <label className="mt-2 flex items-center gap-2 text-xs" htmlFor={`ask-other-${qi}`}>
            <span className="shrink-0">{t('web.chat.other')}</span>
            <input
              id={`ask-other-${qi}`}
              className="input py-1 text-sm"
              value={other[q.header] ?? ''}
              disabled={disabled}
              onChange={(e) => {
                const value = e.target.value;
                setOther((prev) => ({ ...prev, [q.header]: value }));
                if (!q.multi_select && value.trim()) setSelected((prev) => ({ ...prev, [q.header]: [] }));
              }}
            />
          </label>
          {q.multi_select && <p className="muted mt-1 text-xs">{t('web.chat.multi_select')}</p>}
        </fieldset>
      ))}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn btn-primary btn-sm" disabled={!complete || disabled}>
          {t('web.chat.answer')}
        </button>
        <button type="button" className="btn btn-sm" disabled={disabled} onClick={() => onSubmit('declined')}>
          {t('web.chat.decline')}
        </button>
      </div>
    </form>
  );
}

/** Approval of tool calls the agent may not run on its own (`requires_approval`, outcome `interrupt`). */
export function ApprovalCard({
  interrupts,
  calls,
  disabled,
  onSubmit,
}: {
  interrupts: Interrupt[];
  calls: Map<string, ToolCallView>;
  disabled?: boolean;
  onSubmit: (decisions: Record<string, boolean>) => void;
}) {
  const { t } = useT();
  const [decisions, setDecisions] = useState<Record<string, boolean>>({});
  const decide = (id: string, approved: boolean) => {
    const next = { ...decisions, [id]: approved };
    setDecisions(next);
    if (interrupts.every((i) => i.id in next)) onSubmit(next);
  };
  return (
    <div className={`mt-4 grid gap-3 rounded-lg border p-4 ${TONE_CLASSES.warning}`} role="group" aria-label={t('web.chat.approval_title')} data-testid="approval">
      <p className="text-xs font-semibold tracking-wide">{t('web.chat.approval_title')}</p>
      {interrupts.map((intr) => {
        const call = intr.toolCallId ? calls.get(intr.toolCallId) : undefined;
        const decided = decisions[intr.id];
        return (
          <div key={intr.id} className="grid gap-2 text-sm">
            <p>{intr.message || t('web.chat.approval_default', { tool: call?.name ?? intr.reason })}</p>
            {call && (
              <pre className="max-h-32 overflow-auto rounded bg-white/60 p-2 font-mono text-xs whitespace-pre-wrap dark:bg-stone-900/60">
                {call.name}({call.args})
              </pre>
            )}
            <div className="flex gap-2">
              <button
                type="button"
                className={`btn btn-sm ${decided === true ? 'btn-primary' : ''}`}
                aria-pressed={decided === true}
                disabled={disabled}
                onClick={() => decide(intr.id, true)}
              >
                {t('web.chat.approve')}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${decided === false ? 'btn-danger' : ''}`}
                aria-pressed={decided === false}
                disabled={disabled}
                onClick={() => decide(intr.id, false)}
              >
                {t('web.chat.deny')}
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
