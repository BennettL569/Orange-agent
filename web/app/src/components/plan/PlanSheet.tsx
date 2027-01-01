import { lazy, Suspense } from 'react';
import type { WorkspaceId } from '@orange/sdk';
import { usePlanSheet } from '../../api/planHooks';
import { ErrorState, Loading } from '../ui';

const Markdown = lazy(() => import('../Markdown'));

/** The plan as a document: `version`, or what a lock would lock now. The text is the exported file. */
export function PlanSheet({ ws, pid, version }: { ws: WorkspaceId; pid: string; version: number | 'draft' }) {
  const sheet = usePlanSheet(ws, pid, version);
  if (sheet.data === undefined) return sheet.isError ? <ErrorState error={sheet.error} onRetry={() => void sheet.refetch()} /> : <Loading />;
  return (
    <Suspense fallback={<Loading />}>
      <div className="plan-sheet min-w-0 overflow-x-auto [overflow-wrap:anywhere] print:overflow-visible" data-testid="plan-sheet">
        <Markdown>{sheet.data}</Markdown>
      </div>
    </Suspense>
  );
}
