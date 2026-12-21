/**
 * Add a server: 1 Address, 2 Sign-in, 3 Test, 4 Tools, 5 Apps (ADR sections 5 and 15).
 *
 * Steps 1 and 2 are kept in localStorage (never the secrets) until "Save and test"
 * stores the server as a draft with POST /api/servers. From then on the draft lives
 * in the backend: the server list shows "Continue setup", which opens this page at
 * step 3 with ?continue=<name>.
 */
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { del, enc, get, patch, post } from "../api/client";
import type { Approval, Overview, ServerDetail, ServerIn, SignInRow, SignInType, SignInTypes, TestOut } from "../api/types";
import { SignInFields, TypePicker } from "../components/SignInForm";
import { ChangesData, ErrorBox, Notice, PageHeader, StepList } from "../components/ui/feedback";
import { Accordion } from "../components/ui/overlay";
import { Badge, Button, ButtonLink, Checkbox, cx, Field, Input, LoadingRows, Panel, Select, Spinner } from "../components/ui/primitives";
import { hostOf, suggestName } from "../lib/format";
import { useCanEdit } from "../lib/role";
import { cleanSettings, defaultsFor, fieldsOf, mergeDeep, secretKeys, secretNeeded, type HeaderRow } from "../lib/schemaForm";

const STEPS = ["Address", "Sign-in", "Test", "Tools", "Apps"];
const DRAFT_KEY = "mcpgw-add-server";
const NAME_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const LOCAL = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

interface Form {
  url: string;
  name: string;
  nameTouched: boolean;
  title: string;
  owner: string;
  allow_http: boolean;
  host_kind: "internal" | "public";
  timeout_s: number;
  on_change: "review" | "accept";
  mode: "new" | "existing" | "none";
  signInName: string;
  existing: string;
  type: SignInType;
  settings: Record<string, unknown>;
}

const EMPTY: Form = {
  url: "",
  name: "",
  nameTouched: false,
  title: "",
  owner: "",
  allow_http: false,
  host_kind: "internal",
  timeout_s: 30,
  on_change: "review",
  mode: "new",
  signInName: "",
  existing: "",
  type: "service_token",
  settings: {},
};

/** The sign-in's name: what the user typed, or the server name plus -sign-in. */
function signInNameOf(form: Form): string {
  return form.signInName.trim() || `${form.name}-sign-in`;
}

/** Only the secrets the chosen type and its secret headers need; stale ones would be refused. */
function neededSecrets(all: Record<string, string>, keys: string[]): Record<string, string> {
  return Object.fromEntries(Object.entries(all).filter(([k]) => keys.includes(k)));
}

function loadDraft(): Form {
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    return raw ? { ...EMPTY, ...JSON.parse(raw) } : EMPTY;
  } catch {
    return EMPTY;
  }
}

