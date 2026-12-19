/**
 * Settings › Notifications: where review requests and alerts go (Slack or any webhook).
 *
 * A channel's address is a secret (a Slack webhook URL alone lets anyone post),
 * so the backend never returns it: rows show the host only, and the form that
 * held it closes (and so forgets it) as soon as it is saved.
 *
 * Webhook channels sign their messages (X-MCPGW-Signature). The gateway makes
 * the secret and shows it once, after saving or after "Regenerate secret",
 * the way app keys are shown; afterwards a row only says "Signed".
 */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, del, enc, get, patch, post } from "../api/client";
import type { ChannelIn, ChannelKind, ChannelPatch, ChannelSecret, Delivery, NotificationsPage, NotifyChannel, NotifyEvent } from "../api/types";
import { CodeBlock, CopyButton, Cross, Empty, ErrorBox, SectionTitle, Tick } from "./ui/feedback";
import { Accordion, ConfirmDialog, Dialog, useToast } from "./ui/overlay";
import { Badge, Button, Checkbox, Dot, Field, Input, LoadingRows, Panel, Select, Switch, type Tone } from "./ui/primitives";
import { ago, dateTime, time } from "../lib/format";
import { LIVE, useNow } from "../lib/live";

const KEY = ["notifications"];
const KIND_LABEL: Record<ChannelKind, string> = { slack: "Slack", webhook: "Webhook" };
const EVENT_SHORT: Record<string, string> = { review_needed: "review", alert: "alert", resolved: "resolved" };
const STATE: Record<Delivery["state"], { tone: Tone; label: string }> = {
  sent: { tone: "ok", label: "sent" },
  failed: { tone: "bad", label: "failed" },
  pending: { tone: "info", label: "waiting" },
  dropped: { tone: "neutral", label: "not sent" },
};
const WEBHOOK_EXAMPLE = `{
  "id": "1042",
  "event": "review_needed",
  "title": "tickets: 1 tool definition waits for review",
  "text": "get_ticket (changed)\\nChanged tools are hidden from apps until someone approves them.",
  "link": "https://mcp.example.com/approvals",
  "at": "2026-12-19T10:32:00+00:00",
  "gateway": "https://mcp.example.com",
  "details": { "server": "tickets", "tools": [{ "name": "get_ticket", "change": "changed", "hidden_characters": false }] }
}`;

export function NotificationChannels() {
  const data = useQuery({ queryKey: KEY, queryFn: () => get<NotificationsPage>("/api/notifications"), refetchInterval: LIVE });
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<NotifyChannel | null>(null);
  const [deleting, setDeleting] = useState<NotifyChannel | null>(null);
  const queryClient = useQueryClient();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: (name: string) => del(`/api/notifications/${enc(name)}`),
    onSuccess: (_, name) => {
      toast(`${name} is deleted.`);
      setDeleting(null);
      queryClient.invalidateQueries({ queryKey: KEY });
    },
  });
  const channels = data.data?.channels ?? [];
  const events = data.data?.events ?? [];

  return (
    <Panel className="p-6" aria-labelledby="notifications-title">
      <SectionTitle
        id="notifications-title"
        aside={
          channels.length > 0 && (
            <Button size="sm" onClick={() => setAdding(true)} edits>
              Add channel
            </Button>
          )
        }
      >
        Notifications
      </SectionTitle>
      <p className="mb-4 max-w-[75ch] text-[13px] text-muted">
        Tell people when tools wait for review or something breaks, in Slack or any webhook. Messages name servers and tools only, never arguments, results or secrets. Only the control copies send, through the same allowed-host checks as servers.
      </p>
      <ErrorBox error={data.error} what="Loading the channels" onRetry={() => data.refetch()} className="mb-4" />
      {data.isPending ? (
        <LoadingRows rows={3} />
      ) : channels.length === 0 && !data.isError ? (
        <Empty
          title="Nobody hears about changes yet"
          text="A changed tool waits in Approvals until someone opens the console. Add a Slack or webhook channel so reviewers hear about it, and about servers that stop working."
          action={{ label: "Add channel", onClick: () => setAdding(true) , edits: true }}
        />
      ) : (
        <ul className="stagger grid gap-3">
          {channels.map((c, i) => (
            <li key={c.name} style={{ ["--i" as string]: i }}>
              <ChannelRow c={c} events={events} onEdit={() => setEditing(c)} onDelete={() => setDeleting(c)} />
            </li>
          ))}
        </ul>
      )}
      {adding && <ChannelDialog events={events} onClose={() => setAdding(false)} />}
      {editing && <ChannelDialog events={events} channel={editing} onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={!!deleting}
        onClose={() => {
          setDeleting(null);
          remove.reset();
        }}
        onConfirm={() => deleting && remove.mutate(deleting.name)}
        busy={remove.isPending}
        title={`Delete ${deleting?.name}?`}
        confirmLabel="Delete channel"
      >
        <p>Messages still waiting for it are deleted too. Its host stays allowed; remove it under Allowed hosts if nothing else uses it.</p>
        <ErrorBox error={remove.error} what="Deleting the channel" className="mt-3" />
      </ConfirmDialog>
    </Panel>
  );
}

