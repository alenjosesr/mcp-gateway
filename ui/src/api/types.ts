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

export type ISODate = string;
export type SignInType = "none" | "fixed" | "basic" | "service_token";

export interface ServerSummary {
  name: string;
  title: string;
  description: string;
  owner: string;
  state: "draft" | "on" | "off";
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
}

export interface AppSummary {
  name: string;
  title: string;
  owner: string;
  state: "on" | "off";
  calls_per_minute: number;
  source: string;
  last_used_at: ISODate | null;
  rules: Rule[];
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

export interface AppDetail extends AppSummary {
  keys: AppKey[];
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
  kind: "approvals" | "sign_in" | "server" | "left_out" | "key" | string;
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
}

export interface SettingsPage {
  version: string;
  hosts: { host: string; kind: "internal" | "public"; allow_http: boolean; sources: string[] }[];
  copies: GatewayCopy[];
  runtime: {
    public_url: string;
    ui_url: string;
    audience: string;
    max_stale: string;
    log_days: number;
    log_people: boolean;
    local_setup: boolean;
    company_login: boolean;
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