export function AddServerPage() {
  const [params] = useSearchParams();
  const continueName = params.get("continue");
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [step, setStep] = useState(continueName ? 3 : 1);
  const [saved, setSaved] = useState<string | null>(continueName);
  const [createdSignIn, setCreatedSignIn] = useState<string | null>(null);
  const [form, setForm] = useState<Form>(() => (continueName ? EMPTY : loadDraft()));
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [saveWarnings, setSaveWarnings] = useState<string[]>([]);

  const types = useQuery({ queryKey: ["sign-in-types"], queryFn: () => get<SignInTypes>("/api/sign-ins/types"), staleTime: Infinity });
  const overview = useQuery({ queryKey: ["overview"], queryFn: () => get<Overview>("/api/overview") });

  // Keep steps 1-2 so closing the page loses nothing. Secrets are never stored.
  useEffect(() => {
    if (!saved) localStorage.setItem(DRAFT_KEY, JSON.stringify(form));
  }, [form, saved]);

  // Fill the settings with the type's defaults the first time a type is shown.
  useEffect(() => {
    if (!types.data) return;
    const schema = types.data[form.type]?.settings;
    if (schema && Object.keys(form.settings).length === 0) {
      setForm((f) => ({ ...f, settings: defaultsFor(fieldsOf(schema)) }));
    }
  }, [types.data, form.type, form.settings]);

  const update = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));

  const useSample = (sample: ServerIn) => {
    if (!types.data) return;
    const signIn = sample.sign_in;
    const type = (signIn?.type ?? "none") as SignInType;
    const defaults = defaultsFor(fieldsOf(types.data[type].settings));
    setForm({
      ...EMPTY,
      url: sample.url,
      name: sample.name,
      nameTouched: true,
      title: sample.title ?? "",
      owner: sample.owner ?? "",
      allow_http: Boolean(sample.allow_http),
      mode: (signIn?.mode ?? "none") as Form["mode"],
      signInName: signIn?.name ?? "",
      type,
      settings: mergeDeep(defaults, (signIn?.settings as Record<string, unknown>) ?? {}),
    });
    setSecrets({ ...(signIn?.secrets ?? {}) });
  };

  const save = useMutation({
    mutationFn: async () => {
      if (!types.data) throw new Error("The sign-in types are still loading.");
      const fields = fieldsOf(types.data[form.type].settings);
      const body: ServerIn = {
        name: form.name,
        url: form.url.trim(),
        title: form.title,
        owner: form.owner,
        description: "",
        allow_http: form.allow_http,
        host_kind: form.host_kind,
        timeout_s: Number(form.timeout_s) || 30,
        hide_errors: false,
        on_change: form.on_change,
        sign_in:
          form.mode === "new"
            ? {
                mode: "new",
                name: signInNameOf(form),
                type: form.type,
                settings: cleanSettings(fields, form.settings),
                secrets: neededSecrets(secrets, secretKeys(types.data[form.type].secrets, form.settings)),
              }
            : form.mode === "existing"
              ? { mode: "existing", name: form.existing, type: "none", settings: {}, secrets: Object.keys(secrets).length ? secrets : null }
              : { mode: "none", type: "none", settings: {} },
      };
      return post<{ name: string; warnings: string[] }>("/api/servers", body);
    },
    onSuccess: (res) => {
      localStorage.removeItem(DRAFT_KEY);
      setSaved(res.name);
      setSaveWarnings(res.warnings);
      if (form.mode === "new") setCreatedSignIn(signInNameOf(form));
      queryClient.invalidateQueries({ queryKey: ["servers"] });
      // Put the draft in the address, so a reload continues it instead of starting over.
      navigate(`/servers/new?continue=${enc(res.name)}`, { replace: true });
      setStep(3);
    },
  });

  /** Throw the draft away (and the sign-in made with it), keep the form, and go back to step 1. */
  const startOver = useMutation({
    mutationFn: async () => {
      if (!saved) return;
      await del(`/api/servers/${enc(saved)}`);
      if (createdSignIn) await del(`/api/sign-ins/${enc(createdSignIn)}`).catch(() => undefined);
    },
    onSuccess: () => {
      setSaved(null);
      setCreatedSignIn(null);
      navigate("/servers/new", { replace: true });
      queryClient.invalidateQueries({ queryKey: ["servers"] });
      setStep(1);
    },
  });

  const samples = overview.data?.samples ?? [];

  return (
    <>
      <PageHeader
        title={saved ? `Set up ${saved}` : "Add a server"}
        question={saved ? "The draft is saved. You can close this page and continue later from the server list." : "Enter the address, choose how to sign in, press Test. Nothing is used by apps until you switch it on."}
      />
      <Stepper step={step} />
      <Panel strong className="mt-6 p-7">
        {step === 1 && (
          <AddressStep
            form={form}
            update={update}
            samples={samples}
            onSample={useSample}
            localSetup={overview.data?.local_setup ?? false}
            onNext={() => setStep(2)}
          />
        )}
        {step === 2 &&
          (types.data ? (
            <SignInStep
              form={form}
              update={update}
              types={types.data}
              secrets={secrets}
              setSecrets={setSecrets}
              onBack={() => setStep(1)}
              onSave={() => save.mutate()}
              saving={save.isPending}
              error={save.error}
            />
          ) : (
            <>
              <ErrorBox error={types.error} what="Loading the sign-in types" onRetry={() => types.refetch()} />
              {!types.error && <LoadingRows />}
            </>
          ))}
        {step === 3 && saved && (
          <TestStep
            name={saved}
            warnings={saveWarnings}
            onNext={() => setStep(4)}
            onStartOver={createdSignIn ? () => startOver.mutate() : undefined}
            startingOver={startOver.isPending}
            startOverError={startOver.error}
          />
        )}
        {step === 4 && saved && <ToolsStep name={saved} onBack={() => setStep(3)} onNext={() => setStep(5)} />}
        {step === 5 && saved && <AppsStep name={saved} onBack={() => setStep(4)} />}
      </Panel>
    </>
  );
}