function status(c: NotifyChannel): { tone: Tone; label: string } {
  if (!c.enabled) return { tone: "neutral", label: "Switched off" };
  if (!c.last) return { tone: "neutral", label: "Nothing sent yet" };
  return c.last.ok ? { tone: "ok", label: "Last delivery worked" } : { tone: "bad", label: "Last delivery failed" };
}

function ChannelRow({ c, events, onEdit, onDelete }: { c: NotifyChannel; events: NotificationsPage["events"]; onEdit: () => void; onDelete: () => void }) {
  const now = useNow(5000);
  const queryClient = useQueryClient();
  const toast = useToast();
  const refresh = () => queryClient.invalidateQueries({ queryKey: KEY });
  const test = useMutation({
    mutationFn: () => post<{ ok: boolean; text: string }>(`/api/notifications/${enc(c.name)}/test`),
    onSettled: refresh,
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => patch(`/api/notifications/${enc(c.name)}`, { enabled } satisfies ChannelPatch),
    onSuccess: (_, enabled) => {
      toast(enabled ? `${c.name} is on.` : `${c.name} is off. Messages waiting for it were dropped.`);
      return refresh();
    },
    onError: (e) => toast(`Switching ${c.name} didn't work: ${e instanceof ApiError ? e.detail : String(e)}`, "bad"),
  });
  const s = status(c);
  const label = (id: string) => events.find((e) => e.id === id)?.label ?? id;

  return (
    <div className="rounded-xl border border-rule bg-[var(--glass-strong)] px-4 py-3">
      <Accordion
        summary={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <Dot tone={s.tone} pulse={s.tone === "bad"} label={s.label} />
            <code className="font-mono text-[14px] font-semibold text-ink">{c.name}</code>
            <Badge tone="accent">{KIND_LABEL[c.kind]}</Badge>
            {c.signed && (
              <span title="Each message carries X-MCPGW-Signature, so the receiver can check it came from this gateway.">
                <Badge tone="ok">Signed</Badge>
              </span>
            )}
            <span className="font-mono text-[12.5px] text-muted" title="Only the host is shown. The full address is kept encrypted.">
              {c.host}
            </span>
            {!c.enabled && <Badge>off</Badge>}
            <span className="text-[12.5px] text-muted">
              {c.last ? (
                <span className={c.last.ok ? undefined : "text-bad"} title={dateTime(c.last.at)}>
                  {c.last.ok ? "delivered" : "failed"} {ago(c.last.at, now)}
                </span>
              ) : (
                "nothing sent yet"
              )}
            </span>
          </span>
        }
        aside={
          <div className="flex flex-none basis-full items-center justify-end gap-2 sm:basis-auto">
            <Switch checked={c.enabled} onChange={(on) => toggle.mutate(on)} label={`Send to ${c.name}`} busy={toggle.isPending} edits />
            <Button variant="quiet" size="sm" onClick={() => test.mutate()} busy={test.isPending} edits>
              Send test
            </Button>
          </div>
        }
        headerClassName="flex-wrap gap-y-2"
        bodyClassName="grid gap-4 pb-1 pt-4"
      >
        <dl className="grid grid-cols-1 gap-4 text-[13px] sm:grid-cols-3">
          <div>
            <dt className="text-muted">Gets</dt>
            <dd className="mt-0.5 grid gap-0.5 text-ink">
              {c.events.map((e) => (
                <span key={e}>{label(e)}</span>
              ))}
            </dd>
          </div>
          <div>
            <dt className="text-muted">Last delivery</dt>
            <dd className="mt-0.5 text-ink">
              {c.last ? (
                <>
                  <span className={c.last.ok ? "text-ok" : "text-bad"}>{c.last.ok ? "worked" : "failed"}</span> {dateTime(c.last.at)}
                  {c.last.error && <span className="mt-0.5 block [overflow-wrap:anywhere] text-bad">{c.last.error}</span>}
                  {!c.last.ok && c.last_ok_at && <span className="block text-muted">last worked {ago(c.last_ok_at, now)}</span>}
                </>
              ) : (
                "none yet. Send a test to check the address."
              )}
            </dd>
          </div>
          <div>
            <dt className="text-muted">Last 24 hours</dt>
            <dd className="mt-0.5 flex flex-wrap gap-1.5">
              <Badge tone="ok">{c.sent_24h} sent</Badge>
              <Badge tone={c.failed_24h ? "bad" : "neutral"}>{c.failed_24h} failed</Badge>
              {c.waiting > 0 && <Badge tone="info">{c.waiting} waiting</Badge>}
            </dd>
          </div>
        </dl>
        <div>
          <h3 className="mb-1.5 font-sans text-[13px] font-medium tracking-normal text-muted">Recent messages</h3>
          {c.recent.length === 0 ? (
            <p className="text-[13px] text-muted">No messages yet. They appear here when tools wait for review or an alert is raised.</p>
          ) : (
            <ul className="grid divide-y divide-[var(--rule)] text-[13px]" aria-label={`Recent messages to ${c.name}`}>
              {c.recent.map((m) => (
                <DeliveryRow key={m.id} m={m} />
              ))}
            </ul>
          )}
        </div>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="quiet" size="sm" onClick={onEdit} edits>
            Edit
          </Button>
          <Button variant="danger" size="sm" onClick={onDelete} edits>
            Delete
          </Button>
        </div>
      </Accordion>
      {test.data && (
        <p className="mt-2 flex items-center gap-2 pl-[26px] text-[13.5px]" role="status">
          {test.data.ok ? <Tick /> : <Cross />}
          <span className={test.data.ok ? "text-ink" : "text-bad"}>{test.data.ok ? `Test message ${test.data.text.charAt(0).toLowerCase()}${test.data.text.slice(1)}` : `Test failed: ${test.data.text}`}</span>
        </p>
      )}
      <ErrorBox error={test.error ?? toggle.error} what={test.error ? "Sending the test" : "Switching the channel"} className="mt-2" />
    </div>
  );
}

