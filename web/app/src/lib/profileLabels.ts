import type { Translator } from '../i18n/useT';

/**
 * The name a profile field has in the form, for `evidence_bar`, `evidence_bar.N_min` or `systems.ccf`.
 * A field without a label keeps its name as written.
 */
export function fieldLabel(tryT: Translator['tryT'], key: string): string {
  if (key.startsWith('systems.')) {
    const id = key.slice('systems.'.length);
    return tryT(`venues.system.${id}`) ?? id;
  }
  return tryT(`web.venues.field.${key.split('.').at(-1)}`) ?? key;
}
