/**
 * The conversation list beside the chat (plan §6 M1: reopen past chats). Newest first; each item
 * links to its thread, shows the localized date and a "waiting for your answer" marker when a question
 * or approval is pending. The current conversation is highlighted (`aria-current="page"`). Rename and
 * delete open small dialogs; deleting the open conversation returns to a fresh draft.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import type { ConversationSummary } from '@orange/sdk';
import { useConversations, useDeleteConversation, useRenameConversation } from '../api/hooks';
import { useT } from '../i18n/useT';
import { useToast } from './Toasts';
import { Dialog, EmptyState, ErrorState, Field, Loading, useErrorText } from './ui';

export default function ChatConversations({
  ws,
  currentId,
  onDeletedCurrent,
}: {
  ws: string;
  currentId: string;
  /** Called when the open conversation is deleted: the page resets to a fresh draft. */
  onDeletedCurrent: () => void;
}) {
  const { t, formatDate } = useT();
  const list = useConversations(ws);
  const rename = useRenameConversation(ws);
  const del = useDeleteConversation(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [renaming, setRenaming] = useState<ConversationSummary | null>(null);
  const [title, setTitle] = useState('');
  const [deleting, setDeleting] = useState<ConversationSummary | null>(null);
  const base = `/w/${encodeURIComponent(ws)}`;

  const saveRename = () => {
    if (!renaming) return;
    rename.mutate(
      { cid: renaming.id, body: { title } },
      {
        onSuccess: () => {
          setRenaming(null);
          toast.push({ kind: 'success', message: t('web.settings.saved') });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  const confirmDelete = () => {
    if (!deleting) return;
    const cid = deleting.id;
    del.mutate(cid, {
      onSuccess: () => {
        setDeleting(null);
        if (cid === currentId) onDeletedCurrent();
      },
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  };

  return (
    <aside className="card min-w-0 p-3" aria-label={t('web.chat.conversations')} data-testid="chat-conversations">
      <h2 className="mb-2 font-sans text-sm font-semibold">{t('web.chat.conversations')}</h2>
      {list.isPending ? (
        <Loading />
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => void list.refetch()} />
      ) : list.data.length === 0 ? (
        <EmptyState>{t('web.chat.conversations_empty')}</EmptyState>
      ) : (
        <ul className="grid gap-1">
          {list.data.map((c) => {
            const current = c.id === currentId;
            const name = c.title || t('web.chat.untitled');
            return (
              <li
                key={c.id}
                aria-current={current ? 'page' : undefined}
                className={`rounded-md px-2 py-1.5 text-sm ${current ? 'bg-accent-50 dark:bg-stone-800' : ''}`}
              >
                <Link to={`${base}/chat/${encodeURIComponent(c.id)}`} className="block truncate font-medium no-underline hover:underline" data-truncate-ok>
                  {name}
                </Link>
                <div className="muted flex flex-wrap items-center gap-x-2 text-xs">
                  <span>{formatDate(c.updated_at)}</span>
                  {c.pending && <span className="text-amber-700 dark:text-amber-300">{t('web.chat.waiting_marker')}</span>}
                </div>
                <div className="mt-1 flex gap-1">
                  <button
                    type="button"
                    className="btn btn-sm"
                    aria-label={t('web.chat.rename_named', { name })}
                    onClick={() => {
                      setRenaming(c);
                      setTitle(c.title ?? '');
                    }}
                  >
                    {t('web.chat.rename')}
                  </button>
                  <button type="button" className="btn btn-sm" aria-label={t('web.chat.delete_named', { name })} onClick={() => setDeleting(c)}>
                    {t('web.chat.delete')}
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <Dialog
        open={renaming !== null}
        title={t('web.chat.rename_title')}
        onClose={() => setRenaming(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setRenaming(null)}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-primary" disabled={rename.isPending || !title.trim()} onClick={saveRename}>
              {t('web.chat.rename_save')}
            </button>
          </>
        }
      >
        <Field label={t('web.chat.rename_label')} htmlFor="conv-rename-title">
          <input id="conv-rename-title" className="input" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
        </Field>
      </Dialog>

      <Dialog
        open={deleting !== null}
        title={t('web.chat.delete_title')}
        onClose={() => setDeleting(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setDeleting(null)}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-danger" disabled={del.isPending} onClick={confirmDelete}>
              {t('web.chat.delete_confirm')}
            </button>
          </>
        }
      >
        <p className="text-sm">{t('web.chat.delete_body')}</p>
      </Dialog>
    </aside>
  );
}