/**
 * Settings › Admin keys: keys for pipelines that run `mcpgw apply`, `propose`
 * and `export` (ADR sections 7 and 10).
 *
 * A key belongs to one source (the `source:` of its files), may do only what
 * its permissions say, and expires. Like an app key it is shown once and only
 * a hash is stored. It works on the pipeline endpoints only: never on `/mcp`,
 * never on the rest of the admin API.
 */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { del, enc, get, post } from "../api/client";
import type { AdminKey, AdminKeyIn, AdminPermission, NewAdminKey } from "../api/types";
import { KEY_DAYS } from "./AddKeyDialog";
import { Table, Td, Th } from "./Table";
import { CodeBlock, CopyButton, Empty, ErrorBox, SectionTitle } from "./ui/feedback";
import { ConfirmDialog, Dialog, useToast } from "./ui/overlay";
import { Badge, Button, Checkbox, cx, Field, Input, LoadingRows, Panel } from "./ui/primitives";
import { ago, dateTime, until } from "../lib/format";

const KEY = ["admin-keys"];
const PERMISSIONS: { value: AdminPermission; label: string; help: string }[] = [
  { value: "plan", label: "plan", help: "Only show what apply would change (--dry-run). For pull-request pipelines, which run code nobody reviewed yet." },
  { value: "apply", label: "apply", help: "Change this source's servers, sign-ins, apps and rules from its files. Keep this key for the main branch only." },
  { value: "propose", label: "propose", help: "Put a test address's tool definitions up for review before a rollout." },
];
const SOURCE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

