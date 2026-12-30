/**
 * Last-resort repair for LLM JSON output that has unescaped double quotes
 * inside string values.
 *
 * Some models — typically smaller or local ones — emit `"` characters
 * inside a JSON string value without escaping them (e.g. when the source
 * text contains quoted words). That single unescaped quote invalidates the
 * whole object, and a bare `JSON.parse` then fails or, worse, "succeeds"
 * with a truncated shape. Callers that would otherwise silently fall back
 * to an empty result can run this pass first and retry.
 *
 * The walk tracks in-string and escape state. A `"` inside a string closes
 * it only when the next non-whitespace char is a structural token
 * (`,` `}` `]` `:` or end-of-text); anything else is treated as a literal
 * the model forgot to escape and is emitted as `\"`. Already-escaped
 * quotes and fully valid JSON pass through unchanged, so this is safe to
 * use as a final fallback without corrupting correct output.
 */
export function repairUnescapedQuotes(text: string): string {
  const ws = " \t\r\n";
  let out = "";
  let inString = false;
  let escaped = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (!inString) {
      if (ch === '"') inString = true;
      out += ch;
      continue;
    }
    if (escaped) {
      out += ch;
      escaped = false;
      continue;
    }
    if (ch === "\\") {
      out += ch;
      escaped = true;
      continue;
    }
    if (ch === '"') {
      let j = i + 1;
      while (j < text.length && ws.includes(text[j])) j++;
      const next = j < text.length ? text[j] : "";
      if (next === "," || next === "}" || next === "]" || next === ":" || next === "") {
        inString = false;
        out += ch;
      } else {
        out += '\\"';
      }
    } else {
      out += ch;
    }
  }
  return out;
}