function Stepper({ step }: { step: number }) {
  return (
    <ol className="flex items-center gap-3" aria-label="Steps">
      {STEPS.map((label, i) => {
        const n = i + 1;
        const state = n < step ? "done" : n === step ? "current" : "todo";
        return (
          <li key={label} className="flex flex-1 items-center gap-3 last:flex-none" aria-current={state === "current" ? "step" : undefined}>
            <span className="flex items-center gap-2 whitespace-nowrap">
              <span
                className={cx(
                  "grid size-7 place-items-center rounded-full text-[12.5px] font-semibold transition-colors duration-300",
                  state === "done" && "bg-accent text-on-accent",
                  state === "current" && "border-2 border-accent text-accent-ink",
                  state === "todo" && "border border-rule-strong text-muted",
                )}
                aria-hidden="true"
              >
                {state === "done" ? "✓" : n}
              </span>
              <span className={cx("text-[13.5px]", state === "todo" ? "text-muted" : "font-medium text-ink", state !== "current" && "max-sm:sr-only")}>{label}</span>
              <span className="visually-hidden">{state === "done" ? "(done)" : state === "current" ? "(current step)" : ""}</span>
            </span>
            {n < STEPS.length && (
              <span className={cx("connector flex-1", n < step && "done")} aria-hidden="true">
                <i />
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function AddressStep({
  form,
  update,
  samples,
  onSample,
  localSetup,
  onNext,
}: {
  form: Form;
  update: (p: Partial<Form>) => void;
  samples: ServerIn[];
  onSample: (s: ServerIn) => void;
  localSetup: boolean;
  onNext: () => void;
}) {
  const host = hostOf(form.url.trim());
  const urlError =
    form.url && !(/^https?:\/\//.test(form.url.trim()) && host) ? "Enter a full address such as https://tickets.example.com/mcp" : undefined;
  const nameError = form.name && !NAME_RE.test(form.name) ? "Use lowercase letters, digits and single '-', up to 40 characters. No '_': apps see tools as name_tool." : undefined;
  const isHttp = form.url.trim().startsWith("http://");
  const canNext = form.url && !urlError && form.name && !nameError && form.name.length <= 40;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (canNext) onNext();
  };

  return (
    <form onSubmit={submit} className="grid max-w-[720px] gap-5">
      {samples.length > 0 && (
        <Notice tone="info" title="Local setup: sample servers are running">
          <p className="text-[13px] text-muted">Fill the form with one of them, credentials included, to see the whole path in a minute.</p>
          <div className="mt-2.5 flex flex-wrap gap-2">
            {samples.map((s) => (
              <Button key={s.name} variant="quiet" size="sm" onClick={() => onSample(s)}>
                Use sample: {s.title || s.name}
              </Button>
            ))}
          </div>
        </Notice>
      )}
      {localSetup && samples.length === 0 && (
        <Notice tone="info" title="Local setup">
          The sample servers are <code>http://tickets:9001/mcp</code> (client ID and secret) and <code>http://docs:9002/mcp</code> (API key in{" "}
          <code>X-Api-Key</code>). Their credentials are in the compose file.
        </Notice>
      )}
      <Field label="Address of the MCP server" help="The full URL of its MCP endpoint, usually ending in /mcp." error={urlError}>
        {(p) => (
          <Input
            {...p}
            mono
            autoFocus
            placeholder="https://tickets.internal.example.com/mcp"
            value={form.url}
            spellCheck={false}
            onChange={(e) => {
              const url = e.target.value;
              update({ url, ...(form.nameTouched ? {} : { name: suggestName(url) }) });
            }}
          />
        )}
      </Field>
      {LOCAL.has(host) && (
        <Notice tone="warn" title="Inside a container, localhost means the container itself">
          If the gateway runs in a container and the server runs on this computer, use <code>host.containers.internal</code> instead of <code>{host}</code>. Our compose file sets that name up for Podman and Docker.
          <div className="mt-2">
            <Button variant="quiet" size="sm" onClick={() => update({ url: form.url.replace(host, "host.containers.internal") })}>
              Use host.containers.internal
            </Button>
          </div>
        </Notice>
      )}
      {isHttp && (
        <Checkbox
          label="Allow plain HTTP for this host"
          help="The connection isn't encrypted. Fine on a laptop or inside one cluster; use HTTPS everywhere else."
          checked={form.allow_http}
          onChange={(e) => update({ allow_http: e.target.checked })}
        />
      )}
      <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2">
        <Field label="Name" help="Apps see its tools as name_tool, for example tickets_get_ticket." error={nameError}>
          {(p) => <Input {...p} mono value={form.name} maxLength={40} spellCheck={false} onChange={(e) => update({ name: e.target.value, nameTouched: true })} />}
        </Field>
        <Field label="Title" optional>
          {(p) => <Input {...p} value={form.title} placeholder="Ticket server" onChange={(e) => update({ title: e.target.value })} />}
        </Field>
      </div>
      <Field label="Owner" optional help="The team to ask when the server breaks. Errors name them.">
        {(p) => <Input {...p} value={form.owner} placeholder="support-platform" onChange={(e) => update({ owner: e.target.value })} />}
      </Field>
      <Accordion className="rounded-xl border border-rule px-3.5 py-2" summary={<span className="font-medium text-ink">More settings</span>} bodyClassName="grid gap-4 pb-3 pt-3">
        <Field label="Where the server runs" help="Public hosts are outside your network.">
          {(p) => (
            <Select {...p} value={form.host_kind} onChange={(e) => update({ host_kind: e.target.value as Form["host_kind"] })}>
              <option value="internal">Inside our network</option>
              <option value="public">On the public internet</option>
            </Select>
          )}
        </Field>
        <Field label="Time limit per call (seconds)">
          {(p) => <Input {...p} type="number" min={1} max={600} className="max-w-[160px]" value={form.timeout_s} onChange={(e) => update({ timeout_s: Number(e.target.value) })} />}
        </Field>
        <Checkbox
          label="Approve new and changed tools automatically"
          help="Only for a laptop or a test server. Anyone who controls the server could then put any text in front of your apps' models."
          checked={form.on_change === "accept"}
          onChange={(e) => update({ on_change: e.target.checked ? "accept" : "review" })}
        />
      </Accordion>
      <div className="flex justify-end gap-2 border-t border-rule pt-5">
        <Button type="submit" disabled={!canNext}>
          Next: sign-in
        </Button>
      </div>
    </form>
  );
}

function SignInStep({
  form,
  update,
  types,
  secrets,
  setSecrets,
  onBack,
  onSave,
  saving,
  error,
}: {
  form: Form;
  update: (p: Partial<Form>) => void;
  types: SignInTypes;
  secrets: Record<string, string>;
  setSecrets: (s: Record<string, string>) => void;
  onBack: () => void;
  onSave: () => void;
  saving: boolean;
  error: unknown;
}) {
  const existing = useQuery({ queryKey: ["sign-ins"], queryFn: () => get<SignInRow[]>("/api/sign-ins"), enabled: form.mode === "existing" });
  const chosen = existing.data?.find((s) => s.name === form.existing);
  const existingNeedsSecret =
    chosen && (chosen.type === "fixed" || chosen.type === "basic" || ((chosen.settings.extra_headers as HeaderRow[] | undefined) ?? []).some((h) => h.secret));
  // Only the secrets that are sent as they are. A fetched or file token's own
  // secret never reaches the server, and a client certificate's key isn't asked again.
  const tokenType = chosen?.type === "service_token" || chosen?.type === "token_file";
  const existingKeys = chosen
    ? [
        ...(tokenType ? [] : types[chosen.type].secrets),
        ...((chosen.settings.extra_headers as HeaderRow[] | undefined) ?? []).filter((h) => h.secret).map((h) => `header:${h.name}`),
      ]
    : [];

  const signInName = signInNameOf(form);
  const signInNameError =
    !NAME_RE.test(signInName) || signInName.length > 40
      ? form.signInName.trim()
        ? "Use lowercase letters, digits and single '-', up to 40 characters."
        : `The default name ${signInName} is too long. Enter a shorter one.`
      : undefined;

  const changeType = (t: SignInType) => {
    update({ type: t, settings: defaultsFor(fieldsOf(types[t].settings)) });
    setSecrets({});
  };

  const missing = useMemo(() => {
    if (form.mode === "none") return [];
    if (form.mode === "existing") {
      if (!form.existing) return ["a sign-in"];
      return existingNeedsSecret ? existingKeys.filter((k) => !secrets[k]).map(secretNeeded) : [];
    }
    const need: string[] = [];
    if (signInNameError) need.push("a valid sign-in name");
    const s = form.settings;
    if (form.type === "service_token") {
      if (!s.token_url) need.push("the token URL");
      if (!s.client_id) need.push("the client ID");
    }
    if (form.type === "basic" && !s.username) need.push("the username");
    if (form.type === "token_file" && !s.path) need.push("the token file");
    for (const k of secretKeys(types[form.type].secrets, s)) if (!secrets[k]) need.push(secretNeeded(k));
    return need;
  }, [form, secrets, types, existingNeedsSecret, existingKeys, signInNameError]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!missing.length) onSave();
  };

  return (
    <form onSubmit={submit} className="grid max-w-[760px] gap-5">
      <fieldset>
        <legend className="mb-2 text-[13px] font-medium text-ink">Sign-in</legend>
        <div className="flex flex-wrap gap-2" role="radiogroup">
          {(
            [
              ["new", "New sign-in"],
              ["existing", "Use an existing sign-in"],
              ["none", "No sign-in"],
            ] as const
          ).map(([mode, label]) => (
            <label
              key={mode}
              className={cx(
                "flex w-full cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-[13.5px] sm:w-auto has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--focus)]",
                form.mode === mode ? "border-accent bg-accent-soft text-ink" : "border-rule text-muted hover:text-ink",
              )}
            >
              <input type="radio" name="mode" checked={form.mode === mode} onChange={() => update({ mode })} className="accent-[var(--accent)]" />
              {label}
            </label>
          ))}
        </div>
      </fieldset>

      {form.mode === "new" && (
        <>
          <TypePicker value={form.type} onChange={changeType} types={["service_token", "fixed", "basic", "token_file", "none"]} />
          <Field label="Name of the sign-in" optional help="Other servers can reuse it later. Defaults to the server name plus -sign-in." error={signInNameError}>
            {(p) => <Input {...p} mono value={form.signInName} placeholder={`${form.name}-sign-in`} onChange={(e) => update({ signInName: e.target.value })} />}
          </Field>
          <SignInFields types={types} type={form.type} settings={form.settings} onSettings={(settings) => update({ settings })} secrets={secrets} onSecrets={setSecrets} />
          {form.type === "none" && <Notice tone="warn">Without a sign-in, anyone who can reach this address can call the server.</Notice>}
        </>
      )}

      {form.mode === "existing" && (
        <>
          <ErrorBox error={existing.error} what="Loading the sign-ins" />
          {existing.data && existing.data.length === 0 ? (
            <Notice tone="info">There are no sign-ins yet. Choose "New sign-in".</Notice>
          ) : (
            <Field label="Sign-in" help={chosen ? `Used by ${chosen.used_by.join(", ") || "no server yet"}.` : undefined}>
              {(p) => (
                <Select {...p} value={form.existing} onChange={(e) => (update({ existing: e.target.value }), setSecrets({}))}>
                  <option value="">Choose a sign-in</option>
                  {existing.data?.map((s) => (
                    <option key={s.name} value={s.name}>
                      {s.name} ({s.type})
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          )}
          {chosen && chosen.used_by.length > 0 && (
            <Notice tone="warn">This sign-in already opens {chosen.used_by.join(", ")}. Each server that shares it could use its token against the others.</Notice>
          )}
          {existingNeedsSecret &&
            existingKeys.map((k) => (
              <Field key={k} label={k.startsWith("header:") ? `Value of ${k.slice(7)}` : k.replace("_", " ")} help="This secret is sent to the server as it is, so it must be entered again for each new address. It must match the stored one.">
                {(p) => <Input {...p} mono type="password" autoComplete="off" value={secrets[k] ?? ""} onChange={(e) => setSecrets({ ...secrets, [k]: e.target.value })} />}
              </Field>
            ))}
        </>
      )}

      {form.mode === "none" && <Notice tone="warn">Without a sign-in, anyone who can reach this address can call the server. Use this only on a private network.</Notice>}

      <ErrorBox error={error} what="Saving the server" />
      {/* On a phone "Still needed" gets its own line above the buttons; from sm up it sits between them. */}
      <div className="grid gap-3 border-t border-rule pt-5 sm:flex sm:items-center sm:gap-3">
        {missing.length > 0 && (
          <p id="still-needed" className="text-[13px] text-muted sm:order-2 sm:ml-auto sm:text-right">
            Still needed: {missing.join(", ")}
          </p>
        )}
        <div className="flex items-center justify-between gap-2 sm:contents">
          <Button variant="quiet" onClick={onBack} className="sm:order-1">
            Back
          </Button>
          <Button type="submit" edits busy={saving} disabled={missing.length > 0} aria-describedby={missing.length > 0 ? "still-needed" : undefined} className={cx("sm:order-3", missing.length === 0 && "sm:ml-auto")}>
            Save draft and test
          </Button>
        </div>
      </div>
    </form>
  );
}

function TestStep({
  name,
  warnings,
  onNext,
  onStartOver,
  startingOver,
  startOverError,
}: {
  name: string;
  warnings: string[];
  onNext: () => void;
  onStartOver?: () => void;
  startingOver: boolean;
  startOverError: unknown;
}) {
  const queryClient = useQueryClient();
  const server = useQuery({ queryKey: ["server", name], queryFn: () => get<ServerDetail>(`/api/servers/${enc(name)}`) });
  const test = useMutation({
    mutationFn: () => post<TestOut>(`/api/servers/${enc(name)}/test`),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["server", name] });
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
    },
  });
  const [runs, setRuns] = useState(0);
  const run = () => {
    setRuns((r) => r + 1);
    test.mutate();
  };
  // Test once on arrival (the ref keeps StrictMode from testing twice), if this person may run tests.
  const canEdit = useCanEdit();
  const started = useRef(false);
  useEffect(() => {
    if (started.current || !canEdit) return;
    started.current = true;
    run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const host = server.data?.url ? hostOf(server.data.url) : "";
  return (
    <div className="grid max-w-[760px] gap-5">
      <div>
        <h2 className="text-[20px]">Test</h2>
        <p className="mt-1 text-muted">
          The gateway connects to <code className="text-ink">{server.data?.url ?? "…"}</code>, signs in, and lists the tools. Each step shows what worked.
        </p>
      </div>
      {warnings.map((w) => (
        <Notice key={w} tone="warn">
          {w}
        </Notice>
      ))}
      <div aria-live="polite" className="min-h-[120px] rounded-xl border border-rule p-5">
        {test.isPending && (
          <p className="flex items-center gap-2 text-muted">
            <Spinner /> Testing {name}…
          </p>
        )}
        {test.data && (
          <div key={runs}>
            <StepList steps={test.data.steps} />
            {test.data.ok && (
              <p className="mt-4 text-ink">
                Found {test.data.tools.length} tool{test.data.tools.length === 1 ? "" : "s"}
                {test.data.tools.length > 0 && (
                  <>
                    : <span className="font-mono text-[12.5px] text-muted">{test.data.tools.join(", ")}</span>
                  </>
                )}
              </p>
            )}
          </div>
        )}
        <ErrorBox error={test.error} what="Running the test" />
      </div>
      {test.data?.warnings.map((w) => (
        <Notice key={w} tone="warn">
          {w}
        </Notice>
      ))}
      {test.data && !test.data.ok && LOCAL.has(host) && (
        <Notice tone="info" title="Using localhost?">
          Inside a container, <code>localhost</code> is the container itself. Try <code>host.containers.internal</code>.
        </Notice>
      )}
      {test.data && !test.data.ok && (
        <div className="text-[13px] text-muted">
          To change the sign-in's settings or secret, open{" "}
          <Link className="text-accent-ink underline underline-offset-2" to="/sign-ins">
            Sign-ins
          </Link>
          {server.data?.sign_in && (
            <>
              {" "}
              and edit <code>{server.data.sign_in.name}</code>
            </>
          )}
          , then press Test again.
          {onStartOver && <> Or change everything: the draft is deleted and the form keeps what you entered.</>}
          {server.data?.owner && (
            <>
              {" "}
              If the server or its token service refuses, its owner <span className="text-ink">{server.data.owner}</span> can fix it.
            </>
          )}
        </div>
      )}
      <ErrorBox error={startOverError} what="Deleting the draft" />
      <div className="flex items-center justify-between gap-2 border-t border-rule pt-5">
        <div className="flex gap-2">
          {onStartOver && (
            <Button variant="quiet" onClick={onStartOver} busy={startingOver} edits>
              Back to change settings
            </Button>
          )}
          <Button variant="quiet" onClick={run} busy={test.isPending} edits>
            Test again
          </Button>
        </div>
        {test.data?.ok ? (
          <Button onClick={onNext}>Next: tools</Button>
        ) : (
          <Button variant="ghost" onClick={onNext} disabled={test.isPending}>
            Skip for now
          </Button>
        )}
      </div>
    </div>
  );
}

function ToolsStep({ name, onBack, onNext }: { name: string; onBack: () => void; onNext: () => void }) {
  const queryClient = useQueryClient();
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: () => get<Approval[]>("/api/approvals"), refetchInterval: 3000 });
  const server = useQuery({ queryKey: ["server", name], queryFn: () => get<ServerDetail>(`/api/servers/${enc(name)}`), refetchInterval: 3000 });
  const pending = (approvals.data ?? []).filter((a) => a.server === name);
  const approved = (server.data?.tools ?? []).filter((t) => t.state === "approved");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const decide = async (ids: Approval[], action: "approve" | "reject") => {
    setError(null);
    setBusy(ids.length > 1 ? "all" : ids[0].id);
    try {
      for (const a of ids) await post(`/api/approvals/${a.id}/${action}`, action === "approve" ? {} : undefined);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(null);
      queryClient.invalidateQueries({ queryKey: ["approvals"] });
      queryClient.invalidateQueries({ queryKey: ["server", name] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
    }
  };
  const simple = pending.filter((a) => !a.hidden_characters.length && !a.name_problem);

  return (
    <div className="grid gap-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[20px]">Tools</h2>
          <p className="mt-1 max-w-[68ch] text-muted">
            Read each tool's description: it goes straight into your apps' models. Apps see only approved tools, and only those their rules allow.
          </p>
        </div>
        {simple.length > 1 && (
          <Button variant="quiet" onClick={() => decide(simple, "approve")} busy={busy === "all"} edits>
            Approve all {simple.length}
          </Button>
        )}
      </div>
      <ErrorBox error={error ?? approvals.error} what="Deciding on the tool" />
      {approvals.isPending ? (
        <LoadingRows />
      ) : pending.length === 0 && approved.length === 0 ? (
        <Notice tone="info" title="No tools yet">
          The tools appear here once a test succeeds. Go back and press Test again.
        </Notice>
      ) : (
        <ul className="stagger grid gap-2.5">
          {pending.map((a, i) => (
            <li key={a.id} style={{ ["--i" as string]: i }} className="rounded-xl border border-rule p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <code className="font-mono text-[13.5px] font-medium text-ink">{a.exposed_name}</code>
                    {a.may_change_data && <ChangesData />}
                    {a.destructive && <Badge tone="bad">may delete data</Badge>}
                    {a.previous && <Badge tone="info">changed</Badge>}
                  </div>
                  <p className="mt-1.5 whitespace-pre-line text-[13.5px] text-text">{a.definition.description || <span className="text-faint">No description.</span>}</p>
                  {(a.hidden_characters.length > 0 || a.name_problem) && (
                    <p className="mt-2 text-[13px] text-warn">
                      This one needs a closer look.{" "}
                      <Link to="/approvals" className="underline underline-offset-2">
                        Review it on Approvals
                      </Link>
                    </p>
                  )}
                </div>
                {!a.hidden_characters.length && !a.name_problem && (
                  <div className="flex gap-2">
                    <Button variant="quiet" size="sm" onClick={() => decide([a], "reject")} disabled={!!busy} edits>
                      Keep hidden
                    </Button>
                    <Button size="sm" onClick={() => decide([a], "approve")} busy={busy === a.id} disabled={!!busy && busy !== a.id} edits>
                      Approve
                    </Button>
                  </div>
                )}
              </div>
            </li>
          ))}
          {approved.map((t) => (
            <li key={t.id} className="flex items-center gap-3 rounded-xl border border-rule px-4 py-3">
              <code className="font-mono text-[13.5px] text-ink">{t.exposed_name}</code>
              <Badge tone="ok">approved</Badge>
              {t.may_change_data && <ChangesData />}
            </li>
          ))}
        </ul>
      )}
      <div className="flex justify-between gap-2 border-t border-rule pt-5">
        <Button variant="quiet" onClick={onBack}>
          Back
        </Button>
        <Button onClick={onNext}>{pending.length ? "Decide later, continue" : "Next: apps"}</Button>
      </div>
    </div>
  );
}

function AppsStep({ name, onBack }: { name: string; onBack: () => void }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const server = useQuery({ queryKey: ["server", name], queryFn: () => get<ServerDetail>(`/api/servers/${enc(name)}`) });
  const switchOn = useMutation({
    mutationFn: () => patch(`/api/servers/${enc(name)}`, { state: "on" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["server", name] });
      queryClient.invalidateQueries({ queryKey: ["servers"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
    },
  });
  const on = server.data?.state === "on";
  return (
    <div className="grid max-w-[720px] gap-5">
      <div>
        <h2 className="text-[20px]">Switch it on and give it to an app</h2>
        <p className="mt-1 text-muted">A draft is invisible to apps. Switch it on, then create an app that may use its tools.</p>
      </div>
      <div className="flex items-center justify-between gap-4 rounded-xl border border-rule p-4">
        <div>
          <p className="font-medium text-ink">{on ? `${name} is on` : `${name} is a draft`}</p>
          <p className="text-[13px] text-muted">{on ? "Apps whose rules allow its approved tools can call them now." : "Nothing can call it yet."}</p>
        </div>
        {on ? (
          <Badge tone="ok">on</Badge>
        ) : (
          <Button onClick={() => switchOn.mutate()} busy={switchOn.isPending} edits>
            Switch on
          </Button>
        )}
      </div>
      <ErrorBox error={switchOn.error} what="Switching the server on" />
      {server.data && server.data.tools_approved === 0 && (
        <Notice tone="warn">No tool of {name} is approved yet, so apps would see nothing. Go back to approve its tools.</Notice>
      )}
      <div className="flex flex-wrap justify-between gap-2 border-t border-rule pt-5">
        <Button variant="quiet" onClick={onBack}>
          Back
        </Button>
        <div className="flex gap-2">
          <ButtonLink variant="quiet" to={`/servers/${enc(name)}`}>
            Open the server page
          </ButtonLink>
          <Button onClick={() => navigate(`/apps/new?server=${enc(name)}`)} disabled={!on} edits>
            Create an app
          </Button>
        </div>
      </div>
    </div>
  );
}

