/**
 * Hand-written response types. Many endpoints return plain dicts, which the
 * generated `schema.d.ts` types as `Record<string, unknown>`; these match the
 * Python in src/mcpgw/api/*.py. Request bodies come from the generated schema.
 */
import type { components } from "./schema";

export type ServerIn = components["schemas"]["ServerIn"];
export type SignInChoice = components["schemas"]["SignInChoice"];
export type ServerPatch = components["schemas"]["ServerPatch"];
export type TestOut = components["schemas"]["TestOut"];
export type StepOut = components["schemas"]["StepOut"];
export type AppIn = components["schemas"]["AppIn"];
export type RuleIn = components["schemas"]["RuleIn"];
export type AuthState = components["schemas"]["AuthState"];
export type LogoutOut = components["schemas"]["LogoutOut"];

/** Company login for the console and for apps (src/mcpgw/api/system.py, `_company_login`). */
export interface CompanyLoginStatus {
  issuer: string | null;
  preset: string | null;
  /** /mcp accepts company tokens (MCPGW_OIDC_ISSUER). */
  apps: boolean;
  /** People sign in to the console with it (MCPGW_UI_OIDC_CLIENT_ID). */
  console: boolean;
  name: string | null;
  client_id: string | null;
  admin_groups: string[];
  viewer_groups: string[];
  /** Whether the login's discovery document can be read now; null when console login is off. */
  answers: boolean | null;
}

export type ISODate = string;
export type SignInType = "none" | "fixed" | "basic" | "service_token" | "token_file";

export interface ServerSummary {
  name: string;
  title: string;
  description: string;
  owner: string;
  /** "off" is an admin's switch; "pruned" means no longer in its source's files. */
  state: "draft" | "on" | "off" | "pruned";
  source: string;
  url: string | null;
  status: "new" | "up" | "down" | "sign_in_failed" | string;
  last_check_at: ISODate | null;
  last_ok_at: ISODate | null;
  last_error: string | null;
  protocol: string | null;
  server_version: string | null;
  sign_in: { name: string; type: SignInType } | null;
  timeout_s: number;
  max_in_flight: number;
  hide_errors: boolean;
  on_change: "review" | "accept";
  tools_approved: number;
  tools_pending: number;
}

export interface ServerTool {
  id: string;
  name: string;
  exposed_name: string;
  state: "pending" | "approved" | "rejected";
  offered: boolean;
  description: string;
  may_change_data: boolean;
  destructive: boolean;
  decided_by: string | null;
  decided_at: ISODate | null;
}

export interface TokenState {
  expires_at: ISODate | null;
  failures: number;
  last_error: string | null;
  next_attempt_at: ISODate | null;
}

export interface ServerDetail extends ServerSummary {
  problem: string | null;
  tools: ServerTool[];
  apps: { name: string; tools: string[] | "all-approved" }[];
  token: TokenState | null;
}

export interface Approval {
  id: string;
  server: string;
  tool: string;
  exposed_name: string;
  first_seen_at: ISODate;
  definition: ToolDefinition;
  previous: ToolDefinition | null;
  hidden_characters: { where: string; code: string; name: string }[];
  may_change_data: boolean;
  destructive: boolean;
  apps: string[];
  name_problem: string | null;
  /** Set when a pipeline proposed it before a rollout (`mcpgw propose`). */
  proposed_by?: string | null;
  /** Ways the new input schema may refuse what the approved one accepted. */
  refuses_old_inputs?: string[];
}

