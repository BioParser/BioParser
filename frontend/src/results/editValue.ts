/** Matches ``MAX_EDIT_VALUE_LENGTH`` in ``src/bioparser/ets/edits.py``. */
export const MAX_EDIT_VALUE_LENGTH = 4000;

const ZERO_WIDTH = /[\u200b\u200c\u200d\ufeff\u2060\u00ad\u034f\u061c\u180e\u17b4\u17b5]/gu;
const CONTROL = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g;
const LINE_BREAK = /[\r\n\u2028\u2029]/g;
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

/** NFC single-line text without control chars, aligned with the API normalizer. */
export function sanitizeEditValue(value: string): string {
  let cleaned = value.normalize("NFC").replace(ZERO_WIDTH, "").replace(CONTROL, "");
  cleaned = cleaned
    .replace(INLINE_WS, (match) => (LINE_BREAK.test(match) ? LIST_SEPARATOR : " "))
    .trim();
  return cleaned;
}

export function editValueTooLong(value: string): boolean {
  return value.length > MAX_EDIT_VALUE_LENGTH || utf16Length(value) > MAX_EDIT_VALUE_LENGTH;
}