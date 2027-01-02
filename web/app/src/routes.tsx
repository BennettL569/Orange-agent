import { lazy, Suspense } from 'react';
import { isRouteErrorResponse, Link, useRouteError, type RouteObject } from 'react-router';
import { RootLayout, WorkspaceLayout } from './components/Layout';
import { ErrorState, Loading } from './components/ui';
import { useT } from './i18n/useT';
import { usePageTitle } from './lib/usePageTitle';
import { BoardPage } from './pages/BoardPage';
import { DirectionPage } from './pages/DirectionPage';
import { ExplorePage } from './pages/ExplorePage';
import { HistoryPage } from './pages/HistoryPage';
import { InboxPage } from './pages/InboxPage';
import { OverviewPage } from './pages/OverviewPage';
import { PaperDetailPage } from './pages/PaperDetailPage';
import { PapersPage } from './pages/PapersPage';
import { PointDetailPage } from './pages/PointDetailPage';
import { PointPlanPage } from './pages/PointPlanPage';
import { RatePage } from './pages/RatePage';
import { ReferencesPage } from './pages/ReferencesPage';
import { ResultsPage } from './pages/ResultsPage';
import { RunDetailPage } from './pages/RunDetailPage';
import { RunsPage } from './pages/RunsPage';
import { SettingsPage } from './pages/SettingsPage';
import { WorkspacesPage } from './pages/WorkspacesPage';
import { VenuesPage } from './pages/VenuesPage';
import { VenueProfilePage } from './pages/VenueProfilePage';
import { VenueProfileEditPage, VenueProfileNewPage } from './pages/VenueProfileEditPage';

/** Chat pulls in @ag-ui/client (rxjs, protobuf, zod): its own chunk, loaded on first visit. */
const ChatPage = lazy(() => import('./pages/ChatPage'));

function NotFound() {
  const { t } = useT();
  usePageTitle(t('web.not_found.title'));
  return (
    <main id="main" className="mx-auto max-w-xl px-4 py-16 text-center">
      <h1 className="mb-2 text-2xl">{t('web.not_found.title')}</h1>
      <Link to="/">{t('web.not_found.home')}</Link>
    </main>
  );
}

function RouteError() {
  const error = useRouteError();
  const { t } = useT();
  if (isRouteErrorResponse(error) && error.status === 404) return <NotFound />;
  return (
    <main id="main" className="mx-auto max-w-xl px-4 py-16">
      <h1 className="mb-4 text-2xl">{t('web.error.page_title')}</h1>
      <ErrorState error={error} onRetry={() => window.location.reload()} />
    </main>
  );
}

export const routes: RouteObject[] = [
  {
    path: '/',
    element: <RootLayout />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <WorkspacesPage /> },
      {
        path: 'w/:ws',
        element: <WorkspaceLayout />,
        errorElement: <RouteError />,
        children: [
          { index: true, element: <OverviewPage /> },
          { path: 'points', element: <BoardPage /> },
          { path: 'points/rate', element: <RatePage /> },
          { path: 'points/:pid', element: <PointDetailPage /> },
          { path: 'points/:pid/plan', element: <PointPlanPage /> },
          { path: 'papers', element: <PapersPage /> },
          { path: 'papers/:pid', element: <PaperDetailPage /> },
          { path: 'references', element: <ReferencesPage /> },
          { path: 'results', element: <ResultsPage /> },
          { path: 'runs', element: <RunsPage /> },
          { path: 'runs/:rid', element: <RunDetailPage /> },
          { path: 'inbox', element: <InboxPage /> },
          { path: 'explore', element: <ExplorePage /> },
          { path: 'explore/:jid', element: <ExplorePage /> },
          { path: 'direction', element: <DirectionPage /> },
          { path: 'history', element: <HistoryPage /> },
          { path: 'settings', element: <SettingsPage /> },
          { path: 'venues', element: <VenuesPage /> },
          { path: 'venues/new', element: <VenueProfileNewPage /> },
          { path: 'venues/:kind/:slug', element: <VenueProfilePage /> },
          { path: 'venues/:kind/:slug/edit', element: <VenueProfileEditPage /> },
          {
            // one route object: /chat → /chat/<id> keeps the page mounted (a draft becomes a saved thread)
            path: 'chat/:thread?',
            element: (
              <Suspense fallback={<Loading />}>
                <ChatPage />
              </Suspense>
            ),
          },
        ],
      },
      { path: '*', element: <NotFound /> },
    ],
  },
];
