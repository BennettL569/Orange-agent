// @ts-check
/**
 * Local ESLint plugin: hard-coded UI text in TSX (plan §5.13 "硬编码的字符串", docs/dev/CI.md §1).
 * Every user-facing string goes through the locale catalogs (`content/locales/{en,zh-CN}`) with
 * `t()` / `label()` / `tryT()` (`src/i18n/useT.ts`). No dependency beyond ESLint itself.
 *
 * Reports:
 * 1. `JSXText` containing a letter (`\p{L}`, so Chinese too);
 * 2. string / template literals that are JSX children (`{'Save'}`, `` {`Step ${n}`} `` static
 *    parts), including both branches of `?:` and the right side of `&&` / `||`;
 * 3. literal values of user-visible props (option `props`).
 *
 * Allowed (option `allowWords` for the names): text without letters; code-like tokens (contain one
 * of `/ \ = _ ~ @ $ # < > { } | ``, a digit, or a `.` / `:` between word characters); the product /
 * standard names; text inside `<code>`, `<pre>`, `<kbd>`, `<samp>`, `<var>`; text inside an element
 * with `aria-hidden="true"` / `{true}` (decorative glyphs).
 *
 * A justified exception: `// eslint-disable-next-line orange/no-hardcoded-ui-text -- <reason>`.
 */

/** Characters that make a token code-like (paths, ids, assignments, markup). */
const CODE_CHARS = new Set(['/', '\\', '=', '_', '~', '@', '$', '#', '<', '>', '{', '}', '|', '`']);
const WORD_DOT = /\w[.:]\w/u;
const LETTER = /\p{L}/u;
const PLACEHOLDER = /\{[^{}]*\}/gu;

/** User-visible props whose literal values are UI text (components/ui.tsx and the panels). */
const DEFAULT_PROPS = [
  'title',
  'placeholder',
  'alt',
  'label',
  'aria-label',
  'aria-description',
  'aria-placeholder',
  'aria-roledescription',
  'aria-valuetext',
  'hint',
  'legend',
  'description',
  'message',
  'heading',
  'subtitle',
  'caption',
  'emptyText',
  'valueText',
];

/** Product / standard names that read the same in every language (each is a name, not prose). */
const DEFAULT_ALLOW_WORDS = [
  'Orange',
  'orange',
  'Python',
  'CSV',
  'PDF',
  'BibTeX',
  'LaTeX',
  'TeX',
  'DOI',
  'ORCID',
  'arXiv',
  'OpenAlex',
  'Crossref',
  'JSON',
  'URL',
  'API',
  'ID',
  'HTTP',
  'R',
];

const CODE_ELEMENTS = new Set(['code', 'pre', 'kbd', 'samp', 'var']);

/**
 * Strip surrounding Unicode punctuation, keeping code characters (they are what makes a token
 * code-like).
 * @param {string} token
 * @returns {string}
 */
function stripPunctuation(token) {
  const isPunct = (/** @type {string} */ ch) => /\p{P}/u.test(ch) && !CODE_CHARS.has(ch);
  let start = 0;
  let end = token.length;
  while (start < end && isPunct(token[start])) start += 1;
  while (end > start && isPunct(token[end - 1])) end -= 1;
  return token.slice(start, end);
}

/**
 * The allow-list: `{…}` placeholders removed, then every token a non-letter, code-like or an
 * allowed name.
 * @param {string} text
 * @param {ReadonlySet<string>} allowWords
 * @returns {boolean}
 */
function textAllowed(text, allowWords) {
  let cleaned = text;
  let prev = '';
  while (cleaned !== prev) {
    prev = cleaned;
    cleaned = cleaned.replace(PLACEHOLDER, ' ');
  }
  for (const raw of cleaned.split(/\s+/u)) {
    const token = stripPunctuation(raw);
    if (!token || !LETTER.test(token)) continue;
    if ([...token].some((ch) => CODE_CHARS.has(ch))) continue;
    if (/\d/u.test(token)) continue;
    if (WORD_DOT.test(token)) continue;
    if (allowWords.has(token)) continue;
    return false;
  }
  return true;
}

