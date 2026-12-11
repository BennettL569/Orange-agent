/**
 * Mock of the chat-conversation and skill endpoints (routes/conversations.py, routes/skills.py).
 * Wired into the mock backend like resultsMock.ts: `handle` serves the workspace-scoped conversation
 * routes, `handleApp` the app-scoped skill routes, and `recordRun` keeps the conversations the scripted
 * AG-UI chat creates (messages, pending question ids and approval interrupts per threadId).
 */
import {
  ACTIVE_JOB_STATES,
  type BuiltinOverrideStatus,
  type BuiltinUpdateDiff,
  type ConversationInterrupt,
  type ConversationMessage,
  type ConversationSummary,
  type ConversationView,
  type Job,
  type SkillInfo,
  type SkillScripts,
} from '@orange/sdk';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) =>
  json({ error: { code, message, details } }, status);
const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
const clone = <T,>(v: T): T => structuredClone(v);

export interface ChatSkillsMockDeps {
  wsId: string;
  /** The mock's jobs (the scripted `explore` chat branch names a running exploration). */
  jobs: () => Job[];
  /** Drop a conversation's attached files when it is deleted. */
  dropAttachments: (threadId: string) => void;
}

interface StoredConversation {
  id: string;
  title: string | null;
  updated_at: string;
  requests: number;
  messages: ConversationMessage[];
  pending_tool_call_ids: string[];
  interrupts: ConversationInterrupt[];
}

/** Rebuild the message history from the incoming messages plus the scripted AG-UI events. */
function reduceMessages(incoming: ConversationMessage[], events: Record<string, unknown>[]): ConversationMessage[] {
  const out: ConversationMessage[] = incoming.map((m) => clone(m));
  const find = (id: unknown) => out.find((m) => m.id === id);
  const calls = new Map<string, { function: { name: string; arguments: string } }>();
  for (const e of events) {
    const type = e.type as string;
    if (type === 'TEXT_MESSAGE_START') {
      out.push({ id: e.messageId as string, role: 'assistant', content: '' });
    } else if (type === 'TEXT_MESSAGE_CONTENT') {
      const m = find(e.messageId);
      if (m) m.content = String(m.content ?? '') + String(e.delta ?? '');
    } else if (type === 'TOOL_CALL_START') {
      let parent = find(e.parentMessageId);
      if (!parent) {
        parent = { id: e.parentMessageId as string, role: 'assistant', content: '' };
        out.push(parent);
      }
      const call = { id: e.toolCallId as string, type: 'function', function: { name: e.toolCallName as string, arguments: '' } };
      parent.toolCalls = [...(parent.toolCalls ?? []), call];
      calls.set(call.id, call);
    } else if (type === 'TOOL_CALL_ARGS') {
      const call = calls.get(e.toolCallId as string);
      if (call) call.function.arguments += String(e.delta ?? '');
    } else if (type === 'TOOL_CALL_RESULT') {
      out.push({ id: e.messageId as string, role: 'tool', toolCallId: e.toolCallId as string, content: String(e.content ?? '') });
    }
  }
  return out;
}

function deriveTitle(messages: ConversationMessage[]): string | null {
  for (const m of messages) {
    if (m.role !== 'user') continue;
    const text = typeof m.content === 'string' ? m.content : '';
    const collapsed = text.replace(/\s+/g, ' ').trim();
    if (collapsed) return collapsed.length > 80 ? collapsed.slice(0, 80) + '…' : collapsed;
  }
  return null;
}

// -- skill fixtures ----------------------------------------------------------------------------

const builtinSkill: SkillInfo = {
  name: 'novelty-check',
  description: 'Argue novelty with real citations. 用真实引用论证新颖性。',
  layer: 'builtin',
  path: '/content/skills/novelty-check',
  has_scripts: false,
  requires_confirmation: false,
  scripts_confirmed: false,
  warnings: [],
  origin: null,
  stage: 'verify',
};
const changedCopy: SkillInfo = {
  name: 'venue-fit-review',
  description: 'Review how well a point fits its target venues.',
  layer: 'user',
  path: '/home/demo/.orange/skills/venue-fit-review',
  has_scripts: false,
  requires_confirmation: false,
  scripts_confirmed: false,
  warnings: [],
  origin: { kind: 'builtin', builtin_name: 'venue-fit-review', orange_version: '0.1.0' },
  stage: 'venue',
};
const scriptSkill: SkillInfo = {
  name: 'my-runner',
  description: 'A user skill that ships scripts.',
  layer: 'user',
  path: '/home/demo/.orange/skills/my-runner',
  has_scripts: true,
  requires_confirmation: true,
  scripts_confirmed: false,
  warnings: [],
  origin: { kind: 'path', path: 'my-runner' },
};
const removedCopy: SkillInfo = {
  name: 'legacy-helper',
  description: 'A copy of a built-in that no longer ships with Orange.',
  layer: 'user',
  path: '/home/demo/.orange/skills/legacy-helper',
  has_scripts: false,
  requires_confirmation: false,
  scripts_confirmed: false,
  warnings: [],
  origin: { kind: 'builtin', builtin_name: 'legacy-helper', orange_version: '0.1.0' },
};

