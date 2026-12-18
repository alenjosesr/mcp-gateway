/** Approvals: what changed, word by word, and who gets it if I approve? (ADR section 12) */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { get, post } from "../api/client";
import type { Approval } from "../api/types";
import { ChangesData, Empty, ErrorBox, Notice, PageHeader } from "../components/ui/feedback";
import { Accordion, useToast } from "../components/ui/overlay";
import { Badge, Button, Checkbox, cx, Field, Input, LoadingRows, Panel } from "../components/ui/primitives";
import { diffJson, diffWords, revealHidden, sameJson, stableJson } from "../lib/diff";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";

export function ApprovalsPage() {
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: () => get<Approval[]>("/api/approvals"), refetchInterval: LIVE });
  const [server, setServer] = useState("");
  const servers = [...new Set((approvals.data ?? []).map((a) => a.server))].sort();
  const active = servers.includes(server) ? server : ""; // the chosen server may have nothing left
  const shown = (approvals.data ?? []).filter((a) => !active || a.server === active);
  return (
    <>
      <PageHeader title="Approvals" question="What changed, word by word, and who gets it if I approve?" />
      <ErrorBox error={approvals.error} what="Loading the approvals" onRetry={() => approvals.refetch()} className="mb-4" />
      {servers.length > 1 && (
        <div role="group" aria-label="Filter by server" className="mb-4 flex flex-wrap gap-1.5">
          {["", ...servers].map((s) => (
            <button
              key={s || "all"}
              type="button"
              aria-pressed={active === s}
              onClick={() => setServer(s)}
              className={cx("rounded-full border px-3 py-1 text-[13px]", active === s ? "border-accent bg-accent-soft text-ink" : "border-rule text-muted hover:text-ink")}
            >
              {s || "All servers"}
            </button>
          ))}
        </div>
      )}
      {approvals.isPending ? (
        <Panel>
          <LoadingRows />
        </Panel>
      ) : shown.length === 0 ? (
        <Panel>
          <Empty
            title="Nothing to review"
            text="New and changed tools wait here until someone reads them. Apps never see a definition nobody approved."
            action={{ label: "See all tools", to: "/tools" }}
          />
        </Panel>
      ) : (
        <ul className="stagger grid gap-4">
          {shown.map((a, i) => (
            <li key={a.id} style={{ ["--i" as string]: i }}>
              <ApprovalCard a={a} />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function ApprovalCard({ a }: { a: Approval }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [rename, setRename] = useState(a.exposed_name);
  const [confirmHidden, setConfirmHidden] = useState(false);
  const changed = a.previous !== null;
  const description = a.definition.description ?? "";
  const before = a.previous?.description ?? "";
  const inputsSame = changed && sameJson(a.previous?.inputSchema, a.definition.inputSchema);
  const hidden = a.hidden_characters.length > 0;
  const prefix = `${a.server}_`;
  const renameError =
    !rename.startsWith(prefix) || rename.length <= prefix.length
      ? `Keep the ${prefix} prefix, so apps can tell which server the tool comes from.`
      : !/^[A-Za-z0-9_-]+$/.test(rename)
        ? "Use letters, digits, _ and - only."
        : rename.length > 64
          ? "Use at most 64 characters."
          : rename === a.exposed_name && a.name_problem
            ? `${a.exposed_name} ${a.name_problem}. Choose another one.`
            : undefined;

  const done = (text: string) => {
    toast(text);
    queryClient.invalidateQueries({ queryKey: ["approvals"] });
    queryClient.invalidateQueries({ queryKey: ["overview"] });
    queryClient.invalidateQueries({ queryKey: ["tools"] });
  };
  const approve = useMutation({
    mutationFn: () =>
      post(`/api/approvals/${a.id}/approve`, {
        exposed_name: rename !== a.exposed_name ? rename : null,
        confirm_hidden_characters: confirmHidden,
      }),
    onSuccess: () => done(`${rename} is approved.${a.apps.length ? ` ${a.apps.join(", ")} can use it now.` : ""}`),
  });
  const reject = useMutation({
    mutationFn: () => post(`/api/approvals/${a.id}/reject`),
    onSuccess: () => done(`${a.exposed_name} stays hidden.`),
  });

  return (
    <Panel className="p-5" lift aria-label={`${a.exposed_name} ${changed ? "changed" : "is new"}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="flex flex-wrap items-center gap-2 font-sans text-[16px] font-semibold tracking-normal">
            <code className="font-mono text-[15px] text-ink">{a.exposed_name}</code>
            <span className="font-normal text-muted">{changed ? "changed" : "is new"}</span>
          </h2>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <Link to={`/servers/${a.server}`} className="text-[13px] text-muted hover:text-ink hover:underline">
              on {a.server}
            </Link>
            {a.may_change_data && <ChangesData />}
            {a.destructive && <Badge tone="bad" title="The server doesn't say otherwise, so treat it as able to delete or overwrite data">may delete data</Badge>}
            {hidden && <Badge tone="bad">{a.hidden_characters.length} hidden characters</Badge>}
            {a.proposed_by && (
              <Badge tone="info" title={`Proposed by ${a.proposed_by}. Approving it now changes nothing for apps until the server offers it.`}>
                proposed before a rollout
              </Badge>
            )}
          </div>
        </div>
        <span className="text-[13px] text-muted">first seen {ago(a.first_seen_at)}</span>
      </div>

      <div className="mt-4 grid gap-3">
        <Section label="Description">
          {changed ? <WordDiff before={before} after={description} /> : <p className="whitespace-pre-line text-ink">{revealHidden(description) || <span className="text-faint">No description.</span>}</p>}
        </Section>
        <Section label="Inputs">
          {changed && inputsSame ? (
            <span className="text-muted">no change</span>
          ) : changed ? (
            <span className="text-warn">changed, see below</span>
          ) : (
            <InputSummary schema={a.definition.inputSchema} />
          )}
        </Section>
        <Section label={changed ? "Hidden from" : "Will be given to"}>
          {a.apps.length ? (
            <span className="font-mono text-[13px] text-ink">{a.apps.join(", ")}</span>
          ) : (
            <span className="text-muted">no app yet. Apps get it only if a rule gives it to them.</span>
          )}
        </Section>
      </div>

      <Accordion
        className="mt-4 rounded-xl border border-rule px-3.5 py-2"
        summary={<span className="font-medium text-ink">{changed ? "Old and new side by side" : "Full definition"}</span>}
        bodyClassName="pb-3 pt-3"
      >
        {changed ? (
          <div className="grid gap-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <Pane title="Approved now">
                <pre className="whitespace-pre-wrap font-mono text-[12px] text-text">{revealHidden(stableJson(a.previous))}</pre>
              </Pane>
              <Pane title="New">
                <pre className="whitespace-pre-wrap font-mono text-[12px] text-text">{revealHidden(stableJson(a.definition))}</pre>
              </Pane>
            </div>
            <Pane title="Inputs: what changed">
              {inputsSame ? <p className="text-[13px] text-muted">No change.</p> : <JsonDiff before={a.previous?.inputSchema} after={a.definition.inputSchema} />}
            </Pane>
          </div>
        ) : (
          <pre className="whitespace-pre-wrap rounded-lg bg-[var(--row-hover)] p-3 font-mono text-[12px] text-text">{revealHidden(stableJson(a.definition))}</pre>
        )}
      </Accordion>

      {(a.refuses_old_inputs ?? []).length > 0 && (
        <div className="mt-4">
          <Notice tone="warn" title="Apps that still use the approved version may be refused">
            <p className="text-[13px]">Apps can keep the old tool list for a while after a rollout. This new version may refuse inputs the approved one accepted:</p>
            <ul className="mt-1.5 list-disc pl-5 text-[13px]">
              {a.refuses_old_inputs!.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </Notice>
        </div>
      )}

      {hidden && (
        <div className="mt-4 rounded-xl border border-[color-mix(in_srgb,var(--bad)_40%,transparent)] bg-bad-soft p-4">
          <p className="font-medium text-bad">Invisible characters</p>
          <p className="mt-1 text-[13px] text-ink">They can hide text from you that a model still reads. They're shown above as ⟦U+…⟧.</p>
          <ul className="mt-2 grid gap-1 font-mono text-[12.5px] text-ink">
            {a.hidden_characters.map((h, i) => (
              <li key={i}>
                {h.code} {h.name} <span className="text-muted">in {h.where || "the definition"}</span>
              </li>
            ))}
          </ul>
          <Checkbox className="mt-3" label="I looked at these characters and still want to approve" checked={confirmHidden} onChange={(e) => setConfirmHidden(e.target.checked)} />
        </div>
      )}

      {a.name_problem && (
        <div className="mt-4 max-w-[460px]">
          <Field label="Name apps will see" error={renameError} help="Letters, digits, _ and -, up to 64 characters.">
            {(p) => <Input {...p} mono value={rename} maxLength={64} onChange={(e) => setRename(e.target.value)} />}
          </Field>
        </div>
      )}

      <ErrorBox error={approve.error ?? reject.error} what={approve.error ? "Approving" : "Keeping it hidden"} className="mt-4" />
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="quiet" onClick={() => reject.mutate()} busy={reject.isPending} disabled={approve.isPending} edits>
          Keep hidden
        </Button>
        <Button onClick={() => approve.mutate()} edits busy={approve.isPending} disabled={reject.isPending || (hidden && !confirmHidden) || (!!a.name_problem && !!renameError)}>
          Approve
        </Button>
      </div>
    </Panel>
  );
}

function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-1 gap-x-3 gap-y-1 text-[14px] sm:grid-cols-[130px_minmax(0,1fr)] sm:gap-3">
      <span className="text-[13px] text-muted">{label}</span>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function Pane({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-rule p-3">
      <p className="mb-2 text-[12.5px] font-medium text-muted">{title}</p>
      {children}
    </div>
  );
}

export function WordDiff({ before, after }: { before: string; after: string }) {
  const parts = diffWords(revealHidden(before), revealHidden(after));
  if (before === after) return <p className="whitespace-pre-line text-ink">{revealHidden(after)} <span className="text-muted">(no change)</span></p>;
  return (
    <p className="whitespace-pre-line leading-relaxed text-ink">
      {parts.map((p, i) =>
        p.kind === "same" ? (
          <span key={i}>{p.text}</span>
        ) : p.kind === "add" ? (
          <ins key={i} className="rounded-sm bg-ok-soft px-0.5 text-ok no-underline outline outline-1 outline-[color-mix(in_srgb,var(--ok)_35%,transparent)]">
            <span className="visually-hidden">added: </span>
            {p.text}
          </ins>
        ) : (
          <del key={i} className="rounded-sm bg-bad-soft px-0.5 text-bad">
            <span className="visually-hidden">removed: </span>
            {p.text}
          </del>
        ),
      )}
    </p>
  );
}

function JsonDiff({ before, after }: { before: unknown; after: unknown }) {
  const lines = diffJson(before, after);
  return (
    <pre className="overflow-x-auto font-mono text-[12px] leading-relaxed">
      {lines.map((l, i) => (
        <div key={i} className={cx(l.kind === "add" && "bg-ok-soft text-ok", l.kind === "del" && "bg-bad-soft text-bad", l.kind === "same" && "text-muted")}>
          <span aria-hidden="true">{l.kind === "add" ? "+ " : l.kind === "del" ? "- " : "  "}</span>
          <span className="visually-hidden">{l.kind === "add" ? "added " : l.kind === "del" ? "removed " : ""}</span>
          {l.line}
        </div>
      ))}
    </pre>
  );
}

function InputSummary({ schema }: { schema: unknown }) {
  const s = schema as { properties?: Record<string, { type?: string; description?: string }>; required?: string[] } | undefined;
  const props = Object.entries(s?.properties ?? {});
  if (!props.length) return <span className="text-muted">none</span>;
  return (
    <ul className="grid gap-0.5">
      {props.map(([k, v]) => (
        <li key={k} className="text-[13px]">
          <code className="font-mono text-ink">{k}</code>
          <span className="text-muted">
            {" "}
            {v.type ?? "any"}
            {s?.required?.includes(k) ? ", required" : ""}
            {v.description ? ` · ${v.description}` : ""}
          </span>
        </li>
      ))}
    </ul>
  );
}
