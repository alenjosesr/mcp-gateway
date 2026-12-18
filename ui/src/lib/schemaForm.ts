/**
 * Builds sign-in forms from the JSON schema of each type's settings model
 * (GET /api/sign-ins/types, ADR section 15: "Sign-in forms are generated from
 * each type's settings model"). The schema gives the fields, types and defaults;
 * this file adds readable labels and decides which fields are shown up front.
 *
 * Try it builds a tool's arguments form from the same reading of a schema
 * (`argFields`), without the sign-in labels, and turns it into JSON
 * (`argsFromForm`).
 */
import type { JsonSchema, SignInType } from "../api/types";
import { humanize } from "./format";

export type FieldKind = "string" | "text" | "integer" | "boolean" | "enum" | "object" | "map" | "headers";

export interface FieldSpec {
  key: string;
  path: string;
  kind: FieldKind;
  label: string;
  help?: string;
  required: boolean;
  nullable: boolean;
  options?: { value: string; label: string }[];
  /** The schema's own enum values, which may be numbers or true/false. */
  enumValues?: unknown[];
  children?: FieldSpec[];
  defaultValue: unknown;
  min?: number;
  max?: number;
}

/** Labels people understand, by dotted path. Anything missing falls back to the schema title. */
export const LABELS: Record<string, string> = {
  token_url: "Token URL",
  client_id: "Client ID",
  send_credentials: "How the gateway proves who it is",
  credential_names: "Names of the ID and secret fields",
  "credential_names.id": "Client ID field or header",
  "credential_names.secret": "Secret field or header",
  method: "HTTP method",
  grant_type: "Grant type",
  extra_fields: "Extra fields sent to the token service",
  send_resource: "Send the MCP resource field (RFC 8707)",
  response: "Where things are in the token service's answer",
  "response.token": "Token",
  "response.expires_in": "Lifetime in seconds",
  "response.expires_in_ms": "Lifetime in milliseconds",
  "response.expires_at": "Expiry time",
  default_lifetime_s: "Lifetime when the answer has none (seconds)",
  attach: "How the token is sent to the server",
  "attach.header": "Header",
  "attach.prefix": "Text before the token",
  new_token_cancels_old: "Each new token cancels the previous one",
  header: "Header",
  prefix: "Text before the value",
  username: "Username",
  extra_headers: "Extra headers",
  ca_pem: "Company CA certificate (PEM)",
  client_cert_pem: "Client certificate (PEM)",
  client_cert_file: "Client certificate file",
  client_key_file: "Client key file",
  path: "Token file",
  signing_alg: "Signing algorithm",
  key_id: "Key ID (kid)",
};

export const HELP: Record<string, string> = {
  token_url: "Where the gateway gets a token, for example https://tokens.example.com/oauth/token",
  send_credentials: "Most OAuth services take the secret in an HTTP Basic header. In-house token services often use custom headers.",
  "response.token": "Dotted path, for example access_token or data.token",
  prefix: "Leave empty for API keys sent as the bare value.",
  "attach.prefix": "Usually \"Bearer \" with a trailing space.",
  grant_type: "Leave empty for services that don't use OAuth grant types.",
  send_resource: "Tells the token service which server the token is for. Switch it off if the service rejects unknown fields.",
  new_token_cancels_old: "Switch on if fetching a token makes the previous one stop working.",
  extra_fields: "Sent with the token request, such as scope.",
  path: "A file in the gateway's secrets folder (MCPGW_SECRETS_DIR, usually /run/secrets/mcpgw), for example tickets/token. The platform replaces it; the gateway reads it again when it changes.",
  client_cert_pem: "For servers that check who connects (mTLS). Paste the certificate; its own private key goes in the next field.",
  client_cert_file: "Or a file in the secrets folder that your platform keeps up to date, for example tickets/tls.crt. Leave empty when you paste the certificate.",
  client_key_file: "The private key file next to it, for example tickets/tls.key.",
  signing_alg: "RS256 for an RSA key, ES256 for an EC key on P-256.",
  key_id: "Only if the token service asks which key signed the assertion.",
};

/** Order of the fields in "More settings": the ones people change most come first. */
export const ORDER = [
  "send_credentials", "signing_alg", "key_id", "credential_names", "response", "attach", "grant_type", "extra_fields",
  "method", "send_resource", "default_lifetime_s", "new_token_cancels_old", "extra_headers", "ca_pem",
  "client_cert_pem", "client_cert_file", "client_key_file",
];