const changedDiff: BuiltinUpdateDiff = {
  name: 'venue-fit-review',
  scope: 'user',
  copy_path: changedCopy.path,
  builtin_path: '/content/skills/venue-fit-review',
  recorded_orange_version: '0.1.0',
  current_orange_version: '0.2.0',
  recorded_sha256: 'a'.repeat(64),
  builtin_sha256: 'b'.repeat(64),
  copy_sha256: 'c'.repeat(64),
  builtin_changed: true,
  builtin_removed: false,
  locally_modified: true,
  diff: '--- user/venue-fit-review/SKILL.md\n+++ builtin/venue-fit-review/SKILL.md\n@@ -1,3 +1,3 @@\n # Venue fit\n-Check the venue scope loosely.\n+Check the venue scope against the target list.\n',
  upstream_diff: '--- base/venue-fit-review/SKILL.md\n+++ builtin/venue-fit-review/SKILL.md\n@@ -1,3 +1,3 @@\n # Venue fit\n-Check the venue scope.\n+Check the venue scope against the target list.\n',
};

/** The builtin catalog (independent of the effective copies): what `override` copies from. */
const builtinCatalog: Record<string, SkillInfo> = {
  'novelty-check': clone(builtinSkill),
  'venue-fit-review': {
    name: 'venue-fit-review',
    description: 'Review how well a point fits its target venues (built-in).',
    layer: 'builtin',
    path: '/content/skills/venue-fit-review',
    has_scripts: false,
    requires_confirmation: false,
    scripts_confirmed: false,
    warnings: [],
    origin: null,
    stage: 'venue',
  },
};

