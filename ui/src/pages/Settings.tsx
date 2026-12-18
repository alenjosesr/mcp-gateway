/** Settings: allowed hosts, notifications, company login state, versions, the health of our own copies. */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { del, enc, get, post } from "../api/client";
import type { SettingsPage as SettingsData } from "../api/types";
import { AdminKeys } from "../components/AdminKeys";
import { NotificationChannels } from "../components/NotificationChannels";
import { Table, Td, Th } from "../components/Table";
import { Empty, ErrorBox, Notice, OneLine, PageHeader, SectionTitle } from "../components/ui/feedback";
import { ConfirmDialog, useToast } from "../components/ui/overlay";
import { Badge, Button, Checkbox, Dot, Field, Input, LoadingRows, Panel, Select } from "../components/ui/primitives";
import { ago } from "../lib/format";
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
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (host.trim()) add.mutate();
  };

  if (settings.isPending) return <LoadingRows rows={6} />;
  if (settings.isError)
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
      <PageHeader title="Settings" question="Allowed hosts, notifications, company login, versions, and the health of the gateway's own copies." />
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
                    <Td>
                      <code className="font-mono text-[12.5px] text-ink">{h.host}</code>
                    </Td>
                    <Td className="text-muted">{h.kind === "internal" ? "our network" : "public"}</Td>
                    <Td>{h.allow_http ? <Badge tone="warn">plain HTTP allowed</Badge> : <span className="text-muted">HTTPS only</span>}</Td>
                    <Td className="text-muted">{h.sources.join(", ")}</Td>
                    <Td className="text-right">
                      <Button variant="danger" size="sm" onClick={() => setRemoving(h.host)}>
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
              <Row label="Runs without database for">{r.max_stale}</Row>
              <Row label="Logs kept">{r.log_days} days</Row>
              <Row label="Logs name people">{r.log_people ? "yes" : "no"}</Row>
              <Row label="Local setup">{r.local_setup ? <Badge tone="warn">on</Badge> : "off"}</Row>
              <Row label="Company login">{r.company_login ? "on" : "off (arrives in release 2)"}</Row>
            </dl>
          </Panel>
        </div>
      </div>
      <div className="mt-5">
        <AdminKeys />
      </div>
      <div className="mt-5">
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

/** `stacked`: the label sits above the value, so a long address gets the full width. */
function Row({ label, children, stacked }: { label: string; children: React.ReactNode; stacked?: boolean }) {
  return (
    <div className={stacked ? "grid gap-1" : "grid grid-cols-[150px_minmax(0,1fr)] gap-2"}>
      <dt className="text-muted">{label}</dt>
      <dd className="text-ink">{children}</dd>
    </div>
  );
}