export function AdminKeys() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const keys = useQuery({ queryKey: KEY, queryFn: () => get<AdminKey[]>("/api/admin-keys") });
  const [adding, setAdding] = useState(false);
  const [created, setCreated] = useState<NewAdminKey | null>(null);
  const [revoking, setRevoking] = useState<AdminKey | null>(null);
  const add = useMutation({
    mutationFn: (body: AdminKeyIn) => post<NewAdminKey>("/api/admin-keys", body),
    onSuccess: (k) => {
      setAdding(false);
      setCreated(k);
      queryClient.invalidateQueries({ queryKey: KEY });
    },
  });
  const revoke = useMutation({
    mutationFn: (k: AdminKey) => del(`/api/admin-keys/${enc(k.id)}`),
    onSuccess: (_, k) => {
      toast(`${k.name} is revoked. Its next request is refused.`);
      setRevoking(null);
      queryClient.invalidateQueries({ queryKey: KEY });
    },
  });
  const rows = keys.data ?? [];

  return (
    <Panel className="p-6" aria-labelledby="admin-keys-title">
      <SectionTitle
        id="admin-keys-title"
        aside={
          rows.length > 0 && (
            <Button size="sm" onClick={() => (add.reset(), setAdding(true))} edits>
              Make an admin key
            </Button>
          )
        }
      >
        Admin keys
      </SectionTitle>
      <p className="mb-4 max-w-[75ch] text-[13px] text-muted">
        For pipelines that keep servers, sign-ins, apps and rules in Git and run <code>mcpgw apply</code>. Each key belongs to one source and changes only that source's entries. It never works on <code>/mcp</code> or on the rest of the admin API.
      </p>
      <ErrorBox error={keys.error} what="Loading the admin keys" onRetry={() => keys.refetch()} className="mb-4" />
      {keys.isPending ? (
        <LoadingRows rows={2} />
      ) : rows.length === 0 && !keys.isError ? (
        <Empty
          title="No admin keys"
          text="Make one for each team's pipeline, with the source name its files use."
          action={{ label: "Make an admin key", onClick: () => (add.reset(), setAdding(true)), edits: true }}
        />
      ) : (
        <Table label="Admin keys">
          <thead>
            <tr>
              <Th>Key</Th>
              <Th>Source</Th>
              <Th>May</Th>
              <Th>Expires</Th>
              <Th>Last used</Th>
              <Th>
                <span className="visually-hidden">Actions</span>
              </Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((k) => (
              <tr key={k.id}>
                <Td primary>
                  <span className="text-ink">{k.name}</span>
                  <div className="font-mono text-[12px] text-muted">{k.prefix}…</div>
                </Td>
                <Td>
                  <code className="font-mono text-[12.5px] text-ink">{k.source}</code>
                  {k.servers.length > 0 && <div className="text-[12px] text-muted">rules may also name {k.servers.join(", ")}</div>}
                </Td>
                <Td>
                  <div className="flex flex-wrap gap-1">
                    {k.permissions.map((p) => (
                      <Badge key={p}>{p}</Badge>
                    ))}
                  </div>
                </Td>
                <Td>
                  {k.expired ? (
                    <Badge tone="bad">expired</Badge>
                  ) : (
                    <span title={dateTime(k.expires_at)} className={k.expires_soon ? "text-warn" : "text-ink"}>
                      {until(k.expires_at)}
                    </span>
                  )}
                </Td>
                <Td className="text-muted">{ago(k.last_used_at)}</Td>
                <Td actions className="text-right">
                  <Button variant="danger" size="sm" onClick={() => (revoke.reset(), setRevoking(k))} edits>
                    Revoke
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}

      <Dialog open={adding} onClose={() => setAdding(false)} title="Make an admin key" dismissible={!add.isPending}>
        {adding && <AdminKeyForm onCancel={() => setAdding(false)} onCreate={(body) => add.mutate(body)} busy={add.isPending} error={add.error} />}
      </Dialog>
      <Dialog open={!!created} onClose={() => setCreated(null)} dismissible={false} title={`The admin key for ${created?.source ?? ""}`} wide footer={<Button onClick={() => setCreated(null)}>I copied it</Button>}>
        {created && <Reveal created={created} />}
      </Dialog>
      <ConfirmDialog open={!!revoking} onClose={() => setRevoking(null)} onConfirm={() => revoking && revoke.mutate(revoking)} busy={revoke.isPending} title={`Revoke ${revoking?.name ?? ""}?`} confirmLabel="Revoke key">
        <p>Pipelines that use it are refused from their next request. Entries it applied stay as they are.</p>
        <ErrorBox error={revoke.error} what="Revoking the key" className="mt-3" />
      </ConfirmDialog>
    </Panel>
  );
}

function AdminKeyForm({ onCancel, onCreate, busy, error }: { onCancel: () => void; onCreate: (body: AdminKeyIn) => void; busy: boolean; error: unknown }) {
  const [name, setName] = useState("");
  const [source, setSource] = useState("");
  const [permissions, setPermissions] = useState<AdminPermission[]>(["apply"]);
  const [days, setDays] = useState(90);
  const [servers, setServers] = useState("");
  const sourceError = source && (!SOURCE.test(source) || source === "ui") ? "Lowercase letters, digits and single '-', and not 'ui'." : undefined;
  const ready = name.trim() && source && !sourceError && permissions.length > 0;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    const extra = servers
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    onCreate({ name: name.trim(), source, permissions, days, servers: extra });
  };
  const toggle = (p: AdminPermission, on: boolean) => setPermissions(on ? [...permissions, p] : permissions.filter((x) => x !== p));
  return (
    <form onSubmit={submit} className="grid gap-4">
      <Field label="Name" help="Where it is used, for example the repository and its pipeline.">
        {(p) => <Input {...p} value={name} maxLength={100} placeholder="support-platform CI" onChange={(e) => setName(e.target.value)} />}
      </Field>
      <Field label="Source" error={sourceError} help="The source: name in the files. The key changes only this source's entries, and reads only its secrets.">
        {(p) => <Input {...p} mono value={source} maxLength={40} placeholder="support-platform" onChange={(e) => setSource(e.target.value.trim())} />}
      </Field>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-[13px] font-medium text-ink">May</legend>
        {PERMISSIONS.map((p) => (
          <Checkbox key={p.value} label={p.label} help={p.help} checked={permissions.includes(p.value)} onChange={(e) => toggle(p.value, e.target.checked)} />
        ))}
      </fieldset>
      <Field label="Other servers its rules may name" help="Optional, comma separated. Without this, a team's rules may name only its own servers.">
        {(p) => <Input {...p} mono value={servers} placeholder="docs, search" onChange={(e) => setServers(e.target.value)} />}
      </Field>
      <fieldset className="grid gap-1.5">
        <legend className="mb-1.5 text-[13px] font-medium text-ink">Expires after</legend>
        <div className="flex flex-wrap gap-2">
          {KEY_DAYS.map((d) => (
            <label
              key={d}
              className={cx(
                "flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13px] has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--focus)]",
                days === d ? "border-accent bg-accent-soft text-ink" : "border-rule text-muted hover:text-ink",
              )}
            >
              <input type="radio" name="admin-key-days" value={d} checked={days === d} onChange={() => setDays(d)} className="accent-[var(--accent)]" />
              {d} days
            </label>
          ))}
        </div>
      </fieldset>
      <ErrorBox error={error} what="Making the key" />
      <div className="flex flex-wrap justify-end gap-2 pt-2">
        <Button variant="quiet" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button type="submit" busy={busy} disabled={!ready}>
          Make key
        </Button>
      </div>
    </form>
  );
}

function Reveal({ created }: { created: NewAdminKey }) {
  const snippet = `MCPGW_URL=${window.location.origin} MCPGW_ADMIN_KEY=<the key> \\\n  mcpgw apply -f config/ --dry-run`;
  return (
    <div className="grid gap-4">
      <p className="text-muted">Copy it now and store it as a secret of the pipeline. It is shown only this once. It expires on {dateTime(created.expires_at)}.</p>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 [overflow-wrap:anywhere] rounded-lg border border-accent bg-accent-soft px-3 py-2.5 font-mono text-[13px] text-ink" aria-label="The new admin key">
          {created.key}
        </code>
        <CopyButton text={created.key} label="Copy key" />
      </div>
      <CodeBlock code={snippet} label="Try it" />
    </div>
  );
}
