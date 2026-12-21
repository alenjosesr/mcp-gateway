/** App detail: rules, keys, limits, and how to connect it. */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError, del, enc, get, patch, post, put } from "../api/client";
import type { AppDetail, NewKey, Rule } from "../api/types";
import { AddKeyDialog } from "../components/AddKeyDialog";
import { ConnectTabs } from "../components/ConnectTabs";
import { ContextBudgetPanel } from "../components/ContextBudget";
import { AppClients } from "../components/AppClients";
import { emptyGroups } from "../components/RuleGroups";
import { emptyRules, RulesEditor } from "../components/RulesEditor";
import { Table, Td, Th } from "../components/Table";
import { Traffic } from "../components/Traffic";
import { UnsavedHint, useUnsavedGuard } from "../components/Unsaved";
import { CopyButton, DangerZone, ErrorBox, Notice, PageHeader, RefreshError } from "../components/ui/feedback";
import { DeleteAppDialog } from "../components/DeleteApp";
import { Accordion, ConfirmDialog, Dialog, useToast } from "../components/ui/overlay";
import { Badge, Button, ButtonLink, Dot, Field, Input, LoadingRows, Panel, Switch } from "../components/ui/primitives";
import { ago, dateTime, until } from "../lib/format";
import { LIVE } from "../lib/live";
import { useCanEdit } from "../lib/role";
import { canDelete, fromFile, managedText, PrunedBadge, SourceBadge, switchState } from "../components/SourceBadge";

/** Rules in a stable order, so "changed?" ignores the order tools were ticked in. */
const norm = (rs: Rule[]) =>
  JSON.stringify(
    rs
      .map((r) => ({ server: r.server, tools: r.tools === "all-approved" ? r.tools : [...r.tools].sort(), groups: r.groups?.length ? [...r.groups].sort() : (r.groups ?? null) }))
      .sort((x, y) => JSON.stringify(x).localeCompare(JSON.stringify(y))),
  );

