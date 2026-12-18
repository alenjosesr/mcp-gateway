/**
 * What a tool answered, shown safely (Try it, ADR section 15).
 *
 * A tool result is whatever the server chose to send, so it is treated as
 * untrusted data:
 * - text is shown as text: React escapes it, and nothing here sets HTML;
 * - images are shown only as `data:` URLs (the console's CSP allows nothing
 *   else), only as PNG, JPEG, GIF or WebP (no SVG, which can carry script),
 *   and only up to `MAX_IMAGE_BYTES`;
 * - links are shown, with a copy button, never opened or fetched;
 * - audio and binary resources are described, never played or decoded;
 * - long text is cut at `SHOW_FIRST` characters, with "Show all".
 */
import { useState } from "react";
import type { ContentItem } from "../api/types";
import { CopyButton } from "./ui/feedback";
import { Badge, Button } from "./ui/primitives";

/** Characters shown before "Show all". */
export const SHOW_FIRST = 4000;
/** The largest image shown, decoded. */
export const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
const IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);
const BASE64 = /^[A-Za-z0-9+/]*={0,2}$/;

/** About how many bytes a base64 text decodes to. */
export function decodedSize(base64: string): number {
  const pad = base64.endsWith("==") ? 2 : base64.endsWith("=") ? 1 : 0;
  return Math.floor((base64.length * 3) / 4) - pad;
}

/** A `data:` URL for an image we are willing to show, or why not. */
export function imageSource(mimeType: unknown, data: unknown): { src: string } | { refused: string } {
  const type = typeof mimeType === "string" ? mimeType.toLowerCase() : "";
  if (!IMAGE_TYPES.has(type)) return { refused: `${type || "an unknown type"} isn't shown; only PNG, JPEG, GIF and WebP are.` };
  if (typeof data !== "string" || !BASE64.test(data)) return { refused: "The image data isn't valid base64." };
  const size = decodedSize(data);
  if (size > MAX_IMAGE_BYTES) return { refused: `The image is ${kb(size)}, more than the ${kb(MAX_IMAGE_BYTES)} shown here.` };
  return { src: `data:${type};base64,${data}` };
}

function kb(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Text in a box, cut at `SHOW_FIRST` characters until "Show all". */
export function LongText({ text, label, mono = true }: { text: string; label: string; mono?: boolean }) {
  const [all, setAll] = useState(false);
  const long = text.length > SHOW_FIRST;
  const shown = long && !all ? text.slice(0, SHOW_FIRST) : text;
  return (
    <div className="overflow-hidden rounded-lg border border-rule bg-[var(--glass-strong)]">
      <div className="flex items-center justify-between gap-3 border-b border-rule px-3 py-1.5">
        <span className="text-[12.5px] text-muted">{label}</span>
        <CopyButton text={text} />
      </div>
      <pre
        tabIndex={0}
        aria-label={label}
        className={`max-h-[28rem] overflow-auto whitespace-pre-wrap p-3.5 text-[12.5px] leading-relaxed text-ink [overflow-wrap:anywhere] ${mono ? "font-mono" : "font-sans text-[13.5px]"}`}
      >
        {shown}
        {long && !all && <span className="text-faint">…</span>}
      </pre>
      {long && (
        <div className="flex items-center justify-between gap-3 border-t border-rule px-3 py-1.5 text-[12.5px] text-muted">
          <span>{all ? `All ${text.length.toLocaleString()} characters` : `First ${SHOW_FIRST.toLocaleString()} of ${text.length.toLocaleString()} characters`}</span>
          <Button variant="ghost" size="sm" onClick={() => setAll(!all)} aria-expanded={all}>
            {all ? "Show less" : "Show all"}
          </Button>
        </div>
      )}
    </div>
  );
}

function ContentBlock({ item, index }: { item: ContentItem; index: number }) {
  const it = item as Record<string, unknown>;
  const n = index + 1;
  switch (item.type) {
    case "text":
      return <LongText text={String(it.text ?? "")} label={`Text ${n}`} />;
    case "image": {
      const image = imageSource(it.mimeType, it.data);
      return (
        <figure className="rounded-lg border border-rule bg-[var(--glass-strong)] p-3">
          <figcaption className="mb-2 flex items-center gap-2 text-[12.5px] text-muted">
            Image {n} <Badge>{String(it.mimeType ?? "unknown")}</Badge>
          </figcaption>
          {"src" in image ? (
            <img src={image.src} alt={`Image ${n} from the tool`} className="max-h-96 max-w-full rounded-md" />
          ) : (
            <p className="text-[13px] text-muted">{image.refused}</p>
          )}
        </figure>
      );
    }
    case "audio":
      return (
        <p className="rounded-lg border border-rule bg-[var(--glass-strong)] px-3 py-2.5 text-[13px] text-muted">
          Audio {n} ({String(it.mimeType ?? "unknown type")}, {kb(decodedSize(String(it.data ?? "")))}), not played here.
        </p>
      );
    case "resource_link":
      return <Link n={n} uri={String(it.uri ?? "")} name={(it.title ?? it.name) as string | undefined} description={it.description as string | undefined} mimeType={it.mimeType as string | undefined} />;
    case "resource": {
      const r = (it.resource ?? {}) as Record<string, unknown>;
      if (typeof r.text === "string") return <LongText text={r.text} label={`Resource ${n}: ${String(r.uri ?? "")}`} />;
      return (
        <p className="rounded-lg border border-rule bg-[var(--glass-strong)] px-3 py-2.5 text-[13px] text-muted">
          Resource {n}: <code className="font-mono text-ink [overflow-wrap:anywhere]">{String(r.uri ?? "")}</code>, binary ({kb(decodedSize(String(r.blob ?? "")))}), not shown.
        </p>
      );
    }
    default:
      return <LongText text={JSON.stringify(item, null, 2)} label={`Content ${n} (${String(item.type)})`} />;
  }
}

/** A link the tool sent: shown and copyable, never opened or fetched. */
function Link({ n, uri, name, description, mimeType }: { n: number; uri: string; name?: string; description?: string; mimeType?: string }) {
  return (
    <div className="rounded-lg border border-rule bg-[var(--glass-strong)] px-3 py-2.5">
      <p className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted">
        Link {n}
        {mimeType && <Badge>{mimeType}</Badge>}
        <span>Not opened: copy it if you trust it.</span>
      </p>
      {name && <p className="mt-1 font-medium text-ink">{name}</p>}
      <div className="mt-1 flex items-center gap-2">
        <code className="min-w-0 flex-1 font-mono text-[12.5px] text-ink [overflow-wrap:anywhere]">{uri}</code>
        <CopyButton text={uri} iconOnly label="Copy link" />
      </div>
      {description && <p className="mt-1 text-[13px] text-muted">{description}</p>}
    </div>
  );
}

/** Every content item, then the structured content, if any. */
export function ToolResult({ content, structured }: { content: ContentItem[]; structured: unknown }) {
  return (
    <div className="grid gap-3">
      {content.length === 0 && structured == null && <p className="text-muted">The tool answered with nothing.</p>}
      {content.map((item, i) => (
        <ContentBlock key={i} item={item} index={i} />
      ))}
      {structured != null && <LongText text={JSON.stringify(structured, null, 2)} label="Structured content" />}
    </div>
  );
}
