// @ts-check
import js from '@eslint/js';
import reactHooks from 'eslint-plugin-react-hooks';
import globals from 'globals';
import tseslint from 'typescript-eslint';
import orange from './eslint-rules/no-hardcoded-ui-text.js';

export default tseslint.config(
  { ignores: ['**/dist/**', '**/node_modules/**', 'app/public/**', 'sdk/src/generated.ts', 'sdk/src/events.generated.ts'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['eslint-rules/**/*.js'],
    languageOptions: { globals: { ...globals.node } },
  },
  {
    files: ['app/src/**/*.tsx'],
    ignores: ['app/src/**/__tests__/**', 'app/src/**/*.test.tsx', 'app/src/test/**', 'app/src/mocks/**'],
    plugins: { orange },
    rules: { 'orange/no-hardcoded-ui-text': 'error' },
  },
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
      '@typescript-eslint/consistent-type-imports': 'error',
      'no-restricted-syntax': [
        'error',
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message: 'Raw HTML is not allowed in the Orange web UI (plan §5.17); render markdown with components/Markdown.',
        },
      ],
      'no-restricted-globals': [
        'error',
        { name: 'sessionStorage', message: 'Do not persist data in the browser beyond UI preferences.' },
      ],
    },
  },
);
