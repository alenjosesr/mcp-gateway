/** Server detail: connection, tools, sign-in state with time to expiry, and the apps that use it. */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, enc, get, patch, post } from "../api/client";
import type { ChangeRow, ServerDetail, SignInRow, SignInTypes, TestOut } from "../api/types";
import { SecretInput } from "../components/SignInForm";
import { Table, Td, Th } from "../components/Table";
import { Traffic } from "../components/Traffic";
import { UnsavedHint, useUnsavedGuard } from "../components/Unsaved";
import { ChangesData, DangerZone, Empty, ErrorBox, Notice, OneLine, PageHeader, RefreshError, ServerStatus, StepList, ToolState } from "../components/ui/feedback";
import { DeleteServerDialog } from "../components/DeleteServer";
import { Accordion, ConfirmDialog, Dialog, useToast } from "../components/ui/overlay";
import { Badge, Button, ButtonLink, Checkbox, Field, Input, LoadingRows, Panel, Select, Switch } from "../components/ui/primitives";
import { ago, dateTime, hostOf, until } from "../lib/format";
import { LIVE, useNow } from "../lib/live";
import { useCanEdit, VIEWER_HINT } from "../lib/role";
import { TYPE_LABELS } from "../lib/schemaForm";
import { canDelete, fromFile as isFromFile, PrunedBadge, SourceBadge, switchState } from "../components/SourceBadge";

