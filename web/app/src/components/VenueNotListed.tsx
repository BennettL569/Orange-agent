import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { useVenues } from '../api/hooks';
import { useT } from '../i18n/useT';

/**
 * Under a list of venues: the way to a profile of one's own. It opens in a new tab, so that what was typed stays, and
 * the list is read again when the user comes back.
 */
export function VenueNotListed({ ws }: { ws: string }) {
  const { t } = useT();
  const { refetch } = useVenues(ws);
  const [left, setLeft] = useState(false);
  useEffect(() => {
    if (!left) return;
    const back = () => void refetch();
    window.addEventListener('focus', back);
    return () => window.removeEventListener('focus', back);
  }, [left, refetch]);
  return (
    <>
      {t('web.venues.not_listed')}{' '}
      <Link to={`/w/${encodeURIComponent(ws)}/venues`} target="_blank" rel="noopener" onClick={() => setLeft(true)}>
        {t('web.venues.manage')}
      </Link>
    </>
  );
}