export function byOrder(a: FieldSpec, b: FieldSpec): number {
  const ia = ORDER.indexOf(a.key);
  const ib = ORDER.indexOf(b.key);
  return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
}

const OPTION_LABELS: Record<string, Record<string, string>> = {
  send_credentials: {
    basic: "Client secret in an HTTP Basic header",
    form: "Client secret in form fields",
    json: "Client secret in a JSON body",
    headers: "Client secret in custom headers",
    query: "Client secret in the URL query (ends up in logs)",
    private_key_jwt: "Signed with a private key (private_key_jwt, no shared secret)",
  },
};

/** Fields shown before "More settings"; everything else goes in the accordion. */
export const PRIMARY: Record<SignInType, string[]> = {
  none: [],
  fixed: ["header", "prefix"],
  basic: ["username"],
  service_token: ["token_url", "client_id", "send_credentials"],
  token_file: ["path", "header", "prefix"],
};

/**
 * Where each field goes for the settings as they are now. A choice sits next
 * to the fields it changes, and fields that do nothing are left out:
 *
 * - `primary`: before the secrets. For a token service this ends with how the
 *   gateway proves who it is, because that choice decides the secret asked
 *   for right below it (a client secret, or a private key).
 * - `afterSecrets`: right under the secrets: the signing algorithm and key ID,
 *   which only a signed assertion uses, or the header names, which custom
 *   headers almost always need changed.
 * - `hidden`: dotted paths not shown. HTTP Basic uses no field names; a
 *   signed assertion sends no secret, so it has no secret field name.
 * - `secretAfter`: a secret shown right after a field in "More settings":
 *   a pasted client certificate's private key goes under the certificate.
 */
export function layout(type: SignInType, settings: Record<string, unknown> | undefined) {
  const send = settings?.send_credentials;
  const signed = type === "service_token" && send === "private_key_jwt";
  const afterSecrets = signed ? ["signing_alg", "key_id"] : type === "service_token" && send === "headers" ? ["credential_names"] : [];
  const hidden = new Set<string>();
  if (type === "service_token") {
    if (!signed) hidden.add("signing_alg").add("key_id");
    if (send === "basic" || send === undefined) hidden.add("credential_names");
    if (signed) hidden.add("credential_names.secret");
  }
  return { primary: PRIMARY[type], afterSecrets, hidden, secretAfter: { client_key: "client_cert_pem" } as Record<string, string> };
}

/** The help under "How the gateway proves who it is" for the current choice. */
export function sendHelp(send: unknown): string {
  return send === "private_key_jwt"
    ? "No shared secret travels: the gateway signs a short assertion with the private key below, and the token service checks it with your public key."
    : HELP.send_credentials;
}

export const SECRET_LABELS: Record<string, { label: string; help?: string }> = {
  client_secret: { label: "Client secret" },
  value: { label: "Value", help: "The API key or token itself." },
  password: { label: "Password" },
  private_key: {
    label: "Private key (PEM)",
    help: "Signs a short assertion for each token request; the token service checks it with your public key. Stored encrypted. Nobody can read it back.",
  },
  client_key: { label: "Client certificate's private key (PEM)", help: "The key that belongs to the certificate above, not a signing key. Stored encrypted. Nobody can read it back, including you." },
};

/** "the client secret", "the value of X-Api-Key": a missing secret in "Still needed". */
export function secretNeeded(key: string): string {
  if (key.startsWith("header:")) return `the value of ${key.slice(7)}`;
  const label = SECRET_LABELS[key]?.label.replace(/ \(PEM\)$/, "") ?? key.replaceAll("_", " ");
  return `the ${label.charAt(0).toLowerCase()}${label.slice(1)}`;
}

/** Secrets that are PEM text: typed into a text area, because a one-line field drops line breaks. */
export const MULTILINE_SECRETS = new Set(["private_key", "client_key"]);

export const TYPE_LABELS: Record<SignInType, { label: string; help: string }> = {
  service_token: {
    label: "Client ID and secret",
    help: "The gateway gets a token from a token service and renews it before it expires.",
  },
  fixed: { label: "API key or fixed token", help: "The same header goes with every request." },
  basic: { label: "Username and password", help: "HTTP Basic." },
  token_file: {
    label: "Token file from the platform",
    help: "A token your platform puts in a file and replaces, such as a Kubernetes service account token.",
  },
  none: { label: "No sign-in", help: "Only for servers on a private network." },
};

