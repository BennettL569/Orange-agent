import ReactMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useT } from '../i18n/useT';
import { safeHttpUrl } from '../lib/safeUrl';

/**
 * Safe markdown: raw HTML in the source is dropped (`skipHtml`; no rehype-raw), URLs go through
 * react-markdown's protocol allow-list, images are not loaded (no outbound requests), and links
 * open in a new tab without referrer.
 */
export default function Markdown({ children }: { children: string }) {
  const { t } = useT();
  return (
    <div className="prose-orange text-sm leading-relaxed">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={defaultUrlTransform}
        components={{
          a: ({ href, children: c }) => {
            const safe = safeHttpUrl(href);
            return safe ? (
              <a href={safe} target="_blank" rel="noopener noreferrer">
                {c}
              </a>
            ) : (
              <span>{c}</span>
            );
          },
          img: ({ alt }) => <span className="muted">[{alt || t('web.common.image')}]</span>,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}
