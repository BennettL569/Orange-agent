import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import Markdown from '../components/Markdown';
import { I18nProvider } from '../i18n/I18nProvider';
import { workKeyUrl } from '../lib/safeUrl';

describe('safe markdown', () => {
  it('drops dangerous links, images and raw HTML', () => {
    const { container } = render(
      <I18nProvider initialLocale="en">
        <Markdown>
          {[
            '[click](javascript:alert(1)) and [data](data:text/html;base64,PHNjcmlwdD4=) and [vb](vbscript:x)',
            '',
            '![tracker](http://evil.example/pixel.png) <img src="http://evil.example/x.png"> <a href="javascript:alert(2)">raw</a>',
            '',
            '<script>alert(3)</script><iframe src="https://evil.example"></iframe>',
            '',
            '[ok](https://doi.org/10.1/x)',
          ].join('\n')}
        </Markdown>
      </I18nProvider>,
    );
    const anchors = [...container.querySelectorAll('a')];
    expect(anchors.map((a) => a.getAttribute('href'))).toEqual(['https://doi.org/10.1/x']);
    expect(anchors[0]!.getAttribute('rel')).toContain('noopener');
    expect(anchors[0]!.getAttribute('rel')).toContain('noreferrer');
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('iframe')).toBeNull();
    expect(container.textContent).toContain('click'); // the text of a dropped link stays
    expect(container.textContent).toContain('[tracker]');
  });
});

describe('work key links', () => {
  it('understands canonical core keys and bare ids', () => {
    expect(workKeyUrl('doi:10.1016/j.jcp.2018.10.045')).toBe('https://doi.org/10.1016/j.jcp.2018.10.045');
    expect(workKeyUrl('10.1016/j.jcp.2018.10.045')).toBe('https://doi.org/10.1016/j.jcp.2018.10.045');
    expect(workKeyUrl('arxiv:2010.08895')).toBe('https://arxiv.org/abs/2010.08895');
    expect(workKeyUrl('arXiv:2010.08895v2')).toBe('https://arxiv.org/abs/2010.08895v2');
    expect(workKeyUrl('openalex:W2963403868')).toBe('https://openalex.org/W2963403868');
    expect(workKeyUrl('dblp:conf/iclr/LiKALBSA21')).toBe('https://dblp.org/rec/conf/iclr/LiKALBSA21');
    expect(workKeyUrl('pmid:31452104')).toBe('https://pubmed.ncbi.nlm.nih.gov/31452104/');
    expect(workKeyUrl('31452104')).toBeNull(); // a bare number is not a PubMed id
    expect(workKeyUrl('pmid:0123')).toBeNull();
    expect(workKeyUrl('openreview:YicbFdNTTy')).toBe('https://openreview.net/forum?id=YicbFdNTTy');
    expect(workKeyUrl('openreview:a&b=c')).toBeNull();
    expect(workKeyUrl('javascript:alert(1)')).toBeNull();
    expect(workKeyUrl('just a title')).toBeNull();
  });
});
