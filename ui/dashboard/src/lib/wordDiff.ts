/**
 * Word-level difference of two texts, with a bounded cost.
 *
 * The words two texts share at the start and end are set aside first (one pass),
 * and only what lies between is compared by longest common subsequence, whose
 * table is one cell per pair of remaining tokens. Past `maxCells` there is no
 * answer: the caller says so rather than show a guess.
 */

export type WordSegment = { type: 'same' | 'removed' | 'added'; text: string };

/** Most table cells one comparison may fill (16 MB): words and the spaces between them
 * both count, so about 1,000 by 1,000 differing words. */
export const MAX_CELLS = 4_000_000;

/** Words and the white space between them, so the segments rebuild each text. */
const tokenize = (s: string) => s.split(/(\s+)/).filter(t => t.length > 0);

/** The segments, and the cells filled; null when the limit would be passed. */
export function diffWords(before: string, after: string, maxCells = MAX_CELLS): { segments: WordSegment[]; cells: number } | null {
  const a = tokenize(before);
  const b = tokenize(after);
  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  while (tail < a.length - head && tail < b.length - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;

  const m = a.length - head - tail;
  const n = b.length - head - tail;
  const cells = m * n;
  if (cells > maxCells) return null;

  const width = n + 1;
  const lcs = new Uint32Array((m + 1) * width);
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      lcs[i * width + j] = a[head + i] === b[head + j]
        ? lcs[(i + 1) * width + j + 1] + 1
        : Math.max(lcs[(i + 1) * width + j], lcs[i * width + j + 1]);
    }
  }

  const segments: WordSegment[] = [];
  const push = (type: WordSegment['type'], text: string) => {
    const last = segments[segments.length - 1];
    if (last?.type === type) last.text += text;
    else segments.push({ type, text });
  };
  for (let k = 0; k < head; k++) push('same', a[k]);
  let i = 0;
  let j = 0;
  while (i < m || j < n) {
    if (i < m && j < n && a[head + i] === b[head + j]) {
      push('same', a[head + i]);
      i++;
      j++;
    } else if (i < m && (j === n || lcs[(i + 1) * width + j] >= lcs[i * width + j + 1])) {
      push('removed', a[head + i]);
      i++;
    } else {
      push('added', b[head + j]);
      j++;
    }
  }
  for (let k = a.length - tail; k < a.length; k++) push('same', a[k]);
  return { segments, cells };
}