/** @type {import('eslint').Rule.RuleModule} */
const rule = {
  meta: {
    type: 'problem',
    docs: {
      description:
        'Require user-facing TSX text to come from the locale catalogs (content/locales) via t()',
    },
    schema: [
      {
        type: 'object',
        properties: {
          props: { type: 'array', items: { type: 'string' } },
          allowWords: { type: 'array', items: { type: 'string' } },
        },
        additionalProperties: false,
      },
    ],
    messages: {
      hardcoded:
        'Hard-coded UI text "{{text}}": add a web.* key to content/locales/en and zh-CN and use t() (docs/dev/CI.md, web/README.md).',
    },
  },
  create(context) {
    const options = context.options[0] ?? {};
    const props = new Set(options.props ?? DEFAULT_PROPS);
    const allowWords = new Set(options.allowWords ?? DEFAULT_ALLOW_WORDS);
    const sourceCode = context.sourceCode;

    /**
     * Text inside a code-like element or an `aria-hidden` element is exempt.
     * @param {import('estree').Node} node
     * @returns {boolean}
     */
    function exempt(node) {
      for (const ancestor of sourceCode.getAncestors(node)) {
        if (ancestor.type !== 'JSXElement') continue;
        const name = ancestor.openingElement.name;
        if (name.type === 'JSXIdentifier' && CODE_ELEMENTS.has(name.name)) return true;
        for (const attr of ancestor.openingElement.attributes) {
          if (attr.type !== 'JSXAttribute' || attr.name.type !== 'JSXIdentifier') continue;
          if (attr.name.name !== 'aria-hidden') continue;
          const value = attr.value;
          if (value && value.type === 'Literal' && value.value === 'true') return true;
          if (
            value &&
            value.type === 'JSXExpressionContainer' &&
            value.expression.type === 'Literal' &&
            value.expression.value === true
          ) {
            return true;
          }
        }
      }
      return false;
    }

    /**
     * @param {string} text
     * @param {import('estree').Node} node
     */
    function checkText(text, node) {
      if (!LETTER.test(text) || textAllowed(text, allowWords) || exempt(node)) return;
      context.report({ node, messageId: 'hardcoded', data: { text: text.trim() } });
    }

    /**
     * Literal-ish expression: string / template literals, both branches of `?:`, the right side of
     * `&&` / `||`.
     * @param {import('estree').Node} expr
     */
    function checkExpression(expr) {
      switch (expr.type) {
        case 'Literal':
          if (typeof expr.value === 'string') checkText(expr.value, expr);
          break;
        case 'TemplateLiteral':
          for (const quasi of expr.quasis) checkText(quasi.value.cooked ?? '', quasi);
          break;
        case 'ConditionalExpression':
          checkExpression(expr.consequent);
          checkExpression(expr.alternate);
          break;
        case 'LogicalExpression':
          if (expr.operator === '&&' || expr.operator === '||') checkExpression(expr.right);
          break;
        default:
          break;
      }
    }

    return {
      /** @param {import('estree').Node & { value: string }} node */
      JSXText(node) {
        checkText(node.value, node);
      },
      /** @param {import('estree').Node & { expression: import('estree').Node, parent: import('estree').Node }} node */
      JSXExpressionContainer(node) {
        const parentType = node.parent?.type;
        if (parentType === 'JSXElement' || parentType === 'JSXFragment') {
          checkExpression(node.expression);
        }
      },
      /** @param {import('estree').Node & { name: { name?: string }, value: import('estree').Node | null }} node */
      JSXAttribute(node) {
        const name = node.name?.name;
        if (typeof name !== 'string' || !props.has(name)) return;
        const value = node.value;
        if (!value) return;
        if (value.type === 'Literal') {
          if (typeof value.value === 'string') checkText(value.value, value);
        } else if (value.type === 'JSXExpressionContainer') {
          checkExpression(value.expression);
        }
      },
    };
  },
};

export default { rules: { 'no-hardcoded-ui-text': rule } };