export function ServerDetailPage() {
  const { name = "" } = useParams();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const now = useNow();
  const canEdit = useCanEdit();
  const server = useQuery({ queryKey: ["server", name], queryFn: () => get<ServerDetail>(`/api/servers/${enc(name)}`), refetchInterval: LIVE });
  const [testResult, setTestResult] = useState<TestOut | null>(null);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Returned, so a mutation that returns it stays busy until the page shows the change.
  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["server", name] }),
      queryClient.invalidateQueries({ queryKey: ["servers"] }),
      queryClient.invalidateQueries({ queryKey: ["overview"] }),
    ]);
  const test = useMutation({
    mutationFn: () => post<TestOut>(`/api/servers/${enc(name)}/test`),
    onSuccess: (r) => setTestResult(r),
    onSettled: refresh,
  });
  const setState = useMutation({
    mutationFn: (state: "on" | "off") => patch(`/api/servers/${enc(name)}`, { state }),
    onSuccess: (_, state) => {
      toast(state === "on" ? `${name} is switched on.` : `${name} is switched off. Apps can't call it.`);
      return refresh();
    },
    onError: (e) => toast(`Switching ${name} didn't work: ${(e as ApiError).detail ?? e}`, "bad"),
  });
  // Files can't choose "accept" (a team would approve its own tools), so an admin chooses it here.
  const setOnChange = useMutation({
    mutationFn: (on_change: "review" | "accept") => patch(`/api/servers/${enc(name)}`, { on_change }),
    onSuccess: (_, v) => {
      toast(v === "accept" ? `New tools of ${name} are approved automatically.` : `New tools of ${name} wait for review.`);
      refresh();
    },
    onError: (e) => toast(`Changing ${name} didn't work: ${(e as ApiError).detail ?? e}`, "bad"),
  });
  const confirm = useMutation({
    mutationFn: () => post(`/api/servers/${enc(name)}/confirm-address`),
    onSuccess: () => {
      toast("Address confirmed. The sign-in may now send its token there.");
      refresh();
    },
  });
  if (server.isPending) return <LoadingRows rows={6} />;
  // Only a first load that failed replaces the page; a failed refresh keeps it, and any open dialog.
  if (server.isError && !server.data)
    return (
      <>
        <PageHeader title={name} />
        <ErrorBox error={server.error} what={`Loading ${name}`} who={server.error instanceof ApiError && server.error.status === 404 ? "It may have been deleted. Go back to the server list." : undefined} onRetry={() => server.refetch()} />
        <ButtonLink to="/servers" variant="quiet" className="mt-4">
          All servers
        </ButtonLink>
      </>
    );
  const s = server.data;
  const fromFile = isFromFile(s.source);
  const toggle = switchState(s.source, s.state);
  const deletable = canDelete(s.source, s.state);
  const needsConfirm = s.problem?.includes("admin must confirm");

  return (
    <>
      <PageHeader
        title={<span className="font-mono tracking-[-0.02em]">{s.name}</span>}
        question={s.title !== s.name ? s.title : s.description || undefined}
        actions={
          <>
            {s.state === "draft" ? (
              <ButtonLink to={`/servers/new?continue=${enc(name)}`} edits>
                Continue setup
              </ButtonLink>
            ) : (
              <span className="mr-2 flex items-center gap-2 text-[13px] text-muted" title={toggle.why}>
                <Switch checked={s.state === "on"} onChange={(v) => setState.mutate(v ? "on" : "off")} label={`${name} switched on`} busy={setState.isPending} disabled={!toggle.canSwitch} edits />
                {s.state === "on" ? "On" : s.state === "pruned" ? "Pruned" : "Off"}
              </span>
            )}
            <Button variant="quiet" onClick={() => test.mutate()} busy={test.isPending} edits>
              Test
            </Button>
            {!fromFile && (
              <Button variant="quiet" onClick={() => setEditing(true)} edits>
                Edit
              </Button>
            )}
            {deletable.ok && (
              <Button variant="danger" onClick={() => setDeleting(true)} edits>
                Delete
              </Button>
            )}
          </>
        }
      >
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <ServerStatus status={s.status} state={s.state} />
          {s.on_change === "accept" && <Badge tone="warn">tool changes approved automatically</Badge>}
          <SourceBadge source={s.source} />
          {s.state === "pruned" && <PrunedBadge source={s.source} />}
          <span className="text-[13px] text-muted">
            Checked {ago(s.last_check_at, now)}
            {s.last_ok_at && s.status !== "up" && <> · last worked {ago(s.last_ok_at, now)}</>}
          </span>
        </div>
      </PageHeader>
      <RefreshError error={server.error} what={name} />

      {s.problem && (
        <div className="mb-5">
          <Notice tone="warn" title="This server is blocked">
            <p>{s.problem}</p>
            {needsConfirm && (
              <div className="mt-2.5 flex items-center gap-3">
                <Button size="sm" onClick={() => confirm.mutate()} busy={confirm.isPending} edits>
                  Confirm address
                </Button>
                <span className="text-[13px] text-muted">
                  Lets the sign-in send its token to <code>{s.url}</code>.
                </span>
              </div>
            )}
            {!needsConfirm && s.problem.includes("secret again") && (
              <p className="mt-1 text-[13px] text-muted">Use Edit and enter the secret with the address, or edit the sign-in.</p>
            )}
            <ErrorBox error={confirm.error} what="Confirming the address" className="mt-3" />
          </Notice>
        </div>
      )}
      {s.last_error && s.status !== "up" && (
        <div className="mb-5">
          <Notice tone="warn" title="Last error">
            <p className="font-mono text-[12.5px]">{s.last_error}</p>
            {s.owner && <p className="mt-1 text-[13px] text-muted">If the server itself is failing, its owner {s.owner} can fix it.</p>}
          </Notice>
        </div>
      )}

      {(testResult || test.isPending || test.error) && (
        <Panel className="mb-5 p-5" strong>
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-[18px]">Test result</h2>
            <Button variant="ghost" size="sm" onClick={() => (setTestResult(null), test.reset())} disabled={test.isPending}>
              Close
            </Button>
          </div>
          <ErrorBox error={test.error} what="Running the test" />
          {test.isPending && <p className="text-muted">Testing…</p>}
          {testResult && !test.isPending && (
            <>
              <StepList steps={testResult.steps} />
              {testResult.warnings.map((w) => (
                <p key={w} className="mt-3 text-[13px] text-warn">
                  {w}
                </p>
              ))}
            </>
          )}
        </Panel>
      )}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="grid content-start gap-5">
          <Panel className="p-5">
            <Accordion heading="h2" region defaultOpen summary={<Heading title="Tools" sub={`${s.tools_approved} approved, ${s.tools_pending} to review`} />} bodyClassName="pt-3">
              {s.tools.length === 0 ? (
                <Empty title="No tools yet" text="Tools appear after a successful test. Press Test to check the server now." action={{ label: "Test now", onClick: () => test.mutate() , edits: true }} />
              ) : (
                <Table label={`Tools of ${s.name}`}>
                  <thead>
                    <tr>
                      <Th>Tool</Th>
                      <Th>State</Th>
                      <Th cardLabel="">Description</Th>
                    </tr>
                  </thead>
                  <tbody className="stagger">
                    {s.tools.map((t, i) => (
                      <tr key={t.id} style={{ ["--i" as string]: i }}>
                        <Td primary>
                          <code className="font-mono text-[12.5px] text-ink">{t.exposed_name}</code>
                          <div className="mt-1 flex flex-wrap gap-1">
                            {t.may_change_data && <ChangesData />}
                            {t.destructive && <Badge tone="bad" title="The server doesn't say otherwise, so treat it as able to delete or overwrite data">may delete data</Badge>}
                            {!t.offered && t.state === "approved" && <Badge tone="neutral" title="The server doesn't offer this definition right now">not offered</Badge>}
                          </div>
                        </Td>
                        <Td>
                          <ToolState state={t.state} />
                          {t.decided_by && <div className="mt-1 text-[12px] text-faint">by {t.decided_by}, {ago(t.decided_at, now)}</div>}
                        </Td>
                        <Td className="max-w-[420px] text-[13px] text-muted">
                          <span className="line-clamp-3">{t.description}</span>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
              )}
              {s.tools_pending > 0 && (
                <ButtonLink to="/approvals" size="sm" className="mt-3">
                  Review {s.tools_pending} tool{s.tools_pending > 1 ? "s" : ""}
                </ButtonLink>
              )}
            </Accordion>
          </Panel>

          <Panel className="p-5">
            <Traffic filter={{ server: s.name }} />
          </Panel>

          <Panel className="p-5">
            <Accordion heading="h2" region defaultOpen summary={<Heading title="Apps that use it" sub={`${s.apps.length}`} />} bodyClassName="pt-3">
              {s.apps.length === 0 ? (
                <Empty title="No app uses this server" text="Create an app and give it some of this server's tools." action={{ label: "Create an app", to: `/apps/new?server=${enc(s.name)}` , edits: true }} />
              ) : (
                <ul className="divide-y divide-rule">
                  {s.apps.map((a) => (
                    <li key={a.name} className="flex flex-wrap items-baseline justify-between gap-2 py-2">
                      <Link to={`/apps/${enc(a.name)}`} className="font-mono text-ink hover:text-accent-ink hover:underline">
                        {a.name}
                      </Link>
                      <span className="font-mono text-[12.5px] text-muted">{a.tools === "all-approved" ? "all approved tools" : a.tools.join(", ")}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Accordion>
          </Panel>

          <Panel className="p-5">
            <History name={s.name} />
          </Panel>
        </div>

        <div className="grid content-start gap-5">
          <Panel className="p-5">
            <Accordion heading="h2" region defaultOpen summary={<Heading title="Connection" />} bodyClassName="pt-3">
              <dl className="grid gap-3 text-[13px]">
                <Item label="Address" stacked>
                  <OneLine value={s.url} copyLabel="Copy address" />
                </Item>
                <Item label="Protocol">{s.protocol ?? "not known yet"}</Item>
                <Item label="Server version">{s.server_version ?? "not known yet"}</Item>
                <Item label="Time limit">{s.timeout_s} s per call</Item>
                <Item label="Calls in progress">at most {s.max_in_flight}</Item>
                <Item label="Owner">{s.owner || "–"}</Item>
                {fromFile && (
                  <Item label="Tool changes">
                    <Select
                      aria-label="When a tool changes"
                      value={s.on_change}
                      disabled={!canEdit || setOnChange.isPending}
                      title={canEdit ? "Files can't choose automatic approval; only an admin can, here." : VIEWER_HINT}
                      onChange={(e) => setOnChange.mutate(e.target.value as "review" | "accept")}
                    >
                      <option value="review">Wait for review</option>
                      <option value="accept">Approve automatically (test servers only)</option>
                    </Select>
                  </Item>
                )}
              </dl>
            </Accordion>
          </Panel>
          <Panel className="p-5">
            <Accordion heading="h2" region defaultOpen summary={<Heading title="Sign-in" />} bodyClassName="pt-3">
              {s.sign_in ? (
                <dl className="grid gap-3 text-[13px]">
                  <Item label="Sign-in">
                    <Link to="/sign-ins" className="font-mono text-ink hover:text-accent-ink hover:underline">
                      {s.sign_in.name}
                    </Link>
                  </Item>
                  <Item label="Type">{TYPE_LABELS[s.sign_in.type]?.label ?? s.sign_in.type}</Item>
                  {s.token && (
                    <>
                      <Item label="Token">
                        {s.token.expires_at ? (
                          <span className={new Date(s.token.expires_at).getTime() < now ? "text-bad" : "text-ink"}>
                            expires {until(s.token.expires_at, now)}
                          </span>
                        ) : (
                          "none yet"
                        )}
                      </Item>
                      {s.token.failures > 0 && (
                        <Item label="Failures">
                          <span className="text-bad">{s.token.failures} in a row</span>
                        </Item>
                      )}
                      {s.token.last_error && (
                        <Item label="Last error">
                          <span className="text-bad">{s.token.last_error}</span>
                        </Item>
                      )}
                      {s.token.next_attempt_at && <Item label="Next try">{until(s.token.next_attempt_at, now)}</Item>}
                    </>
                  )}
                  {!s.token && s.sign_in.type === "service_token" && <Item label="Token">fetched on the first call or check</Item>}
                </dl>
              ) : (
                <p className="text-[13px] text-warn">No sign-in: anyone who can reach this address can call it.</p>
              )}
            </Accordion>
          </Panel>
        </div>
      </div>

      {editing && <EditDialog server={s} onClose={() => setEditing(false)} onSaved={refresh} />}
      <DangerZone
        title={s.state === "draft" ? "Discard this draft" : "Delete this server"}
        text={
          s.state === "draft"
            ? "Its setup isn't finished and no app uses it. Discarding it deletes its address and settings."
            : `Deletes ${s.name} with its rules and approvals. Apps that use it lose its tools at once. This can't be undone.`
        }
        action={s.state === "draft" ? "Discard draft…" : "Delete this server…"}
        onAction={() => setDeleting(true)}
        why={deletable.why}
      />
      <DeleteServerDialog
        server={s}
        open={deleting}
        onClose={() => setDeleting(false)}
        onDeleted={() => {
          queryClient.invalidateQueries({ queryKey: ["servers"] });
          navigate("/servers");
        }}
      />
    </>
  );
}

function Heading({ title, sub }: { title: string; sub?: string }) {
  return (
    <span className="flex items-baseline gap-2">
      <span className="font-display text-[17px] font-extrabold tracking-[-0.02em] text-ink">{title}</span>
      {sub && <span className="text-[13px] text-muted">{sub}</span>}
    </span>
  );
}

/** `stacked`: the label sits above the value, so a long address gets the full width. */
function Item({ label, children, stacked }: { label: string; children: React.ReactNode; stacked?: boolean }) {
  return (
    <div className={stacked ? "grid gap-1" : "grid grid-cols-[120px_minmax(0,1fr)] gap-2"}>
      <dt className="text-muted">{label}</dt>
      <dd className="text-ink">{children}</dd>
    </div>
  );
}

function History({ name }: { name: string }) {
  // This server's changes only, filtered by the gateway, and only while the panel is open.
  const [open, setOpen] = useState(false);
  const changes = useQuery({
    queryKey: ["changes", name],
    queryFn: () => get<ChangeRow[]>(`/api/activity/changes?server=${enc(name)}&limit=200`),
    enabled: open,
  });
  const mine = changes.data ?? [];
  return (
    <Accordion heading="h2" open={open} onToggle={setOpen} summary={<Heading title="History" sub={changes.data ? `${mine.length} changes` : undefined} />} bodyClassName="pt-3">
      <ErrorBox error={changes.error} what="Loading the history" />
      {changes.isPending ? (
        open && <LoadingRows rows={2} />
      ) : mine.length === 0 ? (
        <p className="text-[13px] text-muted">No changes recorded.</p>
      ) : (
        <ol className="grid gap-2 text-[13px]">
          {mine.slice(0, 30).map((c) => (
            <li key={`${c.ts}|${c.action}|${c.name}`} className="grid grid-cols-1 gap-x-3 sm:grid-cols-[150px_minmax(0,1fr)]">
              <span className="text-muted">{dateTime(c.ts)}</span>
              <span>
                <span className="text-ink">{c.actor}</span> <span className="text-muted">{c.action}</span> <code className="font-mono text-ink">{c.name}</code>
              </span>
            </li>
          ))}
        </ol>
      )}
    </Accordion>
  );
}

function EditDialog({ server, onClose, onSaved }: { server: ServerDetail; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const types = useQuery({ queryKey: ["sign-in-types"], queryFn: () => get<SignInTypes>("/api/sign-ins/types"), staleTime: Infinity });
  const signIns = useQuery({ queryKey: ["sign-ins"], queryFn: () => get<SignInRow[]>("/api/sign-ins"), enabled: !!server.sign_in });
  const [initial] = useState(() => ({
    title: server.title,
    description: server.description,
    owner: server.owner,
    url: server.url ?? "",
    timeout_s: server.timeout_s,
    max_in_flight: server.max_in_flight,
    hide_errors: server.hide_errors,
    on_change: server.on_change,
  }));
  const [v, setV] = useState(initial);
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [allowHttp, setAllowHttp] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const dirty = JSON.stringify(v) !== JSON.stringify(initial) || Object.values(secrets).some(Boolean) || allowHttp;
  const guard = useUnsavedGuard(dirty);
  // Esc or a click beside the dialog asks first when there are edits; Cancel discards.
  const requestClose = () => (dirty ? setDiscarding(true) : onClose());
  const urlChanged = v.url.trim() !== (server.url ?? "");
  const row = signIns.data?.find((s) => s.name === server.sign_in?.name);
  const headerSecrets = ((row?.settings.extra_headers as { name: string; secret: boolean }[] | undefined) ?? []).filter((h) => h.secret).map((h) => `header:${h.name}`);
  const secretNames = server.sign_in && types.data ? [...(server.sign_in.type === "service_token" ? [] : types.data[server.sign_in.type].secrets), ...headerSecrets] : [];
  const needsSecret = urlChanged && secretNames.length > 0;
  // A fetched token goes to a new address only after the admin confirms it (ADR section 8).
  const needsConfirm = server.sign_in?.type === "service_token" && headerSecrets.length === 0;
  const newHost = hostOf(v.url.trim());
  const urlError = urlChanged && !(/^https?:\/\//.test(v.url.trim()) && newHost) ? "Enter a full address such as https://tickets.example.com/mcp" : undefined;
  const newIsHttp = urlChanged && v.url.trim().startsWith("http://");

  const save = useMutation({
    mutationFn: async () => {
      // PATCH /api/servers can't allow plain HTTP for a new host, so allow the host first.
      if (newIsHttp && allowHttp) await post("/api/settings/hosts", { host: newHost, kind: "internal", allow_http: true });
      return patch(`/api/servers/${enc(server.name)}`, {
        ...v,
        // Sent only when changed: automatic approval was chosen for the old address,
        // and the gateway switches it off with a new one unless it is chosen again.
        on_change: v.on_change !== initial.on_change ? v.on_change : undefined,
        url: urlChanged ? v.url.trim() : undefined,
        timeout_s: Number(v.timeout_s),
        max_in_flight: Number(v.max_in_flight),
        secrets: needsSecret ? secrets : undefined,
      });
    },
    onSuccess: () => {
      guard.allowLeave();
      toast(urlChanged && needsConfirm ? `${server.name} is saved. Confirm the new address so the sign-in may send its token there.` : `${server.name} is saved.`);
      onSaved();
      onClose();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  // The confirmations are siblings, not children, of the edit dialog: React passes a
  // nested <dialog>'s close and cancel events up to its parent's handlers.
  return (
    <>
      <Dialog open onClose={requestClose} title={`Edit ${server.name}`} wide>
        <form onSubmit={submit} className="grid gap-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Title">{(p) => <Input {...p} value={v.title} onChange={(e) => setV({ ...v, title: e.target.value })} />}</Field>
            <Field label="Owner">{(p) => <Input {...p} value={v.owner} onChange={(e) => setV({ ...v, owner: e.target.value })} />}</Field>
          </div>
          <Field label="Description" optional>
            {(p) => <Input {...p} value={v.description} onChange={(e) => setV({ ...v, description: e.target.value })} />}
          </Field>
          <Field label="Address" error={urlError} help={urlChanged && needsConfirm ? "After saving, confirm the new address on this page. Until then the sign-in sends no token there." : undefined}>
            {(p) => <Input {...p} mono value={v.url} onChange={(e) => setV({ ...v, url: e.target.value })} />}
          </Field>
          {newIsHttp && !urlError && (
            <Checkbox
              label={`Allow plain HTTP for ${newHost}`}
              help="The connection isn't encrypted. Fine on a laptop or inside one cluster."
              checked={allowHttp}
              onChange={(e) => setAllowHttp(e.target.checked)}
            />
          )}
          {needsSecret && (
            <Notice tone="warn" title="Enter the secret again">
              This sign-in sends its secret to the server as it is, so a new address needs it again. It must match the stored one.
              <div className="mt-3 grid gap-3">
                {secretNames.map((k) => (
                  <SecretInput key={k} name={k} value={secrets[k] ?? ""} onChange={(val) => setSecrets({ ...secrets, [k]: val })} />
                ))}
              </div>
            </Notice>
          )}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Time limit per call (seconds)">
              {(p) => <Input {...p} type="number" min={1} max={600} value={v.timeout_s} onChange={(e) => setV({ ...v, timeout_s: Number(e.target.value) })} />}
            </Field>
            <Field label="Most calls in progress">
              {(p) => <Input {...p} type="number" min={1} max={10000} value={v.max_in_flight} onChange={(e) => setV({ ...v, max_in_flight: Number(e.target.value) })} />}
            </Field>
          </div>
          <Field
            label="When a tool changes"
            help={urlChanged && initial.on_change === "accept" && v.on_change === "accept" ? "A new address switches automatic approval off. Choose it again after saving if the new address is yours." : undefined}
          >
            {(p) => (
              <Select {...p} value={v.on_change} onChange={(e) => setV({ ...v, on_change: e.target.value as "review" | "accept" })}>
                <option value="review">Hide it until someone reviews it</option>
                <option value="accept">Approve it automatically (laptops and test servers only)</option>
              </Select>
            )}
          </Field>
          <Checkbox label="Hide the server's error texts from apps" help="Apps get a generic message; the log keeps the real one." checked={v.hide_errors} onChange={(e) => setV({ ...v, hide_errors: e.target.checked })} />
          <ErrorBox error={save.error} what="Saving the server" />
          <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
            <span className="mr-auto">
              <UnsavedHint show={dirty} />
            </span>
            <Button variant="quiet" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" busy={save.isPending} disabled={!!urlError} edits>
              Save changes
            </Button>
          </div>
        </form>
      </Dialog>
      {guard.dialog}
      <ConfirmDialog
        open={discarding}
        onClose={() => setDiscarding(false)}
        onConfirm={onClose}
        title="Discard your changes?"
        confirmLabel="Discard changes"
      >
        <p>The changes to {server.name} aren't saved yet.</p>
      </ConfirmDialog>
    </>
  );
}
