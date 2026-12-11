// @ts-check
/** Tests of the local rule (node:test + ESLint RuleTester, typescript-eslint parser with JSX). */
import { RuleTester } from 'eslint';
import { describe, it } from 'node:test';
import tseslint from 'typescript-eslint';
import plugin from './no-hardcoded-ui-text.js';

RuleTester.describe = describe;
RuleTester.it = it;
RuleTester.itOnly = it.only;

const ruleTester = new RuleTester({
  languageOptions: {
    parser: tseslint.parser,
    parserOptions: { ecmaFeatures: { jsx: true } },
  },
});

/** @param {string} text */
const error = (text) => ({ messageId: 'hardcoded', data: { text } });

ruleTester.run('no-hardcoded-ui-text', plugin.rules['no-hardcoded-ui-text'], {
  valid: [
    // catalog calls and variables are not literals
    { code: "const x = <div>{t('web.save')}</div>;", filename: 't.tsx' },
    { code: 'const x = <div>{value}</div>;', filename: 't.tsx' },
    { code: "const x = <div>{flag && t('web.save')}</div>;", filename: 't.tsx' },
    { code: "const x = <div>{flag ? t('web.a') : t('web.b')}</div>;", filename: 't.tsx' },
    { code: 'const x = <div>{`${n} / ${m}`}</div>;', filename: 't.tsx' },
    // no letters
    { code: 'const x = <div>123 — …</div>;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="42" />;', filename: 't.tsx' },
    // names and code-like tokens
    { code: 'const x = <div>CSV</div>;', filename: 't.tsx' },
    { code: 'const x = <div>Orange · Python</div>;', filename: 't.tsx' },
    { code: 'const x = <div>R</div>;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="rank=8" />;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="~/.ssh/id_ed25519" />;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="https://api.example.com/v1" />;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="~/research/my-project" />;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="provider:model" />;', filename: 't.tsx' },
    { code: 'const x = <input placeholder="analysis/plot_loss.py" />;', filename: 't.tsx' },
    // code-like elements and aria-hidden (decorative glyphs)
    { code: 'const x = <pre>orange web</pre>;', filename: 't.tsx' },
    { code: 'const x = <code>Save changes</code>;', filename: 't.tsx' },
    { code: 'const x = <kbd>Ctrl</kbd>;', filename: 't.tsx' },
    { code: 'const x = <samp>Save</samp>;', filename: 't.tsx' },
    { code: 'const x = <var>Save</var>;', filename: 't.tsx' },
    { code: 'const x = <span aria-hidden="true">文A</span>;', filename: 't.tsx' },
    { code: 'const x = <span aria-hidden={true}>文A</span>;', filename: 't.tsx' },
    { code: 'const x = <div aria-hidden="true"><span>Save</span></div>;', filename: 't.tsx' },
    // props outside the list are not UI text
    { code: 'const x = <div data-id="Save changes" />;', filename: 't.tsx' },
    { code: 'const x = <div className="Save changes" />;', filename: 't.tsx' },
    // options
    { code: 'const x = <div>Save</div>;', filename: 't.tsx', options: [{ allowWords: ['Save'] }] },
    { code: 'const x = <div foo="Save" />;', filename: 't.tsx', options: [{ props: ['bar'] }] },
  ],
  invalid: [
    { code: 'const x = <div>Save changes</div>;', filename: 't.tsx', errors: [error('Save changes')] },
    { code: 'const x = <div>保存更改</div>;', filename: 't.tsx', errors: [error('保存更改')] },
    { code: 'const x = <p>PDF export</p>;', filename: 't.tsx', errors: [error('PDF export')] },
    { code: "const x = <div>{'Save'}</div>;", filename: 't.tsx', errors: [error('Save')] },
    { code: 'const x = <div>{`Step ${n}`}</div>;', filename: 't.tsx', errors: [error('Step')] },
    { code: 'const x = <div>{`Save ${n} now`}</div>;', filename: 't.tsx', errors: [error('Save'), error('now')] },
    {
      code: "const x = <div>{flag ? 'Save' : 'Cancel'}</div>;",
      filename: 't.tsx',
      errors: [error('Save'), error('Cancel')],
    },
    { code: "const x = <div>{flag && 'Save'}</div>;", filename: 't.tsx', errors: [error('Save')] },
    { code: "const x = <div>{flag || 'Save'}</div>;", filename: 't.tsx', errors: [error('Save')] },
    { code: 'const x = <input placeholder="acc" />;', filename: 't.tsx', errors: [error('acc')] },
    { code: 'const x = <button title="Save" />;', filename: 't.tsx', errors: [error('Save')] },
    { code: 'const x = <img alt="A chart" />;', filename: 't.tsx', errors: [error('A chart')] },
    { code: 'const x = <div aria-label="Save" />;', filename: 't.tsx', errors: [error('Save')] },
    {
      code: 'const x = <Field label="Save" hint="Try again" />;',
      filename: 't.tsx',
      errors: [error('Save'), error('Try again')],
    },
    {
      code: 'const x = <Section title="Results" subtitle="All runs" />;',
      filename: 't.tsx',
      errors: [error('Results'), error('All runs')],
    },
    { code: 'const x = <span aria-hidden="false">Save</span>;', filename: 't.tsx', errors: [error('Save')] },
    { code: 'const x = <div><code>ok</code>Save</div>;', filename: 't.tsx', errors: [error('Save')] },
    {
      code: 'const x = <div foo="Save" />;',
      filename: 't.tsx',
      options: [{ props: ['foo'] }],
      errors: [error('Save')],
    },
    {
      code: 'const x = <div>{flag ? <b>Save</b> : <i>Cancel</i>}</div>;',
      filename: 't.tsx',
      errors: [error('Save'), error('Cancel')],
    },
  ],
});