function DeliveryRow({ m }: { m: Delivery }) {
  const st = STATE[m.state];
  return (
    <li className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-start gap-x-3 gap-y-0.5 py-2 md:grid-cols-[100px_70px_minmax(0,1fr)_auto]">
      <span className="whitespace-nowrap tabular-nums text-muted" title={dateTime(m.created_at)}>
        {time(m.created_at)}
      </span>
      <span className="hidden text-muted md:inline">{EVENT_SHORT[m.event] ?? m.event}</span>
      <span className="truncate text-ink" title={m.title}>
        {m.title}
      </span>
      <span className="flex items-center gap-1.5">
        {m.attempts > 1 && <span className="text-[12px] text-muted">{m.attempts} tries</span>}
        <Badge tone={st.tone}>{st.label}</Badge>
      </span>
      {(m.error || m.next_attempt_at) && (
        <span className="col-span-3 text-[12.5px] md:col-span-3 md:col-start-2">
          {m.error && <span className={m.state === "dropped" ? "text-muted" : "text-bad"}>{m.error}</span>}
          {m.state === "pending" && m.next_attempt_at && m.attempts > 0 && <span className="text-muted"> · next try at {time(m.next_attempt_at)}</span>}
        </span>
      )}
    </li>
  );
}

/** Add a channel, or edit one (`channel`). Editing never shows the address; a new one replaces it. */
function ChannelDialog({ events, channel, onClose }: { events: NotificationsPage["events"]; channel?: NotifyChannel; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<ChannelKind>("slack");
  const [url, setUrl] = useState("");
  const [chosen, setChosen] = useState<NotifyEvent[]>(channel?.events ?? ["review_needed", "alert"]);
  const [hostKind, setHostKind] = useState<"public" | "internal">("public");
  const [http, setHttp] = useState(false);
  const [signed, setSigned] = useState(true);
  const [ownSecret, setOwnSecret] = useState("");
  // A secret the gateway just made: shown in this dialog once, then forgotten.
  const [revealed, setRevealed] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => {
      if (channel) {
        const body: ChannelPatch = { events: chosen };
        if (url.trim()) Object.assign(body, { url: url.trim(), host_kind: hostKind, allow_http: http });
        return patch<Partial<ChannelSecret>>(`/api/notifications/${enc(channel.name)}`, body);
      }
      const body: ChannelIn = { name: name.trim(), kind, url: url.trim(), events: chosen, host_kind: hostKind, allow_http: http };
      if (kind === "webhook") Object.assign(body, { signed }, signed && ownSecret.trim() ? { secret: ownSecret.trim() } : {});
      return post<ChannelSecret>("/api/notifications", body);
    },
    onSuccess: (answer) => {
      toast(channel ? `${channel.name} is saved.` : `${name.trim()} is saved. Send a test to check it.`);
      queryClient.invalidateQueries({ queryKey: KEY });
      queryClient.invalidateQueries({ queryKey: ["settings"] });
      if (!channel && answer?.secret) setRevealed(answer.secret);
      else onClose();
    },
  });
  const regenerate = useMutation({
    mutationFn: () => post<ChannelSecret>(`/api/notifications/${enc(channel!.name)}/secret`),
    onSuccess: (answer) => {
      queryClient.invalidateQueries({ queryKey: KEY });
      setRevealed(answer.secret);
    },
  });
  const flip = (id: NotifyEvent, on: boolean) => setChosen((now) => (on ? [...now, id] : now.filter((e) => e !== id)));
  const ready = chosen.length > 0 && (channel ? true : name.trim() && url.trim());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) save.mutate();
  };

  if (revealed) return <SecretReveal channel={channel?.name ?? name.trim()} secret={revealed} onClose={onClose} />;

  return (
    <Dialog
      open
      onClose={onClose}
      title={channel ? `Edit ${channel.name}` : "Add a notification channel"}
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form="channel-form" busy={save.isPending} disabled={!ready} edits>
            {channel ? "Save" : "Save channel"}
          </Button>
        </>
      }
    >
      <form id="channel-form" onSubmit={submit} className="grid max-h-[65vh] gap-4 overflow-y-auto pr-1">
        {!channel && (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Name" help="Lowercase letters, digits and -.">
              {(p) => <Input {...p} mono autoFocus placeholder="platform-team" value={name} onChange={(e) => setName(e.target.value)} />}
            </Field>
            <Field label="Type">
              {(p) => (
                <Select {...p} value={kind} onChange={(e) => setKind(e.target.value as ChannelKind)}>
                  <option value="slack">Slack incoming webhook</option>
                  <option value="webhook">Webhook (JSON POST)</option>
                </Select>
              )}
            </Field>
          </div>
        )}
        <Field
          label={channel ? "New address" : "Address"}
          optional={!!channel}
          help={channel ? `Now sends to ${channel.host}. Leave empty to keep the current address.` : "Kept encrypted. After saving, only the host is shown, never the full address."}
        >
          {(p) => (
            <Input
              {...p}
              mono
              type="url"
              autoComplete="off"
              spellCheck={false}
              placeholder={kind === "slack" && !channel ? "https://hooks.slack.com/services/…" : "https://alerts.example.com/mcp-gateway"}
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          )}
        </Field>
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-[13px] font-medium text-ink">Send</legend>
          {events.map((e) => (
            <Checkbox key={e.id} label={e.label} checked={chosen.includes(e.id)} onChange={(ev) => flip(e.id, ev.target.checked)} />
          ))}
          {chosen.length === 0 && <p className="text-[12.5px] text-bad">Choose at least one.</p>}
        </fieldset>
        {(!channel || url.trim()) && (
          <Accordion className="rounded-xl border border-rule px-3.5 py-2" summary={<span className="font-medium text-ink">Where the receiver runs</span>} bodyClassName="grid gap-3 pb-3 pt-3">
            <p className="text-[12.5px] text-muted">The host becomes an allowed host, like a server's. Link-local and cloud metadata addresses are always refused, and redirects are never followed.</p>
            <Field label="Where">
              {(p) => (
                <Select {...p} value={hostKind} onChange={(e) => setHostKind(e.target.value as "public" | "internal")}>
                  <option value="public">Public internet (Slack, Teams, PagerDuty…)</option>
                  <option value="internal">Our network</option>
                </Select>
              )}
            </Field>
            <Checkbox label="Allow plain HTTP" help="Only for a receiver on this computer or inside one cluster." checked={http} onChange={(e) => setHttp(e.target.checked)} />
          </Accordion>
        )}
        {!channel && kind === "webhook" && (
          <div className="grid gap-3">
            <Checkbox
              label="Sign each message"
              help="Adds X-MCPGW-Signature, so the receiver can check a message came from this gateway. The secret is shown once, after saving."
              checked={signed}
              onChange={(e) => setSigned(e.target.checked)}
            />
            {signed && (
              <Field label="Your own secret" optional help="At least 16 characters. Leave empty and the gateway makes one.">
                {(p) => <Input {...p} mono type="password" autoComplete="off" spellCheck={false} value={ownSecret} onChange={(e) => setOwnSecret(e.target.value)} />}
              </Field>
            )}
          </div>
        )}
        {channel?.kind === "webhook" && (
          <div className="grid gap-2 rounded-xl border border-rule px-3.5 py-3">
            <p className="text-[13px] text-ink">
              {channel.signed ? "Messages are signed (X-MCPGW-Signature)." : "Messages aren't signed."}{" "}
              <span className="text-muted">{channel.signed ? "A new secret replaces the old one at once; update the receiver straight after." : "Make a secret, then give it to the receiver."}</span>
            </p>
            <div>
              <Button variant="quiet" size="sm" onClick={() => regenerate.mutate()} busy={regenerate.isPending}>
                {channel.signed ? "Regenerate secret" : "Make a signing secret"}
              </Button>
            </div>
            <ErrorBox error={regenerate.error} what="Making a new secret" />
          </div>
        )}
        {!channel && kind === "webhook" && (
          <Accordion className="rounded-xl border border-rule px-3.5 py-2" summary={<span className="font-medium text-ink">What a webhook receives</span>} bodyClassName="grid gap-2 pb-3 pt-3">
            <p className="text-[12.5px] text-muted">One JSON POST per message. Use <code className="font-mono">id</code> to drop a message that arrives twice: delivery is retried until the receiver answers 2xx.</p>
            <CodeBlock code={WEBHOOK_EXAMPLE} label="Example body" />
          </Accordion>
        )}
        <ErrorBox error={save.error} what={channel ? "Saving the channel" : "Adding the channel"} />
      </form>
    </Dialog>
  );
}

/** A signing secret the gateway just made, shown this once (like an app key). */
function SecretReveal({ channel, secret, onClose }: { channel: string; secret: string; onClose: () => void }) {
  return (
    <Dialog
      open
      onClose={onClose}
      dismissible={false}
      title={`Signing secret for ${channel}`}
      footer={<Button onClick={onClose}>I've copied it</Button>}
    >
      <p className="text-muted">Copy it to the receiver now. It is shown only this once; the gateway keeps it encrypted and never shows it again.</p>
      <div className="mt-4 flex items-center gap-2">
        <code className="min-w-0 flex-1 [overflow-wrap:anywhere] rounded-lg border border-accent bg-accent-soft px-3 py-2.5 font-mono text-[13.5px] text-ink" aria-label="The signing secret">
          {secret}
        </code>
        <CopyButton text={secret} label="Copy secret" />
      </div>
      <p className="mt-3 text-[12.5px] text-muted">
        Each message carries <code className="font-mono">X-MCPGW-Timestamp</code> and <code className="font-mono">X-MCPGW-Signature: v1=…</code>, the HMAC-SHA256 of <code className="font-mono">timestamp.body</code>. The README shows how to check it.
      </p>
    </Dialog>
  );
}
