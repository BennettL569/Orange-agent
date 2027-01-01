/**
 * Chat with the foreground orchestrator over AG-UI (lazy-loaded route: @ag-ui/client pulls in
 * rxjs, protobuf and zod). `POST /api/workspaces/{ws}/chat` with `HttpAgent`; the client holds the
 * history (resume path A in docs/dev/api-notes/agui-and-web-stack.md §6.1): an AskUser question
 * (`ask_user_question` tool call listed in `pendingToolCallIds`) is answered by appending a
 * `tool` message `{header: [labels]}` (or the harness's DECLINED sentence) and running again.
 * Tool approvals (`requires_approval=True` → RUN_FINISHED outcome `interrupt`) are answered with
 * `resume[]` entries `{approved, editedArgs?}` (notes §6.2; `editedArgs`: for an exploration, whether the
 * explorers are told the user's reasons).
 *
 * The route is `chat/:thread?`: the conversation id is the URL's `thread`, or a fresh draft id when
 * there is none. The first message of a draft replaces the URL with `/chat/<id>`, so a reload reopens
 * the conversation from the server-held history (`GET …/conversations/<id>`), restoring its messages,
 * open AskUser cards and approval interrupts. The conversation list (ChatConversations) sits beside
 * the chat on wide screens and behind a toggle on narrow ones. Tool calls render as expandable rows
 * (ChatToolCall); a result naming a `job_id` gets a live job card (ChatJobCard).
 *
 * Files attached to a conversation (ChatAttachments) belong to its `threadId`: the server searches
 * them for this conversation only. They are removed when the conversation is deleted or after a day
 * without use — "New conversation" no longer deletes them (the old conversation can be reopened); it
 * still drops the attachments of a draft that never got a message.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { useNavigate, useParams } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { buildResumeArray, HttpAgent, randomUUID, type Message, type RunAgentParameters } from '@ag-ui/client';
import { CLIENT_HEADER, CLIENT_ID, isApiError, type WorkspaceId } from '@orange/sdk';
import { useJudgement } from '../api/hooks';
import { qk } from '../api/keys';
import { useReadOnly } from '../api/useReadOnly';
import { authStore } from '../auth/authStore';
import ChatAttachments from '../components/ChatAttachments';
import ChatConversations from '../components/ChatConversations';
import ChatToolCall, { type ToolCallState, type ToolCallView } from '../components/ChatToolCall';
import Markdown from '../components/Markdown';
import { passesOn, ReasonsForStart } from '../components/PassedOnText';
import { ErrorState, Loading, PageHeader, TONE_CLASSES } from '../components/ui';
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
  const { ws = '', thread } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { client, chatFetch } = useServices();
  const { t, tryT } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  usePageTitle(t('web.chat.title'), ws);
  const base = `/w/${encodeURIComponent(ws)}`;
  // The conversation id is the URL's thread, or a fresh draft id when there is none.
  const [draftId, setDraftId] = useState(() => randomUUID());
  const threadId = thread ?? draftId;
  const isDraft = !thread;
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
  // The conversation currently held in memory, keyed by workspace AND thread (switching workspace
  // with the same thread id reloads); a different key in the URL is (re)loaded.
  const currentKey = `${ws}\n${threadId}`;
  // A fresh draft has nothing to load: it is ready immediately (the textarea is not disabled).
  const [loadedKey, setLoadedKey] = useState<string | null>(isDraft ? currentKey : null);
  const [reloadToken, setReloadToken] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [showList, setShowList] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  // The agent a run captured; callbacks of a stale run (after switching conversation) are ignored.
  const agentRef = useRef(agent);
  agentRef.current = agent;
  // A draft reset in flight: the URL thread lags the reset by a render, so the load effect must not
  // re-load the old thread meanwhile.
  const pendingDraft = useRef<string | null>(null);
  const ready = loadedKey === currentKey && !loading && !loadError;

  useEffect(() => () => agent.abortRun(), [agent]);
  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: 'end' });
  }, [messages, pending]);

  // Reopen a conversation that is not the one already in memory (a reload, or opening another thread).
  useEffect(() => {
    if (pendingDraft.current !== null) {
      if (isDraft) {
        pendingDraft.current = null;
        setLoadedKey(currentKey);
      }
      return; // a draft reset is in flight: never re-load the old thread
    }
    if (currentKey === loadedKey) return;
    let live = true;
    agent.abortRun();
    setMessages([]);
    setPending([]);
    setInterrupts([]);
    setError(null);
    setLoadError(null);
    if (isDraft) {
      setLoadedKey(currentKey); // a fresh draft starts empty; nothing is stored yet
      return;
    }
    setLoading(true);
    client
      .getConversation(ws, threadId)
      .then((view) => {
        if (!live) return;
        agent.setMessages(view.messages as Message[]);
        setMessages([...agent.messages]);
        setPending(view.pending_tool_call_ids);
        setInterrupts(view.interrupts as Interrupt[]);
        setLoadedKey(currentKey);
      })
      .catch((err: unknown) => {
        if (!live) return;
        if (isApiError(err) && err.status === 404) {
          setLoadedKey(currentKey); // a first turn that failed is not saved: an empty conversation
        } else {
          setLoadError(err);
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [currentKey, isDraft, loadedKey, reloadToken, agent, client, ws, threadId]);

  const run = useCallback(
    async (params: RunAgentParameters = {}) => {
      const runAgent = agent;
      const stale = () => agentRef.current !== runAgent;
      setRunning(true);
      setError(null);
      setPending([]);
      setInterrupts([]);
      try {
        await runAgent.runAgent(params, {
          onMessagesChanged: ({ messages: m }) => {
            if (!stale()) setMessages([...m]);
          },
          onRunFinishedEvent: (finished) => {
            if (stale()) return;
            if (finished.outcome === 'success') setPending(finished.pendingToolCallIds ?? []);
            else if (finished.outcome === 'interrupt') setInterrupts(finished.interrupts ?? []);
          },
          onRunErrorEvent: ({ event }) => {
            if (!stale()) setError((event.code ? tryT(`errors.${event.code}`) : null) ?? event.message ?? t('web.chat.error'));
          },
        });
      } catch (err) {
        if (stale()) return;
        if (!(err instanceof DOMException && err.name === 'AbortError')) {
          setError(err instanceof Error && err.message ? err.message : t('web.chat.error'));
        }
      } finally {
        if (!stale()) {
          setMessages([...runAgent.messages]);
          setRunning(false);
          void qc.invalidateQueries({ queryKey: qk.conversations(ws) });
        }
      }
    },
    [agent, t, tryT, qc, ws],
  );

  const send = (e?: FormEvent) => {
    e?.preventDefault();
    const text = input.trim();
    // An open AskUser question or approval must be answered first: a new user message would leave
    // a tool call without a result in the history (providers reject that). Sending is also disabled
    // while the conversation loads, failed to load, or is not the one in memory.
    if (!text || running || !ready || readOnly || askCards.length > 0 || interrupts.length > 0) return;
    if (isDraft) navigate(`${base}/chat/${encodeURIComponent(threadId)}`, { replace: true });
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
  const resolveInterrupts = (decisions: ApprovalDecisions) => {
    const responses: Record<string, ResumeResponse> = {};
    for (const intr of interrupts) {
      const decision = decisions[intr.id];
      responses[intr.id] = decision
        ? { status: 'resolved', payload: { approved: true, ...(decision === true ? {} : decision) } }
        : { status: 'resolved', payload: { approved: false, reason: t('web.chat.denied_reason') } };
    }
    void run({ resume: buildResumeArray(interrupts, responses) });
  };

  /** Reset to a fresh draft and go to /chat. Attachments are dropped only for a never-sent draft
   * (`dropAttachments`); a saved conversation keeps them, and a deleted one's were already dropped. */
  const startDraft = useCallback(
    ({ dropAttachments }: { dropAttachments: boolean }) => {
      agent.abortRun();
      if (dropAttachments && isDraft && messages.length === 0) {
        void client.dropChatAttachments(ws, threadId).catch(() => undefined);
      }
      const id = randomUUID();
      pendingDraft.current = id;
      setMessages([]);
      setPending([]);
      setInterrupts([]);
      setError(null);
      setLoadError(null);
      setLoading(false);
      setDraftId(id);
      setLoadedKey(`${ws}\n${id}`);
      navigate(`${base}/chat`, { replace: true });
    },
    [agent, client, ws, threadId, isDraft, messages.length, base, navigate],
  );

  const newConversation = () => startDraft({ dropAttachments: true });

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send();
    }
  };

  const toolResults = new Map<string, { content: string; error?: string }>();
  for (const m of messages) {
    if (m.role === 'tool') {
      toolResults.set((m as { toolCallId: string }).toolCallId, {
        content: textOf(m.content),
        error: (m as { error?: string }).error,
      });
    }
  }
  const calls = new Map<string, ToolCallView>();
  for (const m of messages) {
    if (m.role === 'assistant') for (const c of m.toolCalls ?? []) calls.set(c.id, { id: c.id, name: c.function.name, args: c.function.arguments });
  }
  const askCards = pending.map((id) => calls.get(id)).filter((c): c is ToolCallView => !!c && c.name === ASK_USER_TOOL && !toolResults.has(c.id));

  return (
    <div className="flex h-[calc(100vh-11rem)] min-h-[28rem] flex-col gap-4 lg:flex-row">
      <div
        id="chat-conversations-panel"
        className={`${showList ? 'block' : 'hidden'} max-h-64 w-full shrink-0 overflow-y-auto lg:block lg:max-h-none lg:w-64`}
      >
        <ChatConversations ws={ws} currentId={threadId} onDeletedCurrent={() => startDraft({ dropAttachments: false })} />
      </div>
      <div className="flex min-w-0 flex-1 flex-col">
        <PageHeader
          title={t('web.chat.title')}
          subtitle={t('web.chat.subtitle')}
          actions={
            <>
              <button
                type="button"
                className="btn btn-sm lg:hidden"
                aria-expanded={showList}
                aria-controls="chat-conversations-panel"
                onClick={() => setShowList((v) => !v)}
              >
                {t('web.chat.conversations')}
              </button>
              <button type="button" className="btn btn-sm" onClick={newConversation}>
                {t('web.chat.new')}
              </button>
            </>
          }
        />
        <div className="card flex-1 overflow-y-auto p-4" role="log" aria-live="polite" aria-label={t('web.chat.log')}>
          {loading ? (
            <Loading />
          ) : loadError ? (
            <ErrorState
              error={loadError}
              onRetry={() => {
                setLoadError(null);
                setReloadToken((n) => n + 1);
              }}
            />
          ) : (
            <>
              {messages.length === 0 && <p className="muted py-10 text-center text-sm">{t('web.chat.empty')}</p>}
              <ol className="grid gap-4">
                {messages.map((m) => {
                  if (m.role === 'user') {
                    return (
                      <li key={m.id} className="flex justify-end">
                        <div className="max-w-[80%] rounded-lg border border-accent-200/70 bg-accent-50 px-3 py-2 text-sm whitespace-pre-wrap dark:border-stone-700 dark:bg-stone-800">{textOf(m.content)}</div>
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
                          <div className="grid gap-1.5">
                            {toolCalls.map((c) => {
                              const result = toolResults.get(c.id);
                              const waiting = pending.includes(c.id) || interrupts.some((i) => i.toolCallId === c.id);
                              const state: ToolCallState = result?.error
                                ? 'failed'
                                : result
                                  ? 'done'
                                  : waiting
                                    ? 'waiting'
                                    : running
                                      ? 'running'
                                      : 'no_result';
                              return <ChatToolCall key={c.id} call={{ id: c.id, name: c.function.name, args: c.function.arguments }} result={result} state={state} ws={ws} />;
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
                <AskUserCard key={c.id} args={c.args} disabled={running || readOnly} onSubmit={(a) => answer(c.id, a)} />
              ))}
              {interrupts.length > 0 && (
                <ApprovalCard ws={ws} interrupts={interrupts} calls={calls} disabled={running || readOnly} onSubmit={resolveInterrupts} />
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
            </>
          )}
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
            disabled={!ready || readOnly}
            title={readOnly ? hint : undefined}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder={t('web.chat.placeholder')}
          />
          {running ? (
            <button type="button" className="btn" onClick={() => agent.abortRun()}>
              {t('web.chat.stop')}
            </button>
          ) : (
            <button type="submit" className="btn btn-primary" disabled={!ready || readOnly || !input.trim() || askCards.length > 0 || interrupts.length > 0} title={readOnly ? hint : undefined}>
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

/** Refused, approved as it is, or approved with the arguments the user settled. */
type ApprovalDecisions = Record<string, boolean | { editedArgs: Record<string, unknown> }>;

/**
 * What approving an exploration sends: only the user decides whether the explorers are told their reasons, so
 * the answer goes along as an argument the model cannot see, and overwrites whatever it made up.
 */
function explorationArgs(args: string, useMyReasons: boolean): true | { editedArgs: Record<string, unknown> } {
  try {
    const given: unknown = JSON.parse(args || '{}');
    if (given && typeof given === 'object' && !Array.isArray(given)) return { editedArgs: { ...given, use_my_reasons: useMyReasons } };
  } catch {
    // unreadable arguments are refused by the tool itself
  }
  return true;
}

/** Approval of tool calls the agent may not run on its own (`requires_approval`, outcome `interrupt`). */
export function ApprovalCard({
  ws,
  interrupts,
  calls,
  disabled,
  onSubmit,
}: {
  ws: WorkspaceId;
  interrupts: Interrupt[];
  calls: Map<string, ToolCallView>;
  disabled?: boolean;
  onSubmit: (decisions: ApprovalDecisions) => void;
}) {
  const { t } = useT();
  const [decisions, setDecisions] = useState<Record<string, boolean>>({});
  const [withoutReasons, setWithoutReasons] = useState(false);
  const [unsaved, setUnsaved] = useState(0);
  const callOf = (intr: Interrupt) => (intr.toolCallId ? calls.get(intr.toolCallId) : undefined);
  const explores = (intr: Interrupt) => callOf(intr)?.name === 'start_exploration';
  const judgement = useJudgement(ws, interrupts.some(explores));
  // the last answer sends them all: an approved exploration goes with what the card says at that moment
  const answer = (intr: Interrupt): ApprovalDecisions[string] =>
    explores(intr) ? explorationArgs(callOf(intr)!.args, passesOn(judgement.data, withoutReasons)) : true;
  const decide = (id: string, approved: boolean) => {
    const next = { ...decisions, [id]: approved };
    setDecisions(next);
    if (interrupts.every((i) => i.id in next)) onSubmit(Object.fromEntries(interrupts.map((i) => [i.id, next[i.id]! && answer(i)])));
  };
  /** Whether this answer could start an exploration before its reasons are shown, or while one is being changed. */
  const held = (id: string, approved: boolean) =>
    (judgement.isPending || unsaved > 0) && interrupts.some((i) => explores(i) && (i.id === id ? approved : decisions[i.id]));
  return (
    <div className={`mt-4 grid gap-3 rounded-lg border p-4 ${TONE_CLASSES.warning}`} role="group" aria-label={t('web.chat.approval_title')} data-testid="approval">
      <p className="text-xs font-semibold tracking-wide">{t('web.chat.approval_title')}</p>
      {interrupts.map((intr) => {
        const call = callOf(intr);
        const decided = decisions[intr.id];
        return (
          <div key={intr.id} className="grid gap-2 text-sm">
            <p>{intr.message || t('web.chat.approval_default', { tool: call?.name ?? intr.reason })}</p>
            {call && (
              <pre className="max-h-32 overflow-auto rounded bg-white/60 p-2 font-mono text-xs whitespace-pre-wrap dark:bg-stone-900/60">
                {call.name}({call.args})
              </pre>
            )}
            {explores(intr) && <ReasonsForStart ws={ws} notThisTime={withoutReasons} onNotThisTime={setWithoutReasons} unsaved={unsaved} setUnsaved={setUnsaved} />}
            <div className="flex gap-2">
              <button
                type="button"
                className={`btn btn-sm ${decided === true ? 'btn-primary' : ''}`}
                aria-pressed={decided === true}
                disabled={disabled || held(intr.id, true)}
                onClick={() => decide(intr.id, true)}
              >
                {t('web.chat.approve')}
              </button>
              <button
                type="button"
                className={`btn btn-sm ${decided === false ? 'btn-danger' : ''}`}
                aria-pressed={decided === false}
                disabled={disabled || held(intr.id, false)}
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