function resolveRef(schema: JsonSchema, root: JsonSchema): JsonSchema {
  if (schema.$ref) {
    const name = schema.$ref.split("/").pop() ?? "";
    return { ...(root.$defs?.[name] ?? {}), ...schema, $ref: undefined };
  }
  return schema;
}

/** Unwrap `anyOf: [X, null]` into X with a nullable flag. */
export function unwrap(schema: JsonSchema, root: JsonSchema): { schema: JsonSchema; nullable: boolean } {
  let s = resolveRef(schema, root);
  let nullable = false;
  if (s.anyOf) {
    const notNull = s.anyOf.filter((x) => x.type !== "null");
    nullable = notNull.length < s.anyOf.length;
    if (notNull.length === 1) {
      s = { ...resolveRef(notNull[0], root), title: s.title, description: s.description, default: s.default };
    }
  }
  return { schema: s, nullable };
}

function kindOf(key: string, s: JsonSchema, root: JsonSchema): FieldKind {
  if (s.enum) return "enum";
  if (s.type === "boolean") return "boolean";
  if (s.type === "integer" || s.type === "number") return "integer";
  if (s.type === "array") return "headers";
  if (s.type === "object" && s.properties) return "object";
  if (s.type === "object") return "map";
  if (key === "ca_pem" || key === "client_cert_pem") return "text";
  void root;
  return "string";
}

/** Readable names for a form's fields, by dotted path, and fields to leave out. */
export interface Names {
  labels: Record<string, string>;
  help: Record<string, string>;
  options: Record<string, Record<string, string>>;
  skip: Set<string>;
}

/** Sign-in settings: our labels, and the type is chosen separately. */
const SIGN_IN_NAMES: Names = { labels: LABELS, help: HELP, options: OPTION_LABELS, skip: new Set(["type"]) };

export function fieldsOf(schema: JsonSchema, root: JsonSchema = schema, prefix = "", names: Names = SIGN_IN_NAMES): FieldSpec[] {
  const required = new Set(schema.required ?? []);
  const out: FieldSpec[] = [];
  for (const [key, raw] of Object.entries(schema.properties ?? {})) {
    if (!prefix && names.skip.has(key)) continue;
    const path = prefix ? `${prefix}.${key}` : key;
    const { schema: s, nullable } = unwrap(raw, root);
    const kind = kindOf(key, s, root);
    const spec: FieldSpec = {
      key,
      path,
      kind,
      label: names.labels[path] ?? (s.title ? humanize(s.title) : humanize(key)),
      help: names.help[path] ?? s.description,
      required: required.has(key),
      nullable,
      defaultValue: s.default,
      min: s.minimum,
      max: s.maximum,
    };
    if (kind === "enum") {
      spec.options = (s.enum ?? []).map((v) => ({
        value: String(v),
        label: names.options[path]?.[String(v)] ?? String(v),
      }));
      spec.enumValues = s.enum;
    }
    if (kind === "object") spec.children = fieldsOf(s, root, path, names);
    out.push(spec);
  }
  return out;
}

/** Default settings for a type, as the backend would fill them in. */
export function defaultsFor(fields: FieldSpec[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) {
    if (f.kind === "object") out[f.key] = defaultsFor(f.children ?? []);
    else if (f.kind === "headers") out[f.key] = [];
    else if (f.kind === "map") out[f.key] = {};
    else if (f.defaultValue !== undefined) out[f.key] = f.defaultValue;
    else out[f.key] = f.kind === "boolean" ? false : "";
  }
  return out;
}

/** Turn form values into what the backend expects: empty nullable fields become null. */
export function cleanSettings(fields: FieldSpec[], value: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) {
    const v = value?.[f.key];
    if (f.kind === "object") {
      out[f.key] = cleanSettings(f.children ?? [], (v as Record<string, unknown>) ?? {});
    } else if (f.kind === "integer") {
      if (v === "" || v === null || v === undefined) {
        if (f.defaultValue !== undefined) out[f.key] = f.defaultValue;
      } else out[f.key] = Number(v);
    } else if (f.kind === "string" || f.kind === "text") {
      const s = typeof v === "string" ? v : v == null ? "" : String(v);
      if (s === "" && f.nullable) out[f.key] = null;
      else if (s === "" && !f.required && f.defaultValue === undefined) continue;
      else out[f.key] = s;
    } else if (f.kind === "headers") {
      out[f.key] = ((v as HeaderRow[]) ?? [])
        .filter((h) => h.name.trim())
        .map((h) => ({ name: h.name.trim(), secret: h.secret, value: h.secret ? null : h.value ?? "" }));
    } else if (v !== undefined) {
      out[f.key] = v;
    }
  }
  return out;
}

