/**
 * Small diff helpers for the approval screen (ADR section 12: "what changed, word by word").
 * No dependency: an LCS over tokens is plenty for tool descriptions and schemas.
 */

export type DiffPart = { kind: "same" | "add" | "del"; text: string };

/** Longest-common-subsequence diff of two token lists, merged into runs. */
export function diffTokens(a: string[], b: string[]): DiffPart[] {
  const n = a.length;
  const m = b.length;
  // Guard against pathological inputs: fall back to "all removed, all added".
  if (n * m > 4_000_000) {
    return merge([
      ...a.map((t) => ({ kind: "del" as const, text: t })),
      ...b.map((t) => ({ kind: "add" as const, text: t })),
    ]);
  }
  const table: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i][j] =
        a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    }
  }
  const parts: DiffPart[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      parts.push({ kind: "same", text: a[i] });
      i++;
      j++;
    } else if (table[i + 1][j] >= table[i][j + 1]) {
      parts.push({ kind: "del", text: a[i++] });
    } else {
      parts.push({ kind: "add", text: b[j++] });
    }
  }
  while (i < n) parts.push({ kind: "del", text: a[i++] });
  while (j < m) parts.push({ kind: "add", text: b[j++] });
  return merge(parts);
}

function merge(parts: DiffPart[]): DiffPart[] {
  const out: DiffPart[] = [];
  for (const part of parts) {
    const last = out[out.length - 1];
    if (last && last.kind === part.kind) last.text += part.text;
    else out.push({ ...part });
  }
  return out;
}

/** Split text into words and the whitespace between them, so joining gives the text back. */
export function words(text: string): string[] {
  return text.match(/\s+|[^\s]+/g) ?? [];
}

/** Word-level diff of two descriptions. */
export function diffWords(before: string, after: string): DiffPart[] {
  return diffTokens(words(before), words(after));
}

/** Pretty JSON with sorted keys, so key order never shows up as a change. */
export function stableJson(value: unknown): string {
  return JSON.stringify(sortKeys(value), null, 2) ?? "null";
}

function sortKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortKeys);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value as Record<string, unknown>)
        .sort()
        .map((k) => [k, sortKeys((value as Record<string, unknown>)[k])]),
    );
  }
  return value;
}

export type LinePart = { kind: "same" | "add" | "del"; line: string };

/** Line-level diff of two JSON values (for inputSchema). */
export function diffJson(before: unknown, after: unknown): LinePart[] {
  const a = stableJson(before).split("\n");
  const b = stableJson(after).split("\n");
  const out: LinePart[] = [];
  // Diff line by line: tokens are whole lines plus a newline marker.
  for (const part of diffTokens(
    a.map((l) => l + "\n"),
    b.map((l) => l + "\n"),
  )) {
    for (const line of part.text.split("\n").slice(0, -1)) out.push({ kind: part.kind, line });
  }
  return out;
}

export function sameJson(a: unknown, b: unknown): boolean {
  return stableJson(a) === stableJson(b);
}

/** Codes for invisible and direction-changing characters, such as U+200B. */
export function codePoint(ch: string): string {
  const cp = ch.codePointAt(0) ?? 0;
  return "U+" + cp.toString(16).toUpperCase().padStart(4, "0");
}

// Same rule as the backend (src/mcpgw/approvals.py hidden_characters): format, private-use,
// surrogate and unassigned characters, control characters other than tab and newlines.
const INVISIBLE = /[\p{Cf}\p{Co}\p{Cs}\p{Cn}]|(?![\n\t\r])\p{Cc}/gu;

/** Replace invisible characters with a visible ⟦U+XXXX⟧ marker so a reviewer can see them. */
export function revealHidden(text: string): string {
  return text.replace(INVISIBLE, (ch) => `⟦${codePoint(ch)}⟧`);
}
