/**
 * Files attached to one chat conversation — the session knowledge layer (plan §5.8 L4,
 * docs/dev/KNOWLEDGE.md). The conversation's agent searches them with `search_knowledge` /
 * `grep_knowledge` together with the project's knowledge base; they are not part of the project and
 * are dropped when the user starts a new conversation (ChatPage) or after a day without use.
 *
 * Files are sent as base64 JSON (`POST …/chat/{thread}/attachments`); type and size are checked here
 * first so a wrong file never travels.
 */
import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import type { ChatAttachment, WorkspaceId } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { useServices } from '../services';
import { Badge, TONE_CLASSES, useErrorText } from './ui';

/** What the server accepts (`orange_core.kb.session`). */
export const ATTACH_ACCEPT = '.md,.markdown,.txt,.pdf';
export const MAX_ATTACHMENT_MB = 10;
const MAX_ATTACHMENT_BYTES = MAX_ATTACHMENT_MB * 1024 * 1024;
const ACCEPTED = /\.(md|markdown|txt|pdf)$/i;

/** The file's bytes as base64 (FileReader: works in every browser and in jsdom). */
export function readAsBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const url = typeof reader.result === 'string' ? reader.result : '';
      resolve(url.slice(url.indexOf(',') + 1));
    };
    reader.onerror = () => reject(reader.error ?? new Error('the file cannot be read'));
    reader.readAsDataURL(file);
  });
}

const byName = (a: ChatAttachment, b: ChatAttachment) => a.name.localeCompare(b.name);

export default function ChatAttachments({
  ws,
  threadId,
  disabled,
}: {
  ws: WorkspaceId;
  threadId: string;
  disabled?: boolean;
}) {
  const { t } = useT();
  const { client } = useServices();
  const errorText = useErrorText();
  const input = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<ChatAttachment[]>([]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setFiles([]);
    setProblem(null);
    client
      .listChatAttachments(ws, threadId)
      .then((r) => {
        if (live) setFiles([...(r.items ?? [])].sort(byName));
      })
      .catch(() => undefined); // a new conversation has none; the list is a convenience
    return () => {
      live = false;
    };
  }, [client, ws, threadId]);

  const attach = async (e: ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files ?? []);
    e.target.value = '';
    setProblem(null);
    for (const file of picked) {
      if (!ACCEPTED.test(file.name)) {
        setProblem(t('web.chat.attach_type', { name: file.name }));
        continue;
      }
      if (file.size > MAX_ATTACHMENT_BYTES) {
        setProblem(t('web.chat.attach_too_large', { name: file.name, max: MAX_ATTACHMENT_MB }));
        continue;
      }
      setBusy(true);
      try {
        const content_base64 = await readAsBase64(file);
        // picking a file of the same name again means "use this version"
        const info = await client.attachChatFile(ws, threadId, { name: file.name, content_base64, overwrite: true });
        const added: ChatAttachment = { name: info.name, size: info.size, media_type: info.media_type };
        setFiles((prev) => [...prev.filter((f) => f.name !== added.name), added].sort(byName));
      } catch (err) {
        setProblem(errorText(err));
      } finally {
        setBusy(false);
      }
    }
  };

  const remove = async (name: string) => {
    setProblem(null);
    try {
      await client.removeChatAttachment(ws, threadId, name);
      setFiles((prev) => prev.filter((f) => f.name !== name));
    } catch (err) {
      setProblem(errorText(err));
    }
  };

  return (
    <div className="mt-2 grid gap-1.5" data-testid="chat-attachments">
      <div className="flex flex-wrap items-center gap-2">
        <input
          ref={input}
          type="file"
          className="hidden"
          tabIndex={-1}
          multiple
          accept={ATTACH_ACCEPT}
          aria-label={t('web.chat.attach')}
          onChange={(e) => void attach(e)}
        />
        <button type="button" className="btn btn-sm" disabled={disabled || busy} onClick={() => input.current?.click()}>
          <span aria-hidden="true">+</span> {busy ? t('web.chat.attach_busy') : t('web.chat.attach')}
        </button>
        {files.length > 0 ? (
          <ul className="flex flex-wrap gap-1.5" aria-label={t('web.chat.attachments')}>
            {files.map((f) => (
              <li key={f.name}>
                <Badge>
                  <span className="font-mono">{f.name}</span>
                  <button
                    type="button"
                    className="ml-1 rounded px-1 hover:bg-stone-200 focus-visible:outline focus-visible:outline-2 dark:hover:bg-stone-700"
                    aria-label={t('web.chat.attach_remove', { name: f.name })}
                    disabled={disabled}
                    onClick={() => void remove(f.name)}
                  >
                    <span aria-hidden="true">×</span>
                  </button>
                </Badge>
              </li>
            ))}
          </ul>
        ) : (
          <span className="muted text-xs">{t('web.chat.attach_hint')}</span>
        )}
      </div>
      {problem && (
        <p role="alert" className={`rounded-md border px-3 py-1.5 text-xs ${TONE_CLASSES.danger}`}>
          {problem}
        </p>
      )}
    </div>
  );
}
