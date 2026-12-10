/** Reference library fixtures for the mock backend (`references/library.json` as GET /references serves it). */
import type { ReferenceCounts, ReferenceEntry } from '@orange/sdk';

const TS = '2026-11-20T09:00:00Z';
const STALE = '2026-11-10T09:00:00Z';

export const entry = (e: Partial<ReferenceEntry> & Pick<ReferenceEntry, 'citekey' | 'title'>): ReferenceEntry => ({
  key: null,
  authors: [],
  year: null,
  venue: null,
  type: 'article-journal',
  doi: null,
  arxiv: null,
  dblp: null,
  openalex: null,
  url: null,
  status: 'verified',
  verified: true,
  citable: true,
  retracted: false,
  method: 'doi',
  note: null,
  checked_at: TS,
  issues: [],
  retraction: null,
  retraction_checkable: false,
  retraction_checked_at: null,
  retraction_fresh: true,
  concern: false,
  fulltext: null,
  fulltext_available: false,
  oa_pdf_url: null,
  revision: 1,
  added_at: TS,
  updated_at: TS,
  ...e,
});

export function createMockReferences(): ReferenceEntry[] {
  return [
    entry({
      citekey: 'li2021fourier',
      key: 'arxiv:2010.08895',
      title: 'Fourier Neural Operator for Parametric Partial Differential Equations',
      authors: ['Zongyi Li', 'Nikola Kovachki', 'Kamyar Azizzadenesheli'],
      year: 2021,
      venue: 'ICLR',
      type: 'paper-conference',
      arxiv: '2010.08895',
      method: 'arxiv',
      fulltext: {
        origin: 'arxiv_source',
        parsed: 'references/parsed/li2021fourier.md',
        pdf: null,
        source_dir: 'references/parsed/li2021fourier.source',
        chars: 61234,
        hidden_removed: { comment: 14 },
      },
      fulltext_available: true,
    }),
    entry({
      citekey: 'raissi2019physics',
      key: 'doi:10.1016/j.jcp.2018.10.045',
      title: 'Physics-informed neural networks: A deep learning framework for solving forward and inverse problems involving nonlinear PDEs',
      authors: ['Maziar Raissi', 'Paris Perdikaris', 'George Em Karniadakis'],
      year: 2019,
      venue: 'Journal of Computational Physics',
      doi: '10.1016/j.jcp.2018.10.045',
      checked_at: STALE,
      retraction_checkable: true,
      retraction_checked_at: STALE,
      retraction_fresh: false,
      added_at: STALE,
      updated_at: STALE,
    }),
    entry({
      citekey: 'hopper1987handbook',
      title: 'A handbook of structural monitoring practice',
      authors: ['Grace Hopper'],
      year: 1987,
      type: 'book',
      status: 'unverified',
      verified: false,
      citable: false,
      method: 'none',
      checked_at: null,
      issues: [{ code: 'not_found', blocking: true, details: { identifier: 'A handbook of structural monitoring practice' } }],
    }),
  ];
}

export const referenceCounts = (items: ReferenceEntry[]): ReferenceCounts => ({
  total: items.length,
  citable: items.filter((e) => e.citable).length,
  unverified: items.filter((e) => e.status === 'unverified').length,
  retracted: items.filter((e) => e.status === 'retracted').length,
  fulltext: items.filter((e) => e.fulltext_available).length,
});

/** Parsed full texts (`references/parsed/<citekey>.md`), as GET …/fulltext returns them. */
export const MOCK_FULLTEXTS: Record<string, string> = {
  li2021fourier:
    '# Fourier Neural Operator for Parametric Partial Differential Equations\n\n## Abstract\n\nThe classical development of neural networks has primarily focused on learning mappings between finite-dimensional Euclidean spaces.\n',
};
