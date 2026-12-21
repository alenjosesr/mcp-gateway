/** Settings: allowed hosts, the gateway's own copies, this installation, admin keys and notifications. */
import { useEffect, useState, type FormEvent } from "react";
import { useLocation } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { del, enc, get, post } from "../api/client";
import type { CompanyLoginStatus, SettingsPage as SettingsData } from "../api/types";
import { AdminKeys } from "../components/AdminKeys";
import { NotificationChannels } from "../components/NotificationChannels";
import { Table, Td, Th } from "../components/Table";
import { Empty, ErrorBox, Notice, OneLine, PageHeader, RefreshError, SectionTitle } from "../components/ui/feedback";
import { ConfirmDialog, useToast } from "../components/ui/overlay";
import { Badge, Button, Checkbox, Dot, Field, Input, LoadingRows, Panel, Select } from "../components/ui/primitives";
import { EditOnly } from "../lib/role";
import { ago, duration } from "../lib/format";
import { LIVE } from "../lib/live";

export function SettingsPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const settings = useQuery({ queryKey: ["settings"], queryFn: () => get<SettingsData>("/api/settings"), refetchInterval: LIVE });
  const [host, setHost] = useState("");
  const [kind, setKind] = useState<"internal" | "public">("internal");
  const [http, setHttp] = useState(false);
  const [sources, setSources] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => {
      const list = sources.split(",").map((x) => x.trim()).filter(Boolean);
      return post("/api/settings/hosts", { host: host.trim(), kind, allow_http: http, sources: list.length ? list : undefined });
    },
    onSuccess: () => {
      toast(`${host.trim()} is allowed.`);
      setHost("");
      setHttp(false);
      setSources("");
      queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
  });
  const remove = useMutation({
    mutationFn: (h: string) => del(`/api/settings/hosts/${enc(h)}`),
    onSuccess: (_, h) => {
      toast(`${h} is no longer allowed.`);
      setRemoving(null);
      queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
  });
  // Overview links to #notifications; scroll there once the page has drawn.
  const { hash } = useLocation();
  const loaded = settings.isSuccess;
  useEffect(() => {
    if (loaded && hash) document.getElementById(hash.slice(1))?.scrollIntoView({ block: "start" });
  }, [loaded, hash]);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (host.trim()) add.mutate();
  };

  if (settings.isPending) return <LoadingRows rows={6} />;
  if (settings.isError && !settings.data)
    return (
      <>
        <PageHeader title="Settings" />
        <ErrorBox error={settings.error} what="Loading the settings" onRetry={() => settings.refetch()} />
      </>
    );
  const s = settings.data;
  const r = s.runtime;

  return (
    <>
      <PageHeader title="Settings" question="Where the gateway may connect, who hears about problems, the keys pipelines use, and how this installation is set up." />
      <RefreshError error={settings.error} what="the settings" />
      {s.left_out.length > 0 && (
        <div className="mb-5">
          <Notice tone="warn" title="Left out of the running settings">
            <p className="text-[13px] text-muted">These entries from a file source have mistakes, so the gateway runs without them. Fix them in the file.</p>
            <ul className="mt-2 grid gap-1 text-[13px]">
              {s.left_out.map(([k, n, why], i) => (
                <li key={i}>
                  {k} <code className="font-mono">{n}</code>: {why}
                </li>
              ))}
            </ul>
          </Notice>
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_380px]">
        <Panel className="p-6">
          <SectionTitle aside={`${s.hosts.length} hosts`}>Allowed hosts</SectionTitle>
          <p className="mb-4 text-[13px] text-muted">The gateway connects only to these hosts, for servers and token services alike. Removing one stops its servers at once.</p>
          <EditOnly>
            <form onSubmit={submit} className="mb-5 grid grid-cols-1 items-end gap-3 sm:grid-cols-[minmax(0,1fr)_170px_auto]">
              <Field label="Host">{(p) => <Input {...p} mono placeholder="tickets.example.com" value={host} onChange={(e) => setHost(e.target.value)} />}</Field>
              <Field label="Where">
                {(p) => (
                  <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as "internal" | "public")}>
                    <option value="internal">Our network</option>
                    <option value="public">Public internet</option>
                  </Select>
                )}
              </Field>
              <Button type="submit" busy={add.isPending} disabled={!host.trim()}>
                Allow host
              </Button>
              <Field
                className="sm:col-span-3"
                label="Sources"
                optional
                help="Whose files may use this host: ui is the web UI, the others are sources in Git. Files can add public HTTPS hosts themselves; an internal host, an address or plain HTTP needs you to list their source here. Leave empty to keep the current list (ui for a new host)."
              >
                {(p) => <Input {...p} mono placeholder="ui, support-platform" value={sources} onChange={(e) => setSources(e.target.value)} />}
              </Field>
              <Checkbox className="sm:col-span-3" label="Allow plain HTTP" help="Only for a laptop or traffic inside one cluster." checked={http} onChange={(e) => setHttp(e.target.checked)} />
            </form>
          </EditOnly>
          <ErrorBox error={add.error} what="Allowing the host" className="mb-4" />
          {s.hosts.length === 0 ? (
            <Empty title="No hosts allowed" text="Hosts are added when you add a server. You can also add one here." />
          ) : (
            <Table label="Allowed hosts">
              <thead>
                <tr>
                  <Th>Host</Th>
                  <Th>Where</Th>
                  <Th>HTTP</Th>
                  <Th>Sources</Th>
                  <Th>
                    <span className="visually-hidden">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody className="stagger">
                {s.hosts.map((h, i) => (
                  <tr key={h.host} style={{ ["--i" as string]: i }}>
                    <Td primary>
                      <code className="font-mono text-[12.5px] text-ink">{h.host}</code>
                    </Td>
                    <Td className="text-muted">{h.kind === "internal" ? "our network" : "public"}</Td>
                    <Td>{h.allow_http ? <Badge tone="warn">plain HTTP allowed</Badge> : <span className="text-muted">HTTPS only</span>}</Td>
                    <Td className="text-muted">
                      {h.sources.map(sourceLabel).join(", ") || "–"}
                      {h.channels.length > 0 && !h.sources.every((x) => x.startsWith("channel:")) && (
                        <div className="text-[12px]">Used by {h.channels.map((c) => `notification channel ${c}`).join(", ")}</div>
                      )}
                    </Td>
                    <Td actions className="text-right">
                      <Button variant="danger" size="sm" onClick={() => setRemoving(h.host)} edits>
                        Remove
                      </Button>
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
        </Panel>

        <div className="grid content-start gap-5">
          <Panel className="p-5">
            <SectionTitle>Gateway copies</SectionTitle>
            {s.copies.length === 0 ? (
              <p className="text-[13px] text-muted">No copy has reported yet.</p>
            ) : (
              <ul className="grid gap-2.5">
                {s.copies.map((c) => (
                  <li key={c.id} className="text-[13px]">
                    <div className="flex items-center gap-2">
                      <Dot tone={c.up ? "ok" : "bad"} pulse />
                      <code className="truncate font-mono text-ink">{c.id}</code>
                      <Badge tone={c.up ? "ok" : "bad"}>{c.up ? "up" : "down"}</Badge>
                    </div>
                    <p className="ml-[18px] text-muted">
                      {c.role}, v{c.version}, seen {ago(c.last_seen_at)}
                      {c.snapshot_loaded_at && <>, settings loaded {ago(c.snapshot_loaded_at)}</>}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel className="p-5">
            <SectionTitle>This installation</SectionTitle>
            <p className="mb-3 text-[12.5px] text-muted">Set where the gateway runs, with MCPGW_ environment variables. Secrets show only as on or off.</p>
            <dl className="grid gap-2 text-[13px]">
              <Row label="Version">{s.version}</Row>
              <Row label="Gateway address" stacked>
                <OneLine value={r.public_url} copyLabel="Copy gateway address" />
              </Row>
              <Row label="UI address" stacked>
                <OneLine value={r.ui_url} copyLabel="Copy UI address" />
              </Row>
              <Row label="Token audience" stacked>
                <OneLine value={r.audience} copyLabel="Copy token audience" />
              </Row>
              <Row label="Runs without database for">{duration(r.max_stale)}</Row>
              <Row label="Logs kept">{r.log_days} days</Row>
              <Row label="Logs name people">{{ id: "by user ID", hash: "by a hash of the user ID", none: "no" }[r.log_people] ?? String(r.log_people)}</Row>
              <Row label="Local setup">{r.local_setup ? <Badge tone="warn">on</Badge> : "off"}</Row>
              <CompanyLogin status={r.company_login} />
              <Row label="Metrics">{r.metrics ? "on, with a bearer token" : "off"}</Row>
              <Row label="Trace link" stacked={!!r.trace_link}>
                {r.trace_link ? <OneLine value={r.trace_link} copyLabel="Copy trace link" /> : "not set"}
              </Row>
              <Row label="Company proxy">{r.proxy ? "on, for public hosts" : "off"}</Row>
              <Row label="Secrets folder" stacked>
                <code className="font-mono text-[12.5px] [overflow-wrap:anywhere]">{r.secrets_dir}</code>
              </Row>
              <Row label="Notification retries">
                {r.notify_attempts} attempts, first after {duration(r.notify_retry)}
              </Row>
              <Row label="Same alert at most">once per {duration(r.notify_repeat)}</Row>
            </dl>
          </Panel>
        </div>
      </div>
      <div className="mt-5">
        <AdminKeys />
      </div>
      <div id="notifications" className="mt-5 scroll-mt-6">
        <NotificationChannels />
      </div>
      <ConfirmDialog
        open={!!removing}
        onClose={() => setRemoving(null)}
        onConfirm={() => removing && remove.mutate(removing)}
        busy={remove.isPending}
        title={`Stop allowing ${removing}?`}
        confirmLabel="Remove host"
      >
        <p>Servers and token services on this host stop working at once.</p>
        <ErrorBox error={remove.error} what="Removing the host" className="mt-3" />
      </ConfirmDialog>
    </>
  );
}

/** Company login: where it is, what uses it, who may use the console, and whether it answers. */
function CompanyLogin({ status: c }: { status: CompanyLoginStatus }) {
  if (!c.issuer) return <Row label="Company login">not set up</Row>;
  const groups = (list: string[]) => (list.length ? list.map((g) => <code key={g} className="mr-2 font-mono text-[12.5px]">{g}</code>) : "none");
  return (
    <>
      <Row label="Company login" stacked>
        <OneLine value={c.issuer} copyLabel="Copy company login address" />
      </Row>
      <Row label="Apps">{c.apps ? "may call /mcp with its tokens" : "off"}</Row>
      <Row label="Console sign-in">
        {c.console ? (
          <span className="inline-flex flex-wrap items-center gap-2">
            on, as {c.client_id && <code className="font-mono text-[12.5px]">{c.client_id}</code>}
            {c.answers === false ? <Badge tone="bad">not answering</Badge> : <Badge tone="ok">answering</Badge>}
          </span>
        ) : (
          "off"
        )}
      </Row>
      {c.console && (
        <>
          <Row label="Admin groups">{groups(c.admin_groups)}</Row>
          <Row label="Viewer groups">{groups(c.viewer_groups)}</Row>
        </>
      )}
    </>
  );
}

/** "ui" → "UI", "channel:ops" → "Notification channel ops". */
function sourceLabel(source: string): string {
  if (source === "ui") return "UI";
  if (source.startsWith("channel:")) return `Notification channel ${source.slice(8)}`;
  return source;
}

/** `stacked`: the label sits above the value, so a long address gets the full width. */
function Row({ label, children, stacked }: { label: string; children: React.ReactNode; stacked?: boolean }) {
  return (
    <div className={stacked ? "grid gap-1" : "grid grid-cols-[150px_minmax(0,1fr)] gap-2"}>
      <dt className="text-muted">{label}</dt>
      <dd className="text-ink">{children}</dd>
    </div>
  );
}
