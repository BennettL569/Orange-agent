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
 * `openalex:<W-id>`, `dblp:<key>`); bare DOIs / arXiv ids / OpenAlex ids are accepted too.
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
  return null;
}