export interface HeaderRow {
  name: string;
  secret: boolean;
  value: string | null;
}

/**
 * Secret inputs a sign-in needs: its type's secret fields plus one per secret
 * extra header. Mirrors `secret_fields` in sign_in/types.py: a signed assertion
 * needs a private key instead of a client secret, and a pasted client
 * certificate needs its key.
 */
export function secretKeys(typeSecrets: string[], settings: Record<string, unknown> | undefined): string[] {
  let own = typeSecrets;
  if (settings?.send_credentials === "private_key_jwt") own = ["private_key"];
  if (typeof settings?.client_cert_pem === "string" && settings.client_cert_pem.trim()) own = [...own, "client_key"];
  const headers = (settings?.extra_headers as HeaderRow[] | undefined) ?? [];
  return [...own, ...headers.filter((h) => h.secret && h.name.trim()).map((h) => `header:${h.name.trim()}`)];
}

/** Merge stored settings over the defaults, so the form shows what is saved. */
export function mergeDeep(base: Record<string, unknown>, over: Record<string, unknown> | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = { ...base };
  for (const [k, v] of Object.entries(over ?? {})) {
    if (v && typeof v === "object" && !Array.isArray(v) && base[k] && typeof base[k] === "object" && !Array.isArray(base[k])) {
      out[k] = mergeDeep(base[k] as Record<string, unknown>, v as Record<string, unknown>);
    } else if (v === null && (typeof base[k] === "string" || base[k] === null)) {
      out[k] = "";
    } else {
      out[k] = v;
    }
  }
  return out;
}

// -- tool arguments (Try it) ---------------------------------------------------------

/** A tool's own words: the schema's titles and descriptions, nothing of ours. */
const TOOL_NAMES: Names = { labels: {}, help: {}, options: {}, skip: new Set() };

/** The fields of a tool's input schema. Objects and lists are typed as JSON. */
export function argFields(schema: JsonSchema): FieldSpec[] {
  return fieldsOf(schema, schema, "", TOOL_NAMES);
}

/** Fields the form types as JSON text: objects, maps and lists. */
export function isJsonField(f: FieldSpec): boolean {
  return f.kind === "object" || f.kind === "map" || f.kind === "headers";
}

/** Starting values: each field's default, as the form shows it (text for inputs). */
export function argDefaults(fields: FieldSpec[]): Record<string, string> {
  return formFromArgs(fields, Object.fromEntries(fields.filter((f) => f.defaultValue !== undefined).map((f) => [f.key, f.defaultValue])));
}

/** Arguments as the form shows them, for switching from the JSON editor back to the form. */
export function formFromArgs(fields: FieldSpec[], args: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const f of fields) {
    const v = args[f.key];
    if (v === undefined || v === null) out[f.key] = "";
    else if (isJsonField(f)) out[f.key] = JSON.stringify(v, null, 2);
    else out[f.key] = String(v);
  }
  return out;
}

/**
 * Form values to the arguments sent to the tool. An empty optional field is
 * left out, so the tool's own default applies; numbers, true/false and JSON
 * fields are read into their types. `errors` names fields that can't be read.
 */
export function argsFromForm(fields: FieldSpec[], values: Record<string, string>): { args: Record<string, unknown>; errors: Record<string, string> } {
  const args: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const f of fields) {
    const raw = values[f.key] ?? "";
    if (raw.trim() === "") {
      if (f.required && f.kind !== "string" && f.kind !== "text") errors[f.key] = "Required";
      else if (f.required) args[f.key] = raw;
      continue;
    }
    if (f.kind === "integer") {
      const n = Number(raw);
      if (Number.isNaN(n)) errors[f.key] = "Enter a number";
      else args[f.key] = n;
    } else if (f.kind === "boolean") {
      args[f.key] = raw === "true";
    } else if (isJsonField(f)) {
      try {
        args[f.key] = JSON.parse(raw);
      } catch {
        errors[f.key] = "This isn't valid JSON";
      }
    } else if (f.kind === "enum") {
      // Enum values may be numbers or true/false: send the schema's own value.
      const match = f.enumValues?.find((e) => String(e) === raw);
      args[f.key] = match === undefined ? raw : match;
    } else {
      args[f.key] = raw;
    }
  }
  return { args, errors };
}
