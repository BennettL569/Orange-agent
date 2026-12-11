/**
 * Pseudo-localization (plan §5.13 "用伪语言构建后截图，检查中文的换行和排版").
 *
 * `en-XA` is a run-time transform of the English catalog, never a committed third catalog: ASCII
 * letters become accented look-alikes, the text is padded ~38 % longer and wrapped in `⟦ … ⟧`, so a
 * screenshot shows where longer strings wrap, clip or overflow. Only literal text is transformed —
 * argument names, `#`, plural/select keywords and tags are left untouched, so the result is still a
 * valid ICU message that formats with the same values as the English source.
 */
import { parse, TYPE, type MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { printAST } from '@formatjs/icu-messageformat-parser/printer.js';

/** ASCII letter → accented look-alike (lower and upper case). */
const ACCENTS: Record<string, string> = {
  a: 'á', b: 'ƀ', c: 'ç', d: 'ð', e: 'é', f: 'ƒ', g: 'ĝ', h: 'ĥ', i: 'í', j: 'ĵ',
  k: 'ķ', l: 'ļ', m: 'ɱ', n: 'ñ', o: 'ó', p: 'þ', q: 'ǫ', r: 'ŕ', s: 'š', t: 'ţ',
  u: 'ú', v: 'ṽ', w: 'ŵ', x: 'ẋ', y: 'ý', z: 'ž',
  A: 'Á', B: 'Ɓ', C: 'Ç', D: 'Ð', E: 'É', F: 'Ƒ', G: 'Ĝ', H: 'Ĥ', I: 'Í', J: 'Ĵ',
  K: 'Ķ', L: 'Ļ', M: 'Ṁ', N: 'Ñ', O: 'Ó', P: 'Þ', Q: 'Ǫ', R: 'Ŕ', S: 'Š', T: 'Ţ',
  U: 'Ú', V: 'Ṽ', W: 'Ŵ', X: 'Ẋ', Y: 'Ý', Z: 'Ž',
};

/** Target expansion of the literal text (before the `⟦ … ⟧` wrapper). */
const EXPANSION = 1.38;
/** Safe filler (no ICU meaning, no ASCII letter) used to pad the text to the target length. */
const FILLER = '·';
/** The padding is cut into runs of at most this many fillers, separated by spaces, so it wraps like
 *  words: a long message's padding as one unbreakable run is wider than any real translation. */
const FILLER_RUN = 8;

function accentize(text: string): string {
  let out = '';
  for (const ch of text) out += ACCENTS[ch] ?? ch;
  return out;
}

/** Transform one literal string: accent, pad ~38 %, wrap. Non-ASCII-letter text is left as is. */
function pseudoLiteral(text: string): string {
  if (!/[A-Za-z]/.test(text)) return text;
  const accented = accentize(text);
  const target = Math.ceil(text.length * EXPANSION);
  let padded = accented;
  let run = 0;
  while (padded.length < target) {
    if (run === FILLER_RUN && padded.length + 1 < target) {
      padded += ' ';
      run = 0;
    } else {
      padded += FILLER;
      run += 1;
    }
  }
  return `⟦${padded}⟧`;
}

/** Walk the AST, transforming only literal text (also inside plural/select options and tag children). */
function transform(elements: MessageFormatElement[]): MessageFormatElement[] {
  for (const el of elements) {
    switch (el.type) {
      case TYPE.literal:
        el.value = pseudoLiteral(el.value);
        break;
      case TYPE.plural:
      case TYPE.select:
        for (const option of Object.values(el.options)) transform(option.value);
        break;
      case TYPE.tag:
        transform(el.children);
        break;
      default:
        // argument / number / date / time / pound: never touched
        break;
    }
  }
  return elements;
}

/**
 * Pseudo-localize an ICU message. The result parses and formats with the same argument values as the
 * input; only its literal text is longer and accented. A message that fails to parse is returned
 * unchanged (the catalog check already guarantees valid ICU).
 *
 * The catalogs use `<placeholder>` literals (`<id>`, `<provider:model>` …) and no rich-text tags, so
 * we parse with `ignoreTag` to treat them as text — matching orange_core's ICU subset, which has no
 * tag support. Argument names, `#` and plural/select keywords are never touched.
 */
export function pseudoLocalize(message: string): string {
  let ast: MessageFormatElement[];
  try {
    ast = parse(message, { ignoreTag: true });
  } catch {
    return message;
  }
  return printAST(transform(ast));
}
