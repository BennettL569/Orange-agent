/**
 * In-page layout detector for the pseudo-locale / zh-CN screenshots (plan §5.13). Runs inside
 * `page.evaluate`, so it must be self-contained (no imports / outer references). It reports:
 *  (a) horizontal page overflow, (b) clipped UI text, (c) raw message keys (missing translation);
 *  and, in the pseudo-locale only, report-only "possible hard-coded text" (ASCII words that were not
 *  pseudo-localized — may be fixture data).
 */

export interface DetectConfig {
  /** Selector of the badge component (its text must not clip). */
  badgeSelector: string;
  /** Catalog namespaces: a visible `ns.key.sub` text node is a missing translation. */
  namespaces: string[];
  /** True for en-XA: also collect report-only possible hard-coded ASCII words. */
  pseudo: boolean;
}

export interface Finding {
  kind: 'overflow' | 'clipped' | 'raw-key' | 'possible-hardcoded';
  text: string;
  where: string;
}

export interface DetectResult {
  overflow: boolean;
  scrollWidth: number;
  innerWidth: number;
  findings: Finding[];
}

/** The detector body; serialized into the page by Playwright. */
export function detectLayoutIssues(cfg: DetectConfig): DetectResult {
  const findings: Finding[] = [];

  const isVisible = (el: Element): boolean => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
    // screen-reader-only text (sr-only / clip) is not visible UI: never a layout problem. The clip
    // rect format varies by browser (rect(0px, 0px, 0px, 0px) / rect(0, 0, 0, 0) / space-separated).
    const clipHidden = /^rect\(\s*0(px)?[,\s]+0(px)?[,\s]+0(px)?[,\s]+0(px)?\s*\)$/.test(cs.clip);
    if (el.classList.contains('sr-only') || clipHidden || cs.clipPath === 'inset(50%)') return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) return false;
    return el.getClientRects().length > 0;
  };

  const describe = (el: Element): string => {
    const id = el.id ? `#${el.id}` : '';
    const cls = typeof el.className === 'string' && el.className ? `.${el.className.trim().split(/\s+/).slice(0, 2).join('.')}` : '';
    return `${el.tagName.toLowerCase()}${id}${cls}`;
  };

  // (a) horizontal page overflow
  const scrollWidth = document.documentElement.scrollWidth;
  const innerWidth = window.innerWidth;
  const overflow = scrollWidth > innerWidth + 1;
  if (overflow) {
    findings.push({ kind: 'overflow', text: `scrollWidth ${scrollWidth} > innerWidth ${innerWidth}`, where: 'document' });
  }

  // (b) clipped UI text
  const selector = `button, a, label, th, summary, legend, h1, h2, h3, [role=tab], [role=menuitem], nav *, ${cfg.badgeSelector}`;
  for (const el of document.querySelectorAll(selector)) {
    if (!isVisible(el)) continue;
    if (el.closest('[data-truncate-ok]')) continue;
    const cs = getComputedStyle(el);
    const hiddenOverflow = cs.overflowX === 'hidden' || cs.overflowX === 'clip';
    const ellipsis = cs.textOverflow === 'ellipsis';
    let nowrapInHidden = false;
    if (cs.whiteSpace === 'nowrap') {
      for (let p = el.parentElement; p; p = p.parentElement) {
        const po = getComputedStyle(p).overflowX;
        if (po === 'hidden' || po === 'clip') {
          nowrapInHidden = true;
          break;
        }
      }
    }
    if (!(hiddenOverflow || ellipsis || nowrapInHidden)) continue;
    if (el.scrollWidth > el.clientWidth + 1) {
      findings.push({ kind: 'clipped', text: (el.textContent ?? '').trim().slice(0, 90), where: describe(el) });
    }
  }

  // (c) raw message keys + (report-only) possible hard-coded ASCII words
  const keyRe = new RegExp(`\\b(${cfg.namespaces.join('|')})\\.[a-z0-9_]+\\.[a-z0-9_.]+\\b`);
  const asciiWord = /[A-Za-z]{3,}/;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seenHardcoded = new Set<string>();
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const text = node.textContent ?? '';
    const parent = node.parentElement;
    if (!parent || !isVisible(parent)) continue;
    if (parent.closest('script, style, [aria-hidden="true"]')) continue;
    const keyMatch = keyRe.exec(text);
    if (keyMatch) {
      findings.push({ kind: 'raw-key', text: text.trim().slice(0, 100), where: describe(parent) });
    }
    if (cfg.pseudo && asciiWord.test(text) && !text.includes('⟦')) {
      const snippet = text.trim().slice(0, 80);
      if (snippet && !seenHardcoded.has(snippet)) {
        seenHardcoded.add(snippet);
        findings.push({ kind: 'possible-hardcoded', text: snippet, where: describe(parent) });
      }
    }
  }

  return { overflow, scrollWidth, innerWidth, findings };
}