export interface ToolDefinition {
  name?: string;
  title?: string;
  description?: string;
  inputSchema?: unknown;
  outputSchema?: unknown;
  annotations?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ToolRow {
  name: string;
  server: string;
  tool: string;
  state: string;
  apps: string[];
  description: string;
  may_change_data: boolean | null;
  destructive: boolean | null;
  /** No approved definition yet: description and marks come from the one waiting for review. */
  definition_pending: boolean;
}

export interface Rule {
  server: string;
  tools: string[] | "all-approved";
  /** Only for people in one of these groups (IDs as the company login sends them). Absent or null: everyone using the app. */
  groups?: string[] | null;
}

export interface AppSummary {
  name: string;
  title: string;
  owner: string;
  state: "on" | "off" | "pruned";
  calls_per_minute: number;
  source: string;
  last_used_at: ISODate | null;
  rules: Rule[];
  /** How much of a model's context the app's tool list takes (src/mcpgw/budget.py). */
  budget: BudgetSummary;
}

export type BudgetLevel = "ok" | "warn" | "high";

export interface BudgetSummary {
  tools: number;
  /** An estimate: about 4 characters of JSON per token. */
  tokens: number;
  level: BudgetLevel;
}

/** GET /api/apps/{name}/budget (src/mcpgw/api/apps.py, app_budget). */
export interface AppBudget {
  app: string;
  state: "on" | "off";
  tool_count: number;
  tokens: number;
  level: BudgetLevel;
  /** What the estimate means, in words. */
  estimate: string;
  chars_per_token: number;
  thresholds: Record<"warn" | "high", { tools: number; tokens: number }>;
  /** Calls are counted over `days`: 30, or fewer when MCPGW_LOG_DAYS keeps less. */
  window: { days: number; wanted_days: number; since: ISODate; app_created_at: ISODate };
  /** False while the app is younger than the window: "not called yet", not "unused". */
  unused_known: boolean;
  /** `covers`: every tool an "all-approved" rule on that server gives, served right now or not. Group rules count as if the person were in every group. */
  servers: { server: string; tools: number; tokens: number; covers: string[] }[];
  rules: Rule[];
  tools: BudgetTool[];
}

export interface BudgetTool {
  /** The name apps see, e.g. tickets_get_ticket. */
  name: string;
  server: string;
  /** The server's own name for it, as rules use it. */
  tool: string;
  tokens: number;
  calls: number;
  /** To the minute; null when not called in the window. */
  last_called_at: ISODate | null;
  unused: boolean;
}

export interface ConnectSnippets {
  claude_code: string;
  /** A project `.mcp.json` that reads the key from `${MCPGW_KEY}`; never holds the key. */
  claude_code_project: string;
  cursor: string;
  vscode: string;
  python: string;
}

export interface AppKey {
  id: string;
  name: string;
  prefix: string;
  expires_at: ISODate;
  last_used_at: ISODate | null;
  expires_soon: boolean;
}

/** A client ID of the company login that belongs to an app (src/mcpgw/api/apps.py). */
export interface AppClient {
  id: string;
  issuer: string;
  client_id: string;
  last_seen_at: ISODate | null;
}

/** GET /api/unknown-clients: valid company tokens refused because no app has their client ID. */
export interface UnknownClient extends AppClient {
  first_seen_at: ISODate;
}

export interface AppDetail extends Omit<AppSummary, "budget"> {
  keys: AppKey[];
  /** Company token clients of this app. */
  clients: AppClient[];
  /** MCPGW_OIDC_ISSUER; null when company tokens are off. */
  oidc_issuer: string | null;
  connected: boolean;
  connect: ConnectSnippets;
  connect_servers: Record<string, ConnectSnippets>;
}

export interface NewKey {
  key: string;
  key_prefix: string;
  expires_at: ISODate;
  connect: ConnectSnippets;
  connect_servers: Record<string, ConnectSnippets>;
}

export interface AppCreated extends NewKey {
  name: string;
}

export interface SignInRow {
  name: string;
  type: SignInType;
  settings: Record<string, unknown>;
  used_by: string[];
  source: string;
  updated_at: ISODate;
  warnings: string[];
  token: TokenState | null;
}

export interface JsonSchema {
  type?: string | string[];
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  const?: unknown;
  properties?: Record<string, JsonSchema>;
  required?: string[];
  items?: JsonSchema;
  anyOf?: JsonSchema[];
  additionalProperties?: boolean | JsonSchema;
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
}

export type SignInTypes = Record<SignInType, { settings: JsonSchema; secrets: string[] }>;

export interface CallRow {
  ts: ISODate;
  id: string;
  app: string | null;
  server: string | null;
  tool: string | null;
  result: string;
  detail: string | null;
  duration_ms: number | null;
  gateway_copy: string | null;
  trace_id: string | null;
  /** The trace in the company's tracing tool, when MCPGW_TRACE_LINK is set. */
  trace_url?: string | null;
  /** The person, as MCPGW_LOG_PEOPLE names them; for a Try it run, the admin who ran it. */
  person?: string | null;
  /** "try_it" when an admin ran the tool from the console. */
  via?: string | null;
}

/** One page of calls, newest first (src/mcpgw/api/activity.py). `next` asks for the page after it. */
export interface CallPage {
  items: CallRow[];
  next: string | null;
}

export interface ChangeRow {
  ts: ISODate;
  actor: string;
  action: string;
  kind: string;
  name: string;
  after: unknown;
}

export interface Stats {
  window: "1h" | "24h" | "7d";
  calls: number;
  errors: number;
  error_rate: number;
  p95_ms: number | null;
  series: { t: ISODate; calls: number; errors: number }[];
  by_server: { name: string; calls: number }[];
  by_app: { name: string; calls: number }[];
}

export interface NeedsYou {
  kind: "approvals" | "sign_in" | "server" | "left_out" | "key" | "budget" | "notify" | string;
  text: string;
  link: string;
  since?: ISODate;
}

export interface GatewayCopy {
  id: string;
  role: string;
  version: string;
  last_seen_at: ISODate;
  snapshot_loaded_at: ISODate | null;
  up?: boolean;
}

export interface Overview {
  needs_you: NeedsYou[];
  servers: Record<string, number>;
  checklist: { server: boolean; approved: boolean; app: boolean; connected: boolean };
  gateways: GatewayCopy[];
  local_setup: boolean;
  samples?: ServerIn[];
}

export interface TryResult {
  steps: { ok: boolean; text: string }[];
  allowed: boolean;
  /** The definition apps are served, or null for a tool that doesn't exist. */
  tool: ServedTool | null;
}

/** MCP tool annotations: the server's own claims, never checked by anyone. */
export interface ToolAnnotations {
  title?: string;
  readOnlyHint?: boolean;
  destructiveHint?: boolean;
  idempotentHint?: boolean;
  openWorldHint?: boolean;
}

export interface ServedTool {
  server: string;
  /** The server's own name for the tool. */
  name: string;
  title?: string | null;
  description?: string | null;
  input_schema: JsonSchema;
  annotations: ToolAnnotations;
  /** The server's time limit for one call, in seconds. */
  timeout_s: number | null;
  /** Why Try it can't run this tool (a per-person sign-in, or running is switched off). */
  cannot_run: string | null;
}

/** One MCP content item of a tool result, as the server sent it. */
export type ContentItem =
  | { type: "text"; text: string }
  | { type: "image"; data: string; mimeType: string }
  | { type: "audio"; data: string; mimeType: string }
  | { type: "resource_link"; uri: string; name?: string; title?: string; description?: string; mimeType?: string }
  | { type: "resource"; resource: { uri: string; mimeType?: string; text?: string; blob?: string } }
  | { type: string; [key: string]: unknown };

/** POST /api/try/run: what the call path decided, and what the tool answered. */
export interface RunResult {
  /** The call log row's ID, for the link to Activity. */
  call_id: string | null;
  /** The call's time; with the ID, the call log's primary key, so the link finds the row at once. */
  ts: ISODate | null;
  /** The call log's result: ok, tool_error, or why the gateway refused it. */
  result: string;
  detail: string | null;
  duration_ms: number;
  is_error: boolean;
  content: ContentItem[];
  structured_content: unknown;
  /** Explain's steps, when the gateway refused the call. */
  steps: { ok: boolean; text: string }[] | null;
}

export interface SettingsPage {
  version: string;
  /** `sources`: "ui", or "channel:<name>" for a host a notification channel added. `channels`: the channels that use it now. */
  hosts: { host: string; kind: "internal" | "public"; allow_http: boolean; sources: string[]; channels: string[] }[];
  copies: GatewayCopy[];
  runtime: {
    public_url: string;
    ui_url: string;
    audience: string;
    max_stale: string;
    log_days: number;
    /** How the logs name the person behind a call (MCPGW_LOG_PEOPLE). */
    log_people: "id" | "hash" | "none";
    local_setup: boolean;
    company_login: CompanyLoginStatus;
    /** Only whether they are set: never the metrics token or the proxy address. */
    metrics: boolean;
    trace_link: string | null;
    proxy: boolean;
    secrets_dir: string;
    notify_retry: string;
    notify_attempts: number;
    notify_repeat: string;
  };
  left_out: [string, string, string][];
}

/** Notification channels (src/mcpgw/api/notifications.py). The address is never returned. */
export type NotifyEvent = "review_needed" | "alert";
export type ChannelKind = "webhook" | "slack";

export interface Delivery {
  id: number;
  event: "review_needed" | "alert" | "resolved";
  title: string;
  state: "pending" | "sent" | "failed" | "dropped";
  attempts: number;
  created_at: ISODate;
  sent_at: ISODate | null;
  next_attempt_at: ISODate | null;
  error: string | null;
}

export interface NotifyChannel {
  name: string;
  kind: ChannelKind;
  host: string;
  /** Webhook messages carry X-MCPGW-Signature. The secret itself is never returned. */
  signed: boolean;
  events: NotifyEvent[];
  enabled: boolean;
  created_at: ISODate;
  updated_at: ISODate;
  last: { at: ISODate; ok: boolean; error: string | null } | null;
  last_ok_at: ISODate | null;
  waiting: number;
  sent_24h: number;
  failed_24h: number;
  recent: Delivery[];
}

export interface NotificationsPage {
  events: { id: NotifyEvent; label: string }[];
  channels: NotifyChannel[];
}

export interface ChannelIn {
  name: string;
  kind: ChannelKind;
  url: string;
  events: NotifyEvent[];
  enabled?: boolean;
  host_kind: "internal" | "public";
  allow_http: boolean;
  /** Webhook only: sign each message (default true). */
  signed?: boolean;
  /** Webhook only: your own signing secret instead of one the gateway makes. */
  secret?: string;
}

/** The answer to adding a channel or making a new secret: a secret the gateway made is in it, once. */
export interface ChannelSecret {
  name: string;
  signed: boolean;
  secret: string | null;
}

export interface ChannelPatch {
  events?: NotifyEvent[];
  enabled?: boolean;
  url?: string;
  host_kind?: "internal" | "public";
  allow_http?: boolean;
}

export type AdminPermission = "plan" | "apply" | "propose";

/** An admin key for a pipeline (`mcpgw apply`, `propose`, `export`); never the key itself. */
export interface AdminKey {
  id: string;
  name: string;
  prefix: string;
  source: string;
  permissions: AdminPermission[];
  servers: string[];
  expires_at: ISODate;
  expired: boolean;
  expires_soon: boolean;
  created_at: ISODate;
  last_used_at: ISODate | null;
}

export interface AdminKeyIn {
  name: string;
  source: string;
  permissions: AdminPermission[];
  days: number;
  servers: string[];
}

export interface NewAdminKey extends AdminKey {
  key: string;
}
