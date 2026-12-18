/** Sign-ins: which secrets do we hold, who uses them, which ones are failing? */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { del, enc, get, patch, post } from "../api/client";
import type { SignInRow, SignInTypes } from "../api/types";
import { SignInFields } from "../components/SignInForm";
import { Cross, Empty, ErrorBox, PageHeader, Tick } from "../components/ui/feedback";
import { ConfirmDialog, Dialog, useToast } from "../components/ui/overlay";
import { Badge, Button, Dot, LoadingRows, Panel } from "../components/ui/primitives";
import { ago, until } from "../lib/format";
import { LIVE, useNow } from "../lib/live";
import { cleanSettings, defaultsFor, fieldsOf, mergeDeep, secretKeys, TYPE_LABELS } from "../lib/schemaForm";
import { fromFile, SourceBadge } from "../components/SourceBadge";

export function SignInsPage() {
  const signIns = useQuery({ queryKey: ["sign-ins"], queryFn: () => get<SignInRow[]>("/api/sign-ins"), refetchInterval: LIVE });
  const [editing, setEditing] = useState<SignInRow | null>(null);
  const [deleting, setDeleting] = useState<SignInRow | null>(null);
  const queryClient = useQueryClient();
  const toast = useToast();
  const remove = useMutation({
    mutationFn: (name: string) => del(`/api/sign-ins/${enc(name)}`),
    onSuccess: (_, name) => {
      toast(`${name} is deleted.`);
      setDeleting(null);
      queryClient.invalidateQueries({ queryKey: ["sign-ins"] });
    },
  });
  return (
    <>
      <PageHeader title="Sign-ins" question="Which secrets do we hold, who uses them, and which ones are failing? Secrets are never shown." />
      <ErrorBox error={signIns.error} what="Loading the sign-ins" onRetry={() => signIns.refetch()} className="mb-4" />
      {signIns.isPending ? (
        <Panel>
          <LoadingRows />
        </Panel>
      ) : signIns.data?.length === 0 ? (
        <Panel>
          <Empty title="No sign-ins yet" text="A sign-in is made when you add a server that needs one: a client ID and secret, an API key, a password or a token file." action={{ label: "Add a server", to: "/servers/new" , edits: true }} />
        </Panel>
      ) : (
        <ul className="stagger grid gap-4">
          {signIns.data?.map((s, i) => (
            <li key={s.name} style={{ ["--i" as string]: i }}>
              <SignInCard s={s} onEdit={() => setEditing(s)} onDelete={() => setDeleting(s)} />
            </li>
          ))}
        </ul>
      )}
      {editing && <EditSignIn row={editing} onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={!!deleting}
        onClose={() => {
          setDeleting(null);
          remove.reset();
        }}
        onConfirm={() => deleting && remove.mutate(deleting.name)}
        busy={remove.isPending}
        title={`Delete ${deleting?.name}?`}
        confirmLabel="Delete sign-in"
      >
        <p>Its secrets are deleted for good.</p>
        <ErrorBox error={remove.error} what="Deleting the sign-in" who="A sign-in that a server still uses can't be deleted. Delete or change those servers first." className="mt-3" />
      </ConfirmDialog>
    </>
  );
}

function SignInCard({ s, onEdit, onDelete }: { s: SignInRow; onEdit: () => void; onDelete: () => void }) {
  const now = useNow();
  const test = useMutation({ mutationFn: () => post<{ ok: boolean; text: string }>(`/api/sign-ins/${enc(s.name)}/test`) });
  const failing = (s.token?.failures ?? 0) > 0;
  const settings = s.settings as Record<string, unknown>;
  return (
    <Panel className="p-5" lift>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2.5 font-sans text-[16px] tracking-normal">
            <Dot tone={failing ? "bad" : s.token ? "ok" : "neutral"} pulse={failing || !!s.token} />
            <code className="font-mono text-[15px] font-semibold text-ink">{s.name}</code>
            <span className="text-[13px] font-normal text-muted">{TYPE_LABELS[s.type]?.label ?? s.type}</span>
          </h2>
          <p className="mt-1 text-[13px] text-muted">
            Used by{" "}
            {s.used_by.length ? (
              s.used_by.map((u, i) => (
                <span key={u}>
                  {i > 0 && ", "}
                  <Link to={`/servers/${u}`} className="font-mono text-ink hover:underline">
                    {u}
                  </Link>
                </span>
              ))
            ) : (
              <span>no server</span>
            )}
            {" · "}changed {ago(s.updated_at, now)}
            {fromFile(s.source) && (
              <>
                {" · "}
                <SourceBadge source={s.source} />
              </>
            )}
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="quiet" size="sm" onClick={() => test.mutate()} busy={test.isPending} edits>
            Test
          </Button>
          {s.source === "ui" && (
            <Button variant="quiet" size="sm" onClick={onEdit} edits>
              Edit
            </Button>
          )}
          <Button variant="danger" size="sm" onClick={onDelete} edits>
            Delete
          </Button>
        </div>
      </div>

      <dl className="mt-4 grid grid-cols-1 gap-4 text-[13px] sm:grid-cols-2 lg:grid-cols-3">
        {s.type === "service_token" && (
          <>
            <div>
              <dt className="text-muted">Token service</dt>
              <dd className="[overflow-wrap:anywhere] font-mono text-[12.5px] text-ink">{String(settings.token_url ?? "")}</dd>
            </div>
            <div>
              <dt className="text-muted">Client ID</dt>
              <dd className="font-mono text-[12.5px] text-ink">{String(settings.client_id ?? "")}</dd>
            </div>
          </>
        )}
        {s.type === "fixed" && (
          <div>
            <dt className="text-muted">Header</dt>
            <dd className="font-mono text-[12.5px] text-ink">{String(settings.header ?? "")}</dd>
          </div>
        )}
        {s.type === "basic" && (
          <div>
            <dt className="text-muted">Username</dt>
            <dd className="font-mono text-[12.5px] text-ink">{String(settings.username ?? "")}</dd>
          </div>
        )}
        {s.type === "token_file" && (
          <div>
            <dt className="text-muted">Token file</dt>
            <dd className="[overflow-wrap:anywhere] font-mono text-[12.5px] text-ink">{String(settings.path ?? "")}</dd>
          </div>
        )}
        {s.type === "service_token" && settings.send_credentials === "private_key_jwt" && (
          <div>
            <dt className="text-muted">Proves who it is with</dt>
            <dd className="text-ink">a signed assertion ({String(settings.signing_alg ?? "RS256")})</dd>
          </div>
        )}
        {(Boolean(settings.client_cert_pem) || Boolean(settings.client_cert_file)) && (
          <div>
            <dt className="text-muted">Client certificate</dt>
            <dd className="[overflow-wrap:anywhere] text-ink">
              {settings.client_cert_file ? <span className="font-mono text-[12.5px]">{String(settings.client_cert_file)}</span> : "pasted, key stored encrypted"}
            </dd>
          </div>
        )}
        <div>
          <dt className="text-muted">Token</dt>
          <dd className="text-ink">
            {s.token?.expires_at ? (
              <span className={new Date(s.token.expires_at).getTime() < now ? "text-bad" : undefined}>expires {until(s.token.expires_at, now)}</span>
            ) : s.type === "service_token" ? (
              "none held right now"
            ) : s.type === "token_file" ? (
              "read from the file on each call"
            ) : (
              "not needed"
            )}
          </dd>
        </div>
      </dl>

      {failing && (
        <div className="mt-4 rounded-xl border border-[color-mix(in_srgb,var(--bad)_40%,transparent)] bg-bad-soft px-4 py-3 text-[13px]">
          <p className="font-medium text-bad">Failing: {s.token!.failures} attempt{s.token!.failures > 1 ? "s" : ""} in a row</p>
          {s.token!.last_error && <p className="mt-1 text-ink">{s.token!.last_error}</p>}
          {s.token!.next_attempt_at && <p className="mt-1 text-muted">Next try {until(s.token!.next_attempt_at, now)}. If the secret was changed at the token service, edit this sign-in and enter the new one.</p>}
        </div>
      )}
      {s.warnings.length > 0 && (
        <ul className="mt-3 flex flex-wrap gap-2">
          {s.warnings.map((w) => (
            <li key={w}>
              <Badge tone="warn">{w}</Badge>
            </li>
          ))}
        </ul>
      )}
      {test.data && (
        <p className="mt-3 flex items-center gap-2 text-[13.5px]" role="status">
          {test.data.ok ? <Tick /> : <Cross />}
          <span className={test.data.ok ? "text-ink" : "text-bad"}>{test.data.text}</span>
        </p>
      )}
      <ErrorBox error={test.error} what="Testing the sign-in" className="mt-3" />
    </Panel>
  );
}

function EditSignIn({ row, onClose }: { row: SignInRow; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const types = useQuery({ queryKey: ["sign-in-types"], queryFn: () => get<SignInTypes>("/api/sign-ins/types"), staleTime: Infinity });
  const [settings, setSettings] = useState<Record<string, unknown> | null>(null);
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const fields = types.data ? fieldsOf(types.data[row.type].settings) : [];
  const current = settings ?? (types.data ? mergeDeep(defaultsFor(fields), row.settings) : null);

  const save = useMutation({
    mutationFn: () =>
      patch(`/api/sign-ins/${enc(row.name)}`, {
        settings: cleanSettings(fields, current ?? {}),
        secrets: Object.keys(secrets).length
          ? Object.fromEntries(Object.entries(secrets).filter(([k]) => secretKeys(types.data![row.type].secrets, current ?? undefined).includes(k)))
          : null,
      }),
    onSuccess: () => {
      toast(`${row.name} is saved. The current token was thrown away; a new one is fetched on the next call.`);
      queryClient.invalidateQueries({ queryKey: ["sign-ins"] });
      queryClient.invalidateQueries({ queryKey: ["servers"] });
      onClose();
    },
  });

  return (
    <Dialog open onClose={onClose} title={`Edit ${row.name}`} wide>
      <ErrorBox error={types.error} what="Loading the form" />
      {types.data && current && (
        <form
          className="grid max-h-[70vh] gap-4 overflow-y-auto pr-1"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <SignInFields
            types={types.data}
            type={row.type}
            settings={current}
            onSettings={setSettings}
            secrets={secrets}
            onSecrets={setSecrets}
            secretsOptional
            secretsHelp={
              row.type === "service_token"
                ? "Leave empty to keep the stored secrets. A new secret or key is tested first; if the test fails, the old one stays. To replace secrets, enter all of them."
                : "Leave empty to keep the stored secret. To replace secrets, enter all of them."
            }
          />
          <ErrorBox error={save.error} what="Saving the sign-in" />
          <div className="sticky bottom-0 flex justify-end gap-2 pt-2">
            <Button variant="quiet" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" busy={save.isPending} edits>
              Save changes
            </Button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
