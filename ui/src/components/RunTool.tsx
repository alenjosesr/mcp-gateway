/**
 * Running a tool from Try it (ADR section 15): admins only, always asks first.
 *
 * The arguments come from a form built from the tool's input schema
 * (lib/schemaForm), or from a JSON editor checked against the same schema
 * (lib/jsonSchema). Run opens a confirmation that shows exactly what will be
 * sent: server, tool, app and arguments, with the tool's annotations. A tool
 * not marked read-only needs its name typed. The backend checks that too
 * (POST /api/try/run), along with the rules, limits and who may run.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CancelledError, post } from "../api/client";
import type { RunResult, ServedTool, ToolAnnotations } from "../api/types";
import { argDefaults, argFields, argsFromForm, formFromArgs, isJsonField, type FieldSpec } from "../lib/schemaForm";
import { validate } from "../lib/jsonSchema";
import { ToolResult } from "./ToolResult";
import { ErrorBox, Notice, ResultBadge, StepList } from "./ui/feedback";
import { Dialog } from "./ui/overlay";
import { Badge, Button, cx, Field, Input, Select, Spinner, Textarea } from "./ui/primitives";

/**
 * Whether the signed-in person may run tools: admins only, never viewers.
 * The one place the UI asks. With console roles this becomes `useCanEdit()`
 * from lib/role; the backend refuses viewers either way.
 */
function useCanRun(): boolean {
  return true;
}

/** A tool counts as read-only only if its server says so; anything else may change data. */
export function isReadOnly(a: ToolAnnotations): boolean {
  return a.readOnlyHint === true;
}

/** The tool's annotations as badges. They are the server's own claims. */
export function AnnotationBadges({ annotations: a }: { annotations: ToolAnnotations }) {
  return (
    <span className="flex flex-wrap gap-1.5">
      {isReadOnly(a) ? (
        <Badge tone="ok" title="The server says this tool only reads">read-only</Badge>
      ) : (
        <Badge tone="warn" title="The server doesn't say this tool is read-only, so it may change or delete data">may change data</Badge>
      )}
      {!isReadOnly(a) && a.destructiveHint !== false && (
        <Badge tone="bad" title={a.destructiveHint ? "The server says this tool may delete or overwrite data" : "The server doesn't say it never deletes or overwrites; MCP assumes it may"}>
          may delete data
        </Badge>
      )}
      {a.openWorldHint !== false ? (
        <Badge tone="info" title="The server doesn't say the tool stays within its own system; it may reach others, such as the internet (open world)">may reach outside</Badge>
      ) : (
        <Badge title="The server says this tool stays within its own system (closed world)">stays inside</Badge>
      )}
      {a.idempotentHint && <Badge title="The server says calling it twice does the same as once">idempotent</Badge>}
    </span>
  );
}