export function createChatSkillsMock(deps: ChatSkillsMockDeps) {
  const conversations = new Map<string, StoredConversation>();
  const state = {
    /** Threads whose scripted chat run is streaming; deleting one is refused (409). */
    activeThreads: new Set<string>(),
    skills: [clone(builtinSkill), clone(changedCopy), clone(scriptSkill), clone(removedCopy)] as SkillInfo[],
    overrides: [
      {
        name: 'venue-fit-review',
        scope: 'user',
        path: changedCopy.path,
        builtin_name: 'venue-fit-review',
        recorded_orange_version: '0.1.0',
        current_orange_version: '0.2.0',
        builtin_changed: true,
        builtin_removed: false,
        locally_modified: true,
        active: true,
      },
      {
        name: 'legacy-helper',
        scope: 'user',
        path: removedCopy.path,
        builtin_name: 'legacy-helper',
        recorded_orange_version: '0.1.0',
        current_orange_version: '0.2.0',
        builtin_changed: true,
        builtin_removed: true,
        locally_modified: false,
        active: true,
      },
    ] as BuiltinOverrideStatus[],
    diffs: new Map<string, BuiltinUpdateDiff>([
      ['venue-fit-review', clone(changedDiff)],
      [
        'legacy-helper',
        {
          name: 'legacy-helper',
          scope: 'user',
          copy_path: removedCopy.path,
          builtin_path: null,
          recorded_orange_version: '0.1.0',
          current_orange_version: '0.2.0',
          recorded_sha256: 'a'.repeat(64),
          builtin_sha256: null,
          copy_sha256: 'c'.repeat(64),
          builtin_changed: true,
          builtin_removed: true,
          locally_modified: false,
          diff: '--- user/legacy-helper/SKILL.md\n+++ /dev/null\n@@ -1 +0,0 @@\n-Old helper.\n',
          upstream_diff: '',
        },
      ],
    ]),
    scripts: new Map<string, SkillScripts>([
      [
        'my-runner',
        {
          name: 'my-runner',
          layer: 'user',
          path: scriptSkill.path,
          script_files: ['scripts/run.py'],
          has_symlinks: false,
          files_sha256: 'd'.repeat(64),
          scripts_confirmed: false,
        },
      ],
    ]),
  };

  /** Keep the conversation a scripted chat run produced (called from the mock `chat()`). */
  const recordRun = (
    threadId: string,
    incoming: ConversationMessage[],
    events: Record<string, unknown>[],
    outcome: { type: string; pendingToolCallIds?: string[]; interrupts?: ConversationInterrupt[] },
  ) => {
    const messages = reduceMessages(incoming, events);
    const prev = conversations.get(threadId);
    conversations.set(threadId, {
      id: threadId,
      title: prev?.title ?? deriveTitle(messages),
      updated_at: now(),
      requests: (prev?.requests ?? 0) + 1,
      messages,
      pending_tool_call_ids: outcome.pendingToolCallIds ?? [],
      interrupts: outcome.interrupts ?? [],
    });
  };

  const summary = (c: StoredConversation): ConversationSummary => ({
    id: c.id,
    title: c.title,
    updated_at: c.updated_at,
    requests: c.requests,
    pending: c.pending_tool_call_ids.length > 0 || c.interrupts.length > 0,
  });

  const notFound = (cid: string) => error(404, 'chat.conversation_not_found', 'This conversation was not found.', { conversation_id: cid });

  /** Workspace-scoped conversation routes (`sub` is the path after `/workspaces/{ws}`). */
  const handle = (method: string, sub: string, query: URLSearchParams, body: unknown): Response | null => {
    if (sub === '/conversations' && method === 'GET') {
      const limit = Number(query.get('limit') ?? 50);
      const items = [...conversations.values()]
        .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
        .slice(0, limit)
        .map(summary);
      return json({ items });
    }
    const m = sub.match(/^\/conversations\/([^/]+)$/);
    if (!m) return null;
    const cid = decodeURIComponent(m[1]!);
    const conv = conversations.get(cid);
    if (method === 'GET') {
      if (!conv) return notFound(cid);
      const view: ConversationView = {
        id: conv.id,
        title: conv.title,
        updated_at: conv.updated_at,
        messages: conv.messages,
        pending_tool_call_ids: conv.pending_tool_call_ids,
        interrupts: conv.interrupts,
      };
      return json(view);
    }
    if (method === 'PATCH') {
      if (!conv) return notFound(cid);
      const title = String((body as { title?: string })?.title ?? '').trim();
      if (title.length < 1 || title.length > 200) {
        return error(422, 'chat.title_invalid', 'The conversation title must be 1 to 200 characters.', { conversation_id: cid });
      }
      conv.title = title;
      conv.updated_at = now();
      return json(summary(conv));
    }
    if (method === 'DELETE') {
      if (!conv) return notFound(cid);
      if (state.activeThreads.has(cid)) {
        return error(409, 'chat.conversation_active', 'This conversation is still answering.', { conversation_id: cid });
      }
      conversations.delete(cid);
      deps.dropAttachments(cid);
      return new Response(null, { status: 204 });
    }
    return null;
  };

  /** Mark a scripted run as streaming / finished (the delete route refuses an active thread). */
  const beginRun = (threadId: string) => state.activeThreads.add(threadId);
  const endRun = (threadId: string) => state.activeThreads.delete(threadId);

  // -- skills ----------------------------------------------------------------------------------

  const skillByName = (name: string) => state.skills.find((s) => s.name === name);
  const skillNotFound = (name: string) => error(404, 'skills.not_found', 'The skill was not found.', { name });

  const resolveScope = (name: string, scope: string | null, workspace: string | null): 'user' | 'project' | null => {
    if (scope === 'user' || scope === 'project') return scope;
    const skill = skillByName(name);
    if (!skill) return null;
    if (skill.layer === 'project' && workspace) return 'project';
    if (skill.layer === 'user') return 'user';
    return null; // a builtin has no writable copy
  };

  const byLayer = () => {
    const out: Record<string, string[]> = { builtin: [], user: [], project: [] };
    for (const s of state.skills) out[s.layer]?.push(s.name);
    return out;
  };

  /** App-scoped skill routes (`path` is the full path after `/api`). */
  const handleApp = (method: string, path: string, query: URLSearchParams, body: unknown): Response | null => {
    if (path === '/skills' && method === 'GET') {
      return json({ items: state.skills, by_layer: byLayer(), skipped: [] });
    }
    if (path === '/skills/overrides' && method === 'GET') {
      // the user layer always; the project layer only when a workspace is given
      const ws = query.get('workspace');
      const items = state.overrides.filter((o) => o.scope === 'user' || (ws && o.scope === 'project'));
      return json({ items });
    }
    const m = path.match(/^\/skills\/([^/]+)\/(override|diff|keep|scripts|confirm)$/);
    if (!m) return null;
    const name = decodeURIComponent(m[1]!);
    const action = m[2]!;
    const b = (body ?? {}) as { scope?: 'user' | 'project'; workspace?: string; overwrite?: boolean; expected_sha256?: string };
    const workspace = b.workspace ?? query.get('workspace');
    const scopeParam = b.scope ?? query.get('scope');

    if (action === 'override' && method === 'POST') {
      const builtin = builtinCatalog[name];
      if (!builtin) return skillNotFound(name); // no fallback to another builtin
      const scope = b.scope ?? 'project';
      const existing = state.skills.find((s) => s.name === name && s.layer === scope);
      if (existing && !b.overwrite) {
        return error(409, 'skills.exists', 'A skill with this name already exists there.', { name });
      }
      const copy: SkillInfo = {
        ...clone(builtin),
        layer: scope,
        path: `/home/demo/.orange/skills/${name}`,
        origin: { kind: 'builtin', builtin_name: name, orange_version: '0.2.0' },
      };
      state.skills = [...state.skills.filter((s) => !(s.name === name && s.layer === scope)), copy];
      // the copy now matches the builtin shipped now: refresh its override status and diff together
      const status: BuiltinOverrideStatus = {
        name,
        scope,
        path: copy.path,
        builtin_name: name,
        recorded_orange_version: '0.2.0',
        current_orange_version: '0.2.0',
        builtin_changed: false,
        builtin_removed: false,
        locally_modified: false,
        active: true,
      };
      state.overrides = [...state.overrides.filter((o) => !(o.name === name && o.scope === scope)), status];
      const diff: BuiltinUpdateDiff = {
        name,
        scope,
        copy_path: copy.path,
        builtin_path: builtin.path,
        recorded_orange_version: '0.2.0',
        current_orange_version: '0.2.0',
        recorded_sha256: 'b'.repeat(64),
        builtin_sha256: 'b'.repeat(64),
        copy_sha256: 'b'.repeat(64),
        builtin_changed: false,
        builtin_removed: false,
        locally_modified: false,
        diff: '',
        upstream_diff: '',
      };
      state.diffs.set(name, diff);
      return json(copy, 201);
    }

    const scope = resolveScope(name, scopeParam, workspace);
    if (action === 'diff' && method === 'GET') {
      if (!scope) return skillNotFound(name);
      const diff = state.diffs.get(name);
      if (!diff) return error(404, 'skills.not_builtin_copy', 'This skill was not copied from a built-in skill.', { name });
      return json({ ...diff, scope });
    }
    if (action === 'keep' && method === 'POST') {
      if (!scope) return skillNotFound(name);
      const diff = state.diffs.get(name);
      if (!diff) return skillNotFound(name);
      const kept: BuiltinUpdateDiff = { ...diff, scope, builtin_changed: false, upstream_diff: '' };
      state.diffs.set(name, kept);
      state.overrides = state.overrides.map((o) => (o.name === name ? { ...o, builtin_changed: false } : o));
      return json(kept);
    }
    if (action === 'scripts' && method === 'GET') {
      if (!scope) return skillNotFound(name);
      const listing = state.scripts.get(name);
      if (!listing) return json({ name, layer: scope, path: '', script_files: [], has_symlinks: false, files_sha256: '', scripts_confirmed: false });
      return json(listing);
    }
    if (action === 'confirm' && method === 'POST') {
      if (!scope) return skillNotFound(name);
      const listing = state.scripts.get(name);
      if (listing && b.expected_sha256 && b.expected_sha256 !== listing.files_sha256) {
        return error(409, 'skills.changed', "The skill's files changed since you looked at them.", { name });
      }
      if (listing) state.scripts.set(name, { ...listing, scripts_confirmed: true });
      const skill = skillByName(name);
      if (!skill) return skillNotFound(name);
      const confirmed: SkillInfo = { ...skill, scripts_confirmed: true, requires_confirmation: false };
      state.skills = state.skills.map((s) => (s.name === name ? confirmed : s));
      return json(confirmed);
    }
    if (action === 'confirm' && method === 'DELETE') {
      if (!scope) return skillNotFound(name);
      const listing = state.scripts.get(name);
      const revoked = Boolean(listing?.scripts_confirmed);
      if (listing) state.scripts.set(name, { ...listing, scripts_confirmed: false });
      const skill = skillByName(name);
      if (skill) {
        const reverted: SkillInfo = { ...skill, scripts_confirmed: false, requires_confirmation: skill.has_scripts };
        state.skills = state.skills.map((s) => (s.name === name ? reverted : s));
      }
      return json({ revoked });
    }
    return null;
  };

  /** The running exploration the scripted `explore` chat branch names. */
  const runningExploreId = () => deps.jobs().find((j) => j.kind === 'explore' && ACTIVE_JOB_STATES.includes(j.state))?.id ?? 'J0003';

  return { state, conversations, handle, handleApp, recordRun, runningExploreId, beginRun, endRun };
}

export type ChatSkillsMock = ReturnType<typeof createChatSkillsMock>;