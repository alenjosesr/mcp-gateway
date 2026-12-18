/**
 * The sign-in form, generated from the JSON schema of each type
 * (GET /api/sign-ins/types). Primary fields up front, the rest in a
 * "More settings" accordion. Secrets are write-only: they are typed here and
 * sent once, never shown back.
 */
import { useState } from "react";
import type { SignInType, SignInTypes } from "../api/types";
import { Accordion } from "./ui/overlay";
import { Button, Checkbox, cx, Field, Input, Select, Textarea } from "./ui/primitives";
import {
  byOrder,
  fieldsOf,
  layout,
  MULTILINE_SECRETS,
  SECRET_LABELS,
  secretKeys,
  sendHelp,
  TYPE_LABELS,
  type FieldSpec,
  type HeaderRow,
} from "../lib/schemaForm";

type Values = Record<string, unknown>;

export function TypePicker({ value, onChange, types }: { value: SignInType; onChange: (t: SignInType) => void; types: SignInType[] }) {
  return (
    <fieldset>
      <legend className="mb-2 text-[13px] font-medium text-ink">How does the gateway sign in to this server?</legend>
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        {types.map((t) => {
          const selected = value === t;
          return (
            <label
              key={t}
              className={cx(
                "flex cursor-pointer items-start gap-3 rounded-xl border p-3.5 transition-colors has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--focus)]",
                selected ? "border-accent bg-accent-soft" : "border-rule hover:border-rule-strong",
              )}
            >
              <input type="radio" name="sign-in-type" value={t} checked={selected} onChange={() => onChange(t)} className="mt-1 accent-[var(--accent)]" />
              <span>
                <span className="block font-medium text-ink">{TYPE_LABELS[t].label}</span>
                <span className="block text-[12.5px] text-muted">{TYPE_LABELS[t].help}</span>
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

export function SignInFields({
  types,
  type,
  settings,
  onSettings,
  secrets,
  onSecrets,
  secretsOptional,
  secretsHelp,
}: {
  types: SignInTypes;
  type: SignInType;
  settings: Values;
  onSettings: (v: Values) => void;
  secrets: Record<string, string>;
  onSecrets: (v: Record<string, string>) => void;
  secretsOptional?: boolean;
  secretsHelp?: string;
}) {
  const schema = types[type]?.settings;
  if (!schema) return null;
  const place = layout(type, settings);
  const visible = (f: FieldSpec): FieldSpec | null => {
    if (place.hidden.has(f.path)) return null;
    if (f.key === "send_credentials") return { ...f, help: sendHelp(settings.send_credentials) };
    if (f.key === "credential_names" && settings.send_credentials === "private_key_jwt")
      return { ...f, label: "Name of the client ID field", children: f.children?.filter((c) => !place.hidden.has(c.path)) };
    return f.children ? { ...f, children: f.children.filter((c) => !place.hidden.has(c.path)) } : f;
  };
  const fields = fieldsOf(schema)
    .map(visible)
    .filter((f): f is FieldSpec => f !== null);
  const pick = (keys: string[]) => keys.map((k) => fields.find((f) => f.key === k)).filter((f): f is FieldSpec => !!f);
  const primary = pick(place.primary);
  const afterSecrets = pick(place.afterSecrets);
  const rest = fields.filter((f) => !place.primary.includes(f.key) && !place.afterSecrets.includes(f.key)).sort(byOrder);
  const keys = secretKeys(types[type].secrets, settings);
  const [laterKeys, topKeys] = [keys.filter((k) => place.secretAfter[k]), keys.filter((k) => !place.secretAfter[k])];
  const set = (key: string, v: unknown) => onSettings({ ...settings, [key]: v });
  const secret = (k: string) => (
    <SecretInput
      key={k}
      name={k}
      value={secrets[k] ?? ""}
      optional={secretsOptional}
      help={secretsHelp}
      onChange={(v) => {
        const next = { ...secrets };
        if (v) next[k] = v;
        else delete next[k];
        onSecrets(next);
      }}
    />
  );
  const field = (f: FieldSpec) => [
    <FieldInput key={f.path} spec={f} value={settings[f.key]} onChange={(v) => set(f.key, v)} />,
    ...laterKeys.filter((k) => place.secretAfter[k] === f.key).map(secret),
  ];

  return (
    <div className="grid gap-4">
      {primary.map(field)}
      {topKeys.map(secret)}
      {afterSecrets.map(field)}
      {rest.length > 0 && (
        <Accordion
          className="rounded-xl border border-rule px-3.5 py-2"
          summary={
            <span>
              <span className="font-medium text-ink">More settings</span>
              <span className="ml-2 text-[12.5px] text-muted">
                {type === "service_token" ? "field names, where the token is in the answer, extra headers, certificates" : "extra headers, certificates"}
              </span>
            </span>
          }
          bodyClassName="grid gap-4 pb-3 pt-3"
        >
          {rest.map(field)}
        </Accordion>
      )}
    </div>
  );
}

export function SecretInput({
  name,
  value,
  onChange,
  optional,
  help,
}: {
  name: string;
  value: string;
  onChange: (v: string) => void;
  optional?: boolean;
  help?: string;
}) {
  const [show, setShow] = useState(false);
  const meta = name.startsWith("header:")
    ? { label: `Value of the secret header ${name.slice(7)}` }
    : SECRET_LABELS[name] ?? { label: name };
  if (MULTILINE_SECRETS.has(name)) {
    return (
      <Field label={meta.label} optional={optional} help={help ?? meta.help ?? "Stored encrypted. Nobody can read it back, including you."}>
        {(p) => <Textarea {...p} mono autoComplete="off" spellCheck={false} value={value} onChange={(e) => onChange(e.target.value)} placeholder="-----BEGIN PRIVATE KEY-----" />}
      </Field>
    );
  }
  return (
    <Field label={meta.label} optional={optional} help={help ?? meta.help ?? "Stored encrypted. Nobody can read it back, including you."}>
      {(p) => (
        <div className="flex gap-2">
          <Input {...p} mono type={show ? "text" : "password"} autoComplete="off" spellCheck={false} value={value} onChange={(e) => onChange(e.target.value)} />
          <Button variant="quiet" onClick={() => setShow(!show)} aria-pressed={show} aria-label={show ? `Hide ${meta.label}` : `Show ${meta.label}`}>
            {show ? "Hide" : "Show"}
          </Button>
        </div>
      )}
    </Field>
  );
}

function FieldInput({ spec, value, onChange }: { spec: FieldSpec; value: unknown; onChange: (v: unknown) => void }) {
  const mono = spec.kind === "string" && /url|header|prefix|token|id|secret|expires|grant|name/.test(spec.path);
  switch (spec.kind) {
    case "boolean":
      return <Checkbox label={spec.label} help={spec.help} checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} />;
    case "enum":
      return (
        <Field label={spec.label} help={spec.help}>
          {(p) => (
            <Select {...p} value={String(value ?? spec.defaultValue ?? "")} onChange={(e) => onChange(e.target.value)}>
              {spec.options?.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      );
    case "integer":
      return (
        <Field label={spec.label} help={spec.help}>
          {(p) => <Input {...p} type="number" min={spec.min} max={spec.max} value={value === null || value === undefined ? "" : String(value)} onChange={(e) => onChange(e.target.value)} className="max-w-[200px]" />}
        </Field>
      );
    case "text":
      return (
        <Field label={spec.label} help={spec.help} optional={!spec.required}>
          {(p) => <Textarea {...p} mono spellCheck={false} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} placeholder="-----BEGIN CERTIFICATE-----" />}
        </Field>
      );
    case "object":
      return (
        <fieldset className="grid gap-3 rounded-xl border border-rule p-3.5">
          <legend className="px-1 text-[13px] font-medium text-ink">{spec.label}</legend>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {spec.children?.map((c) => (
              <FieldInput
                key={c.path}
                spec={c}
                value={(value as Values | undefined)?.[c.key]}
                onChange={(v) => onChange({ ...((value as Values) ?? {}), [c.key]: v })}
              />
            ))}
          </div>
        </fieldset>
      );
    case "map":
      return <MapInput label={spec.label} help={spec.help} value={(value as Record<string, string>) ?? {}} onChange={onChange} />;
    case "headers":
      return <HeadersInput label={spec.label} value={(value as HeaderRow[]) ?? []} onChange={onChange} />;
    default:
      return (
        <Field label={spec.label} help={spec.help} optional={!spec.required && spec.nullable}>
          {(p) => <Input {...p} mono={mono} spellCheck={false} value={value === null || value === undefined ? "" : String(value)} onChange={(e) => onChange(e.target.value)} required={spec.required} />}
        </Field>
      );
  }
}

function MapInput({ label, help, value, onChange }: { label: string; help?: string; value: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  const [rows, setRows] = useState<[string, string][]>(() => Object.entries(value));
  const push = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k.trim())));
  };
  return (
    <fieldset className="grid gap-2">
      <legend className="mb-1 text-[13px] font-medium text-ink">{label}</legend>
      {help && <p className="-mt-1 text-[12.5px] text-muted">{help}</p>}
      {rows.map(([k, v], i) => (
        <div key={i} className="flex gap-2">
          <Input mono aria-label={`${label}: name ${i + 1}`} placeholder="name" value={k} onChange={(e) => push(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))} />
          <Input mono aria-label={`${label}: value ${i + 1}`} placeholder="value" value={v} onChange={(e) => push(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))} />
          <Button variant="ghost" onClick={() => push(rows.filter((_, j) => j !== i))} aria-label={`Remove ${k || "row"}`}>
            Remove
          </Button>
        </div>
      ))}
      <div>
        <Button variant="quiet" size="sm" onClick={() => push([...rows, ["", ""]])}>
          Add a field
        </Button>
      </div>
    </fieldset>
  );
}

function HeadersInput({ label, value, onChange }: { label: string; value: HeaderRow[]; onChange: (v: HeaderRow[]) => void }) {
  const update = (i: number, patch: Partial<HeaderRow>) => onChange(value.map((h, j) => (j === i ? { ...h, ...patch } : h)));
  return (
    <fieldset className="grid gap-2">
      <legend className="mb-1 text-[13px] font-medium text-ink">{label}</legend>
      <p className="-mt-1 text-[12.5px] text-muted">Sent with every request, for servers that want an API key as well as a token. Secret values are asked for above.</p>
      {value.map((h, i) => (
        <div key={i} className="flex items-center gap-2">
          <Input mono aria-label={`Header ${i + 1} name`} placeholder="X-Api-Key" value={h.name} onChange={(e) => update(i, { name: e.target.value })} />
          <Input mono aria-label={`Header ${i + 1} value`} placeholder={h.secret ? "asked for above" : "value"} disabled={h.secret} value={h.secret ? "" : h.value ?? ""} onChange={(e) => update(i, { value: e.target.value })} />
          <Checkbox label="Secret" checked={h.secret} onChange={(e) => update(i, { secret: e.target.checked, value: null })} className="flex-none" />
          <Button variant="ghost" onClick={() => onChange(value.filter((_, j) => j !== i))} aria-label={`Remove header ${h.name || i + 1}`}>
            Remove
          </Button>
        </div>
      ))}
      <div>
        <Button variant="quiet" size="sm" onClick={() => onChange([...value, { name: "", secret: true, value: null }])}>
          Add a header
        </Button>
      </div>
    </fieldset>
  );
}
