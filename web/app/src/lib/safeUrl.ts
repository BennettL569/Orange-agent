/** Only http(s) links are rendered as anchors (no javascript:, data:, file: …). */
export function safeHttpUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const u = new URL(url, 'http://invalid.local');
    if ((u.protocol === 'http:' || u.protocol === 'https:') && u.host !== 'invalid.local') return u.href;
  } catch {
    /* invalid */
  }
  return null;
}

/**
 * Link for a work key when no URL is given. Core keys are canonical (`doi:<doi>`, `arxiv:<id>`,
 * `openalex:<W-id>`, `dblp:<key>`, `pmid:<digits>`, `openreview:<forum id>`); bare DOIs / arXiv ids /
 * OpenAlex ids are accepted too (a bare number is never taken for a PubMed id).
 */
export function workKeyUrl(key: string): string | null {
  const raw = key.trim();
  const m = /^([a-z]+):(.+)$/i.exec(raw);
  const scheme = m ? m[1]!.toLowerCase() : null;
  const k = m ? m[2]!.trim() : raw;
  if ((scheme === null || scheme === 'doi') && /^10\.\d{4,9}\/\S+$/.test(k)) return `https://doi.org/${k}`;
  if ((scheme === null || scheme === 'arxiv') && /^\d{4}\.\d{4,5}(?:v\d+)?$/.test(k)) return `https://arxiv.org/abs/${k}`;
  if (scheme === 'arxiv' && /^[a-z-]+(?:\.[A-Z]{2})?\/\d{7}(?:v\d+)?$/i.test(k)) return `https://arxiv.org/abs/${k}`;
  if ((scheme === null || scheme === 'openalex') && /^W\d+$/i.test(k)) return `https://openalex.org/${k.toUpperCase()}`;
  if (scheme === 'dblp' && /^[\w/.-]+$/.test(k)) return `https://dblp.org/rec/${k}`;
  if (scheme === 'pmid' && /^[1-9]\d{0,8}$/.test(k)) return `https://pubmed.ncbi.nlm.nih.gov/${k}/`;
  if (scheme === 'openreview' && /^[A-Za-z0-9_-]{5,32}$/.test(k)) return `https://openreview.net/forum?id=${k}`;
  return null;
}
