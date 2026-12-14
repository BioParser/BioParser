/** Matches ``MAX_EDIT_VALUE_LENGTH`` in ``src/bioparser/ets/edits.py``. */
export const MAX_EDIT_VALUE_LENGTH = 4000;

const ZERO_WIDTH_CODES = new Set([
  0x200b, 0x200c, 0x200d, 0xfeff, 0x2060, 0x00ad, 0x034f, 0x061c, 0x180e, 0x17b4, 0x17b5,
]);
const LINE_BREAK = /[\r\n\u2028\u2029]/;
const INLINE_WS = /\s+/g;
const LIST_SEPARATOR = " | ";

function utf16Length(value: string): number {
  let length = 0;
  for (const char of value) {
    const code = char.codePointAt(0) ?? 0;
    length += code > 0xffff ? 2 : 1;
  }
  return length;
}

function isStrippedControl(code: number): boolean {
  if (code <= 0x1f) {
    return code !== 0x09 && code !== 0x0a && code !== 0x0d;
  }
  return code >= 0x7f && code <= 0x9f;
}

function stripSpecialChars(value: string): string {
  let out = "";
  for (const char of value) {
    const code = char.codePointAt(0) ?? 0;
    if (ZERO_WIDTH_CODES.has(code) || isStrippedControl(code)) {
      continue;
    }
    out += char;
  }
  return out;
}

/** NFC single-line text without control chars, aligned with the API normalizer. */
export function sanitizeEditValue(value: string): string {
  const cleaned = stripSpecialChars(value.normalize("NFC"));
  const segments: string[] = [];
  for (const segment of cleaned.split(LINE_BREAK)) {
    const part = segment.replace(INLINE_WS, " ").trim();
    if (part !== "") {
      segments.push(part);
    }
  }
  return segments.join(LIST_SEPARATOR);
}

export function editValueTooLong(value: string): boolean {
  return value.length > MAX_EDIT_VALUE_LENGTH || utf16Length(value) > MAX_EDIT_VALUE_LENGTH;
}
