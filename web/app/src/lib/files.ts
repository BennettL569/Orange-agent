/** Reading files the user picks in the browser (uploads are sent as base64 JSON). */

/** The file's bytes as base64 (FileReader: works in every browser and in jsdom). */
export function readAsBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const url = typeof reader.result === 'string' ? reader.result : '';
      resolve(url.slice(url.indexOf(',') + 1));
    };
    reader.onerror = () => reject(reader.error ?? new Error('the file cannot be read'));
    reader.readAsDataURL(file);
  });
}

const MIB = 1024 * 1024;

/** PDFs given with a point: at most 5, each at most 10 MiB (the server checks again). */
export const MAX_POINT_PDFS = 5;
export const MAX_POINT_PDF_BYTES = 10 * MIB;

/** Notes / a PDF imported as card drafts: Markdown or text up to 2 MiB, a PDF up to 10 MiB. */
export const IMPORT_ACCEPT = '.md,.markdown,.txt,.pdf';
export const MAX_IMPORT_NOTES_BYTES = 2 * MIB;
export const MAX_IMPORT_PDF_BYTES = 10 * MIB;

export const isPdfName = (name: string): boolean => /\.pdf$/i.test(name);
export const isNotesName = (name: string): boolean => /\.(md|markdown|txt)$/i.test(name);

/** Why a file cannot be imported (`errors.points.import_rejected.reason.<code>`), or null. */
export function importFileProblem(file: { name: string; size: number }): 'unsupported_type' | 'too_large' | 'empty' | null {
  if (!isPdfName(file.name) && !isNotesName(file.name)) return 'unsupported_type';
  if (file.size === 0) return 'empty';
  return file.size > (isPdfName(file.name) ? MAX_IMPORT_PDF_BYTES : MAX_IMPORT_NOTES_BYTES) ? 'too_large' : null;
}

/** Why the PDFs picked for a point cannot be sent (`errors.points.pdf_rejected.reason.<code>`), or null. */
export function pointPdfProblem(files: readonly { name: string; size: number }[]): 'not_pdf' | 'too_large' | 'too_many' | 'empty' | null {
  if (files.length > MAX_POINT_PDFS) return 'too_many';
  for (const f of files) {
    if (!isPdfName(f.name)) return 'not_pdf';
    if (f.size === 0) return 'empty';
    if (f.size > MAX_POINT_PDF_BYTES) return 'too_large';
  }
  return null;
}

/** Offer `text` as a download named `name`. */
export function downloadText(name: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}