export function RunTool({ app, tool, served }: { app: string; tool: string; served: ServedTool }) {
  const canRun = useCanRun();
  const fields = useMemo(() => argFields(served.input_schema), [served.input_schema]);
  const [mode, setMode] = useState<"form" | "json">("form");
  const [values, setValues] = useState<Record<string, string>>(() => argDefaults(fields));
  const [json, setJson] = useState("{}");
  const [problems, setProblems] = useState<string[]>([]);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<Record<string, unknown> | null>(null);

  /** The arguments as they are now, or why they can't be sent. */
  const read = (): { args: Record<string, unknown> } | { problems: string[]; fields?: Record<string, string> } => {
    if (mode === "json") {
      let parsed: unknown;
      try {
        parsed = JSON.parse(json || "{}");
      } catch {
        return { problems: ["The arguments aren't valid JSON."] };
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return { problems: ["The arguments must be a JSON object, such as {\"number\": 1}."] };
      return { args: parsed as Record<string, unknown> };
    }
    const { args, errors } = argsFromForm(fields, values);
    if (Object.keys(errors).length) return { problems: ["Some fields need a fix."], fields: errors };
    return { args };
  };

  const switchTo = (next: "form" | "json") => {
    if (next === mode) return;
    // To JSON, carry over what the form can read; an empty field just stays out.
    const now = next === "json" ? { args: argsFromForm(fields, values).args } : read();
    if ("problems" in now) {
      setProblems(now.problems);
      setFieldErrors(now.fields ?? {});
      return;
    }
    if (next === "json") setJson(JSON.stringify(now.args, null, 2));
    else setValues(formFromArgs(fields, now.args));
    setProblems([]);
    setFieldErrors({});
    setMode(next);
  };

  const review = () => {
    const now = read();
    if ("problems" in now) {
      setProblems(now.problems);
      setFieldErrors(now.fields ?? {});
      return;
    }
    const found = validate(served.input_schema, now.args);
    setFieldErrors({});
    setProblems(found);
    if (!found.length) setPending(now.args);
  };

  const run = useRun();

  if (!canRun) return <Notice title="Only admins can run tools">You can see the explanation, but running a tool is for admins of this gateway.</Notice>;
  if (served.cannot_run) return <Notice tone="warn" title="Try it can't run this tool">{served.cannot_run}</Notice>;

  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <AnnotationBadges annotations={served.annotations} />
        <div role="group" aria-label="How to enter the arguments" className="inline-flex rounded-lg border border-rule-strong p-0.5">
          {(["form", "json"] as const).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={mode === m}
              onClick={() => switchTo(m)}
              className={cx("rounded-md px-3 py-1 text-[12.5px] font-medium transition-colors", mode === m ? "bg-accent text-on-accent" : "text-muted hover:text-ink")}
            >
              {m === "form" ? "Form" : "JSON"}
            </button>
          ))}
        </div>
      </div>
      {served.description && <p className="text-[13.5px] text-muted [overflow-wrap:anywhere]">{served.description}</p>}

      {mode === "form" ? (
        fields.length === 0 ? (
          <p className="text-[13.5px] text-muted">This tool takes no arguments.</p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2">
            {fields.map((f) => (
              <ArgInput key={f.key} spec={f} value={values[f.key] ?? ""} error={fieldErrors[f.key]} onChange={(v) => setValues((old) => ({ ...old, [f.key]: v }))} />
            ))}
          </div>
        )
      ) : (
        <Field label="Arguments (JSON)" help="Checked against the tool's input schema before anything is sent.">
          {(p) => <Textarea {...p} mono spellCheck={false} rows={8} value={json} onChange={(e) => setJson(e.target.value)} />}
        </Field>
      )}

      {problems.length > 0 && (
        <div role="alert" className="rounded-xl border border-[color-mix(in_srgb,var(--bad)_40%,transparent)] bg-bad-soft px-4 py-3 text-[13px]">
          <p className="font-medium text-bad">These arguments don't fit the tool's input schema.</p>
          <ul className="mt-1 list-disc pl-5 text-ink">
            {problems.map((p) => (
              <li key={p} className="[overflow-wrap:anywhere]">
                {p}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={review} disabled={run.running} variant={isReadOnly(served.annotations) ? "primary" : "danger"}>
          Run as {app}…
        </Button>
        {run.running && (
          <>
            <span className="inline-flex items-center gap-2 text-[13px] text-muted" role="status">
              <Spinner /> Running, {run.elapsed} s{served.timeout_s ? ` (gives up after ${served.timeout_s} s)` : ""}
            </span>
            <Button variant="quiet" size="sm" onClick={run.cancel}>
              Cancel
            </Button>
          </>
        )}
        {!run.running && <span className="text-[12.5px] text-muted">Calls the tool for real, after you confirm. Logged under your name.</span>}
      </div>

      <RunConfirm
        open={pending !== null}
        app={app}
        tool={tool}
        served={served}
        args={pending ?? {}}
        onClose={() => setPending(null)}
        onConfirm={(confirm) => {
          const args = pending ?? {};
          setPending(null);
          run.start({ app, tool, arguments: args, confirm });
        }}
      />

      {run.cancelled && <Notice title="Cancelled">The gateway stopped waiting and ended the call. The server may still have done the work; Activity shows it as cancelled.</Notice>}
      <ErrorBox error={run.error} what="Running the tool" />
      {run.result && <RunOutcome result={run.result} />}
    </div>
  );
}

/** One argument: its name as the tool knows it, its description as help. */
function ArgInput({ spec, value, error, onChange }: { spec: FieldSpec; value: string; error?: string; onChange: (v: string) => void }) {
  const label = (
    <span className="inline-flex items-center gap-2">
      <code className="font-mono text-[12.5px]">{spec.key}</code>
      <span className="text-[11.5px] font-normal text-faint">{kindLabel(spec)}</span>
    </span>
  );
  const json = isJsonField(spec);
  return (
    <Field label={label} help={spec.help} error={error} optional={!spec.required} className={json ? "sm:col-span-2" : undefined}>
      {(p) =>
        spec.kind === "boolean" || spec.kind === "enum" ? (
          <Select {...p} value={value} onChange={(e) => onChange(e.target.value)}>
            {!spec.required || value === "" ? <option value="">{spec.required ? "Choose" : "Not set (the tool's default)"}</option> : null}
            {(spec.kind === "boolean" ? [{ value: "true", label: "true" }, { value: "false", label: "false" }] : (spec.options ?? [])).map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
        ) : json || spec.kind === "text" ? (
          <Textarea {...p} mono spellCheck={false} rows={4} placeholder={spec.kind === "headers" ? "[]" : json ? "{}" : undefined} value={value} onChange={(e) => onChange(e.target.value)} />
        ) : (
          <Input {...p} mono={spec.kind === "integer"} inputMode={spec.kind === "integer" ? "decimal" : undefined} value={value} onChange={(e) => onChange(e.target.value)} />
        )
      }
    </Field>
  );
}

function kindLabel(spec: FieldSpec): string {
  return { string: "text", text: "text", integer: "number", boolean: "true/false", enum: "choice", object: "JSON object", map: "JSON object", headers: "JSON list" }[spec.kind];
}

/**
 * The last question before a real call: exactly what will be sent, and to whom.
 * A tool not marked read-only needs its name typed; the button stays off until it matches.
 */
export function RunConfirm({
  open,
  app,
  tool,
  served,
  args,
  onClose,
  onConfirm,
}: {
  open: boolean;
  app: string;
  tool: string;
  served: ServedTool;
  args: Record<string, unknown>;
  onClose: () => void;
  onConfirm: (confirm: string) => void;
}) {
  const strong = !isReadOnly(served.annotations);
  const [typed, setTyped] = useState("");
  useEffect(() => {
    if (open) setTyped("");
  }, [open]);
  const ready = !strong || typed === tool;
  return (
    <Dialog
      open={open}
      onClose={onClose}
      wide
      title={strong ? `Run ${tool}? It may change data` : `Run ${tool}?`}
      footer={
        <>
          <Button variant="quiet" onClick={onClose} autoFocus={!strong}>
            Cancel
          </Button>
          <Button variant={strong ? "danger" : "primary"} disabled={!ready} onClick={() => onConfirm(strong ? typed : tool)}>
            Run it
          </Button>
        </>
      }
    >
      <p className="text-muted">
        This really calls the tool, as the app <strong className="text-ink">{app}</strong>, through the same checks as the app's own calls. It's logged under your name.
      </p>
      <dl className="mt-4 grid grid-cols-[96px_minmax(0,1fr)] gap-x-3 gap-y-2 text-[13.5px] sm:grid-cols-[120px_minmax(0,1fr)]">
        <dt className="text-muted">Server</dt>
        <dd className="font-mono text-[12.5px] text-ink">{served.server}</dd>
        <dt className="text-muted">Tool</dt>
        <dd className="font-mono text-[12.5px] text-ink [overflow-wrap:anywhere]">
          {tool} <span className="text-muted">({served.name} on the server)</span>
        </dd>
        <dt className="text-muted">As app</dt>
        <dd className="font-mono text-[12.5px] text-ink">{app}</dd>
        <dt className="text-muted">Annotations</dt>
        <dd>
          <AnnotationBadges annotations={served.annotations} />
          <p className="mt-1 text-[12.5px] text-muted">The server's own claims. Nobody checks them.</p>
        </dd>
      </dl>
      <p className="mb-1.5 mt-4 text-[12.5px] font-medium text-muted">Arguments, exactly as sent</p>
      <pre aria-label="Arguments, exactly as sent" tabIndex={0} className="max-h-64 overflow-auto rounded-lg border border-rule bg-[var(--glass-strong)] p-3 font-mono text-[12.5px] text-ink [overflow-wrap:anywhere] whitespace-pre-wrap">
        {JSON.stringify(args, null, 2)}
      </pre>
      {strong && (
        <div className="mt-4">
          <Field label={<>Type <code className="font-mono">{tool}</code> to confirm</>} help="The server doesn't say this tool is read-only, so it may change or delete data.">
            {(p) => <Input {...p} mono autoFocus autoComplete="off" spellCheck={false} value={typed} onChange={(e) => setTyped(e.target.value)} />}
          </Field>
        </div>
      )}
    </Dialog>
  );
}

/** One run in progress or done: start, cancel, elapsed seconds and the outcome. */
function useRun() {
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [result, setResult] = useState<RunResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [cancelled, setCancelled] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []); // leaving the page ends the run
  useEffect(() => {
    if (!running) return;
    const started = Date.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 500);
    return () => window.clearInterval(timer);
  }, [running]);
  const start = async (body: { app: string; tool: string; arguments: Record<string, unknown>; confirm: string }) => {
    const c = new AbortController();
    controller.current = c;
    setRunning(true);
    setElapsed(0);
    setResult(null);
    setError(null);
    setCancelled(false);
    try {
      setResult(await post<RunResult>("/api/try/run", body, c.signal));
    } catch (e) {
      if (e instanceof CancelledError) setCancelled(true);
      else setError(e);
    } finally {
      if (controller.current === c) controller.current = null;
      setRunning(false);
    }
  };
  return { running, elapsed, result, error, cancelled, start, cancel: () => controller.current?.abort() };
}

/** What happened: the call log's result, how long it took, and what the tool answered. */
export function RunOutcome({ result }: { result: RunResult }) {
  const refused = result.steps !== null;
  return (
    <section aria-label="Result" className="grid gap-3 border-t border-rule pt-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <h3 className="text-[16px]">{refused ? "The gateway refused the call" : result.is_error ? "The tool answered with an error" : "The tool answered"}</h3>
        <ResultBadge result={result.result} />
        <span className="tabular-nums text-[13px] text-muted">{Math.round(result.duration_ms)} ms</span>
        {result.call_id && (
          <Link to={`/activity?call=${result.call_id}`} className="ml-auto text-[13px] text-accent-ink underline underline-offset-2">
            See it in Activity
          </Link>
        )}
      </div>
      {refused && result.steps && (
        <>
          <p className="text-[13.5px] text-muted">The same answer explain gives. An app calling it would see the message below.</p>
          <StepList steps={result.steps} />
        </>
      )}
      {result.detail && result.result !== "ok" && (
        <p className="text-[13px] text-muted">
          Logged as: <span className="text-ink [overflow-wrap:anywhere]">{result.detail}</span>
        </p>
      )}
      <ToolResult content={result.content} structured={result.structured_content} />
    </section>
  );
}
