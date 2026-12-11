import { Link, useParams } from 'react-router';
import { DatasetsPanel } from '../components/DatasetsPanel';
import { FiguresPanel } from '../components/FiguresPanel';
import { ReproPanel } from '../components/ReproPanel';
import { TablesPanel } from '../components/TablesPanel';
import { PageHeader } from '../components/ui';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';

/**
 * "Data & figures" (plan §5.10, §5.11): the datasets the experiments use and the data manifest, the
 * figures and tables made from the evidence ledger with their provenance, and reproduction packages.
 */
export function ResultsPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  usePageTitle(t('web.results.title'), ws);
  return (
    <>
      <PageHeader
        title={t('web.results.title')}
        subtitle={
          <>
            {t('web.results.subtitle')} {t('web.results.experiments_link')}{' '}
            <Link to={`/w/${encodeURIComponent(ws)}/runs`}>{t('web.nav.runs')}</Link>
          </>
        }
      />
      <div className="grid grid-cols-1 gap-5">
        <DatasetsPanel ws={ws} />
        <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
          <FiguresPanel ws={ws} />
          <TablesPanel ws={ws} />
        </div>
        <ReproPanel ws={ws} />
      </div>
    </>
  );
}