export function AppDetailPage() {
  const { name = "" } = useParams();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const app = useQuery({ queryKey: ["app", name], queryFn: () => get<AppDetail>(`/api/apps/${enc(name)}`), refetchInterval: LIVE });
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const [addingKey, setAddingKey] = useState(false);
  const [newKey, setNewKey] = useState<NewKey | null>(null);
  const [limits, setLimits] = useState<{ title: string; owner: string; calls_per_minute: number } | null>(null);

  useEffect(() => {
    if (app.data && rules === null) setRules(app.data.rules);
    if (app.data && limits === null) setLimits({ title: app.data.title, owner: app.data.owner, calls_per_minute: app.data.calls_per_minute });
  }, [app.data, rules, limits]);

  const loaded = app.data;
  const dirty = !!loaded && rules !== null && norm(rules) !== norm(loaded.rules);
  const limitsDirty =
    !!loaded && limits !== null && (limits.title !== loaded.title || limits.owner !== loaded.owner || limits.calls_per_minute !== loaded.calls_per_minute);
  const guard = useUnsavedGuard(dirty || limitsDirty);

  /** Everything else that shows this app's rules, keys or state. */
  const refreshOthers = () => {
    queryClient.invalidateQueries({ queryKey: ["apps"] });
    queryClient.invalidateQueries({ queryKey: ["tools"] });
    queryClient.invalidateQueries({ queryKey: ["overview"] });
  };
  // Returned, so a mutation that returns it stays busy until the page shows the change.
  const refresh = () => {
    refreshOthers();
    return Promise.all([queryClient.invalidateQueries({ queryKey: ["app", name] }), queryClient.invalidateQueries({ queryKey: ["budget", name] })]);
  };
  const saveRules = useMutation({
    mutationFn: () => put(`/api/apps/${enc(name)}/rules`, rules),
    onSuccess: async () => {
      // Wait for what the server stored (it sorts the tools) before the editor
      // resets to it; resetting first would reload the old rules and leave the
      // page "unsaved", so a second Save would undo this one.
      await Promise.all([queryClient.invalidateQueries({ queryKey: ["app", name] }), queryClient.invalidateQueries({ queryKey: ["budget", name] })]);
      setRules(null);
      refreshOthers();
      toast(`The rules of ${name} are saved. The app sees the change within seconds.`);
    },
  });
  const setState = useMutation({
    mutationFn: (state: "on" | "off") => patch(`/api/apps/${enc(name)}`, { state }),
    onSuccess: (_, s) => {
      toast(s === "on" ? `${name} is switched on.` : `${name} is switched off. Its calls are refused.`);
      return refresh();
    },
    onError: (e) => toast(`Switching ${name} didn't work: ${(e as ApiError).detail}`, "bad"),
  });
  const saveLimits = useMutation({
    mutationFn: () => patch(`/api/apps/${enc(name)}`, limits),
    onSuccess: () => {
      toast("Saved.");
      refresh();
    },
  });
  const addKey = useMutation({
    mutationFn: (body: { name: string; days: number }) => post<NewKey>(`/api/apps/${enc(name)}/keys`, body),
    onSuccess: (k) => {
      setAddingKey(false);
      setNewKey(k);
      refresh();
    },
  });
  const removeKey = useMutation({
    mutationFn: (id: string) => del(`/api/apps/${enc(name)}/keys/${enc(id)}`),
    onSuccess: () => {
      toast("The key is deleted. Apps using it get 401 within seconds.");
      setDeletingKey(null);
      refresh();
    },
  });
  const canEdit = useCanEdit();
  if (app.isPending) return <LoadingRows rows={6} />;
  if (app.isError && !app.data)
    return (
      <>
        <PageHeader title={name} />
        <ErrorBox error={app.error} what={`Loading ${name}`} onRetry={() => app.refetch()} />
        <ButtonLink to="/apps" variant="quiet" className="mt-4">
          All apps
        </ButtonLink>
      </>
    );
  const a = app.data;
  const managed = fromFile(a.source);
  const toggle = switchState(a.source, a.state);
  const deletable = canDelete(a.source, a.state);
  const empty = rules ? emptyRules(rules) : [];
  const noGroups = rules ? emptyGroups(rules) : [];
  const keyToDelete = a.keys.find((k) => k.id === deletingKey);

  return (
    <>
      <PageHeader
        title={<span className="font-mono tracking-[-0.02em]">{a.name}</span>}
        question={a.title !== a.name ? a.title : undefined}
        actions={
          <>
            <span className="mr-2 flex items-center gap-2 text-[13px] text-muted" title={toggle.why}>
              <Switch checked={a.state === "on"} onChange={(v) => setState.mutate(v ? "on" : "off")} label={`${a.name} switched on`} busy={setState.isPending} disabled={!toggle.canSwitch} edits />
              {a.state === "on" ? "On" : a.state === "pruned" ? "Pruned" : "Off"}
            </span>
            <ButtonLink variant="quiet" to={`/try?app=${enc(a.name)}`}>
              Try it
            </ButtonLink>
            {deletable.ok && (
              <Button variant="danger" onClick={() => setDeleting(true)} edits>
                Delete
              </Button>
            )}
          </>
        }
      >
        <div className="mt-3 flex items-center gap-2 text-[13px]">
          {a.connected ? (
            <Badge tone="ok">
              <Dot tone="ok" pulse /> Connected
            </Badge>
          ) : (
            <Badge tone="info">
              <Dot tone="info" breathe /> Not connected yet
            </Badge>
          )}
          <SourceBadge source={a.source} />
          {a.state === "pruned" && <PrunedBadge source={a.source} />}
        </div>
      </PageHeader>
      <RefreshError error={app.error} what={name} />

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="grid content-start gap-5">
          <Panel className="p-6">
            <h2 className="text-[20px]">What it may use</h2>
            {managed || !canEdit ? (
              <ReadOnlyRules rules={a.rules} note={managed ? `${managedText(a.source)} An app's rules are replaced as a whole by each apply.` : "Viewers see the rules; an admin changes them."} />
            ) : (
              <>
                <p className="mb-4 mt-1 text-muted">Saving replaces all rules of this app.</p>
                {rules && <RulesEditor rules={rules} onChange={setRules} />}
                <ErrorBox error={saveRules.error} what="Saving the rules" className="mt-4" />
                <div className="mt-4 flex flex-wrap items-center justify-end gap-3">
                  <UnsavedHint show={dirty} />
                  {empty.length > 0 && <span className="text-[13px] text-warn">Choose at least one tool of {empty.join(", ")}, or remove it.</span>}
                  {noGroups.length > 0 && <span className="text-[13px] text-warn">Name at least one group for {noGroups.join(", ")}, or untick "only for people in these groups".</span>}
                  {dirty && (
                    <Button variant="ghost" onClick={() => setRules(a.rules)}>
                      Undo changes
                    </Button>
                  )}
                  <Button onClick={() => saveRules.mutate()} edits busy={saveRules.isPending} disabled={!dirty || empty.length > 0 || noGroups.length > 0}>
                    Save rules
                  </Button>
                </div>
              </>
            )}
          </Panel>

          <ContextBudgetPanel app={a.name} rulesDirty={dirty} onRulesChanged={() => setRules(null)} managedBy={managed ? a.source : undefined} />

          <Panel className="p-6">
            <Traffic filter={{ app: a.name }} />
          </Panel>

          <AppClients app={a.name} clients={a.clients} issuer={a.oidc_issuer} onChange={refresh} />

          <Panel className="p-6">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-[20px]">Keys</h2>
              <Button
                variant="quiet"
                size="sm"
                onClick={() => {
                  addKey.reset();
                  setAddingKey(true);
                }}
                disabled={a.keys.length >= 2}
                edits
              >
                {a.keys.length === 0 ? "Add a key" : "Add a second key"}
              </Button>
            </div>
            <p className="mb-3 text-[13px] text-muted">An app can have two keys, so you can switch keys without a gap: add a new one, update the app, delete the old one.</p>
            {a.keys.length === 0 ? (
              <Notice tone="warn">This app has no key, so nothing can call as it. Add a key.</Notice>
            ) : (
              <Table label="Keys">
                <thead>
                  <tr>
                    <Th>Key</Th>
                    <Th>Expires</Th>
                    <Th>Last used</Th>
                    <Th>
                      <span className="visually-hidden">Actions</span>
                    </Th>
                  </tr>
                </thead>
                <tbody>
                  {a.keys.map((k) => (
                    <tr key={k.id}>
                      <Td primary>
                        <code className="font-mono text-[12.5px] text-ink">{k.prefix}…</code>
                        <div className="text-[12px] text-muted">{k.name}</div>
                      </Td>
                      <Td>
                        <span title={dateTime(k.expires_at)} className={k.expires_soon ? "text-warn" : "text-ink"}>
                          {until(k.expires_at)}
                        </span>
                        {k.expires_soon && <div className="text-[12px] text-warn">Add a new key soon.</div>}
                      </Td>
                      <Td className="text-muted">{ago(k.last_used_at)}</Td>
                      <Td actions className="text-right">
                        <Button variant="danger" size="sm" onClick={() => setDeletingKey(k.id)} edits>
                          Delete
                        </Button>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Panel>
        </div>

        <div className="grid content-start gap-5">
          <Panel className="p-5">
            <Accordion defaultOpen summary={<span className="font-display text-[17px] font-extrabold tracking-[-0.02em] text-ink">Limits and details</span>} bodyClassName="grid gap-3 pt-3">
              {limits && (
                <>
                  <Field label="Title">{(p) => <Input {...p} readOnly={managed || !canEdit} value={limits.title} onChange={(e) => setLimits({ ...limits, title: e.target.value })} />}</Field>
                  <Field label="Owner">{(p) => <Input {...p} readOnly={managed || !canEdit} value={limits.owner} onChange={(e) => setLimits({ ...limits, owner: e.target.value })} />}</Field>
                  <Field label="Calls per minute" help="Per gateway copy. Over it, the app is told to wait.">
                    {(p) => <Input {...p} readOnly={managed || !canEdit} type="number" min={1} max={100000} value={limits.calls_per_minute} onChange={(e) => setLimits({ ...limits, calls_per_minute: Number(e.target.value) })} />}
                  </Field>
                  {managed ? (
                    <p className="text-[13px] text-muted">{managedText(a.source)}</p>
                  ) : (
                    <>
                      <ErrorBox error={saveLimits.error} what="Saving" />
                      <div className="flex items-center justify-end gap-3">
                        <UnsavedHint show={limitsDirty} />
                        <Button size="sm" variant="quiet" onClick={() => saveLimits.mutate()} busy={saveLimits.isPending} disabled={!limitsDirty} edits>
                          Save
                        </Button>
                      </div>
                    </>
                  )}
                </>
              )}
            </Accordion>
          </Panel>
          <Panel className="p-5">
            <Accordion summary={<span className="font-display text-[17px] font-extrabold tracking-[-0.02em] text-ink">How to connect</span>} bodyClassName="pt-3">
              <p className="mb-2 text-[13px] text-muted">Replace &lt;your key&gt; with the key you copied when it was made.</p>
              <ConnectTabs connect={a.connect} servers={a.connect_servers} />
            </Accordion>
          </Panel>
        </div>
      </div>

      <AddKeyDialog open={addingKey} app={a.name} onClose={() => setAddingKey(false)} onCreate={(body) => addKey.mutate(body)} busy={addKey.isPending} error={addKey.error} />
      <Dialog open={!!newKey} onClose={() => setNewKey(null)} dismissible={false} title="The new key" wide footer={<Button onClick={() => setNewKey(null)}>I copied it</Button>}>
        {newKey && (
          <>
            <p className="text-muted">Copy it now. It is shown only this once. It expires on {dateTime(newKey.expires_at)}.</p>
            <div className="mt-3 flex items-center gap-2">
              <code className="min-w-0 flex-1 [overflow-wrap:anywhere] rounded-lg border border-accent bg-accent-soft px-3 py-2.5 font-mono text-[13px] text-ink">{newKey.key}</code>
              <CopyButton text={newKey.key} label="Copy key" />
            </div>
            <div className="mt-4">
              <ConnectTabs connect={newKey.connect} servers={newKey.connect_servers} appKey={newKey.key} />
            </div>
          </>
        )}
      </Dialog>
      <ConfirmDialog
        open={!!deletingKey}
        onClose={() => setDeletingKey(null)}
        onConfirm={() => deletingKey && removeKey.mutate(deletingKey)}
        busy={removeKey.isPending}
        title={`Delete the key ${keyToDelete?.prefix ?? ""}…?`}
        confirmLabel="Delete key"
      >
        <p>Anything that uses this key gets 401 within seconds.{keyToDelete?.last_used_at && <> It was last used {ago(keyToDelete.last_used_at)}.</>}</p>
        <ErrorBox error={removeKey.error} what="Deleting the key" className="mt-3" />
      </ConfirmDialog>
      {guard.dialog}
      <DangerZone
        title="Delete this app"
        text={`Deletes ${a.name} with its rules and keys. Anything using its keys gets 401 within seconds. This can't be undone.`}
        action="Delete this app…"
        onAction={() => setDeleting(true)}
        why={deletable.why}
      />
      <DeleteAppDialog
        app={a}
        open={deleting}
        onClose={() => setDeleting(false)}
        onDeleted={() => {
          queryClient.invalidateQueries({ queryKey: ["apps"] });
          guard.allowLeave(); // the app is gone; there is nothing left to save
          navigate("/apps");
        }}
      />
    </>
  );
}

/** The rules, shown and not edited: for an app whose files own them (ADR section 7), and for viewers. */
function ReadOnlyRules({ rules, note }: { rules: Rule[]; note: string }) {
  return (
    <>
      <p className="mb-4 mt-1 text-muted">{note}</p>
      {rules.length === 0 ? (
        <p className="text-[13px] text-faint">Nothing yet.</p>
      ) : (
        <ul className="grid gap-1.5 text-[13px]">
          {rules.map((r, i) => (
            <li key={i}>
              <code className="font-mono text-ink">{r.server}</code>
              <span className="text-muted">: {r.tools === "all-approved" ? "all approved tools" : r.tools.join(", ")}</span>
              {r.groups && r.groups.length > 0 && <span className="text-muted"> (only for people in {r.groups.join(", ")})</span>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
