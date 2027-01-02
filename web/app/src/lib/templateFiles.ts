import type { AddPaperTemplateRequest } from '@orange/sdk';
import { readAsBase64 } from './files';

/** An official template as the user chose it: what is sent, or why it is not (`errors.papers.<code>`). */
export type TemplateSource = Pick<AddPaperTemplateRequest, 'name' | 'content_base64' | 'files'>;
export interface TemplateProblem {
  code: 'template_file_type' | 'template_too_large';
  values: Record<string, string | number>;
}

// as orange_core.papers.templatefiles has them
const MAX_MB = 10;
const MAX_FILES = 2000;
const TEXT = /\.(tex|cls|sty|bst|clo|cfg|def|fd|ldf|bbx|cbx|lbx)$/i;
const PICTURE = /\.(pdf|png|jpe?g)$/i;
const KINDS: [RegExp, string][] = [
  [/\.(docx|dotx)$/i, 'word'],
  [/\.(doc|dot)$/i, 'word_old'],
  [/\.caj$/i, 'caj'],
  [/\.(rar|7z|tar|gz|tgz|bz2|xz)$/i, 'archive'],
];

const tooLarge = (): TemplateProblem => ({ code: 'template_too_large', values: { kind: 'size', limit: MAX_MB, file: '' } });

/** A file that is no template is named before anything is sent. */
export async function readTemplateZip(file: File): Promise<TemplateSource | TemplateProblem> {
  if (!/\.zip$/i.test(file.name)) {
    return { code: 'template_file_type', values: { file: file.name, kind: KINDS.find(([names]) => names.test(file.name))?.[1] ?? 'other' } };
  }
  return file.size > MAX_MB * 1024 * 1024 ? tooLarge() : { name: file.name, content_base64: await readAsBase64(file) };
}

/** Only the TeX files of the folder and the pictures that one of them names are sent; the others are only named. */
export async function readTemplateFolder(chosen: File[]): Promise<TemplateSource | TemplateProblem> {
  const files = chosen
    .map((file) => ({ file, path: file.webkitRelativePath.split('/').slice(1).join('/') || file.name }))
    .filter(({ path }) => !path.split('/').some((part) => part.startsWith('.') || part === '__MACOSX'));
  if (files.length > MAX_FILES) return { code: 'template_too_large', values: { kind: 'members', limit: MAX_FILES, file: '' } };
  const texts = files.filter(({ path }) => TEXT.test(path));
  if (size(texts) > MAX_MB) return tooLarge();
  const text = (await Promise.all(texts.map(({ file }) => file.text()))).join('\n');
  const stem = (path: string) => path.slice(path.lastIndexOf('/') + 1).replace(/\.[^.]*$/, '');
  const pictures = files.filter(({ path }) => PICTURE.test(path) && text.includes(stem(path)));
  const sent = [...texts, ...pictures.filter((x) => size([x]) <= MAX_MB)];
  if (size(sent) > MAX_MB) return tooLarge();
  const named = files.filter((x) => !sent.includes(x) && (!PICTURE.test(x.path) || pictures.includes(x)));
  return {
    name: chosen[0]?.webkitRelativePath.split('/')[0] || 'template',
    files: [
      ...(await Promise.all(sent.map(async ({ path, file }) => ({ path, content_base64: await readAsBase64(file) })))),
      ...named.map(({ path }) => ({ path, content_base64: null })),
    ],
  };
}

const size = (files: { file: File }[]): number => files.reduce((sum, { file }) => sum + file.size, 0) / (1024 * 1024);
