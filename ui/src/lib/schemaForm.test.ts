import { describe, expect, it } from "vitest";
import type { JsonSchema } from "../api/types";
import { argFields, argsFromForm, cleanSettings, defaultsFor, fieldsOf, formFromArgs, layout, mergeDeep, secretKeys, secretNeeded, sendHelp } from "./schemaForm";

// A trimmed copy of the backend's ServiceTokenSettings schema (GET /api/sign-ins/types).
const schema: JsonSchema = {
  $defs: {
    CredentialNames: { type: "object", properties: { id: { type: "string", default: "client_id", title: "Id" }, secret: { type: "string", default: "client_secret", title: "Secret" } } },
    ExtraHeader: { type: "object", properties: { name: { type: "string" }, secret: { type: "boolean", default: false }, value: { anyOf: [{ type: "string" }, { type: "null" }], default: null } }, required: ["name"] },
  },
  type: "object",
  properties: {
    extra_headers: { type: "array", items: { $ref: "#/$defs/ExtraHeader" }, title: "Extra Headers" },
    ca_pem: { anyOf: [{ type: "string" }, { type: "null" }], default: null, title: "Ca Pem" },
    type: { const: "service_token", default: "service_token", type: "string" },
    token_url: { type: "string", title: "Token Url" },
    client_id: { type: "string", title: "Client Id", minLength: 1 },
    send_credentials: { enum: ["basic", "form", "json", "headers", "query"], default: "basic", type: "string" },
    credential_names: { $ref: "#/$defs/CredentialNames" },
    grant_type: { anyOf: [{ type: "string" }, { type: "null" }], default: "client_credentials" },
    extra_fields: { type: "object", additionalProperties: { type: "string" }, title: "Extra Fields" },
    default_lifetime_s: { type: "integer", default: 300, minimum: 10, maximum: 86400 },
  },
  required: ["token_url", "client_id"],
};

describe("schema form", () => {
  const fields = fieldsOf(schema);

  it("skips the type and gives readable labels", () => {
    expect(fields.map((f) => f.key)).not.toContain("type");
    expect(fields.find((f) => f.key === "token_url")?.label).toBe("Token URL");
    expect(fields.find((f) => f.key === "send_credentials")?.options?.find((o) => o.value === "headers")?.label).toBe("Client secret in custom headers");
  });

  it("knows each field's kind", () => {
    const kind = Object.fromEntries(fields.map((f) => [f.key, f.kind]));
    expect(kind).toMatchObject({ extra_headers: "headers", ca_pem: "text", send_credentials: "enum", credential_names: "object", extra_fields: "map", default_lifetime_s: "integer" });
  });

  it("fills defaults like the backend", () => {
    const d = defaultsFor(fields);
    expect(d.credential_names).toEqual({ id: "client_id", secret: "client_secret" });
    expect(d.send_credentials).toBe("basic");
    expect(d.extra_headers).toEqual([]);
  });

  it("cleans values for the API: empty nullable strings become null, numbers are numbers", () => {
    const v = { ...defaultsFor(fields), token_url: "http://t/x", client_id: "c", grant_type: "", default_lifetime_s: "120", ca_pem: "" };
    const out = cleanSettings(fields, v);
    expect(out.grant_type).toBeNull();
    expect(out.ca_pem).toBeNull();
    expect(out.default_lifetime_s).toBe(120);
  });

  it("drops unnamed headers and never sends a secret header's value", () => {
    const out = cleanSettings(fields, { ...defaultsFor(fields), extra_headers: [{ name: " X-Key ", secret: true, value: "oops" }, { name: "", secret: false, value: "x" }] });
    expect(out.extra_headers).toEqual([{ name: "X-Key", secret: true, value: null }]);
  });

  it("asks for one secret per secret header", () => {
    expect(secretKeys(["client_secret"], { extra_headers: [{ name: "X-Key", secret: true, value: null }, { name: "X-Plain", secret: false, value: "a" }] })).toEqual(["client_secret", "header:X-Key"]);
  });

  it("asks for a private key instead of a client secret for a signed assertion", () => {
    expect(secretKeys(["client_secret"], { send_credentials: "private_key_jwt" })).toEqual(["private_key"]);
    expect(secretKeys(["client_secret"], { send_credentials: "basic" })).toEqual(["client_secret"]);
  });

  it("asks for the key of a pasted client certificate, not of certificate files", () => {
    expect(secretKeys(["value"], { client_cert_pem: "-----BEGIN CERTIFICATE-----" })).toEqual(["value", "client_key"]);
    expect(secretKeys(["value"], { client_cert_pem: " ", client_cert_file: "a/tls.crt" })).toEqual(["value"]);
  });

  it("merges stored settings over defaults", () => {
    const merged = mergeDeep(defaultsFor(fields), { credential_names: { id: "X-Client-Id" }, ca_pem: null });
    expect(merged.credential_names).toEqual({ id: "X-Client-Id", secret: "client_secret" });
    expect(merged.ca_pem).toBe("");
  });
});

describe("layout", () => {
  it("puts how the gateway proves who it is next to the secret it decides", () => {
    expect(layout("service_token", { send_credentials: "basic" }).primary).toEqual(["token_url", "client_id", "send_credentials"]);
  });

  it("shows the signing settings under the private key only for a signed assertion", () => {
    const signed = layout("service_token", { send_credentials: "private_key_jwt" });
    expect(signed.afterSecrets).toEqual(["signing_alg", "key_id"]);
    expect(signed.hidden.has("signing_alg")).toBe(false);
    const plain = layout("service_token", { send_credentials: "form" });
    expect(plain.afterSecrets).toEqual([]);
    expect(layout("service_token", { send_credentials: "headers" }).afterSecrets).toEqual(["credential_names"]); // header names right under the secret
    expect(plain.hidden.has("signing_alg") && plain.hidden.has("key_id")).toBe(true);
  });

  it("hides field names that nothing uses", () => {
    const signed = layout("service_token", { send_credentials: "private_key_jwt" }).hidden;
    expect(signed.has("credential_names.secret")).toBe(true); // no secret is sent
    expect(signed.has("credential_names")).toBe(false); // the client ID still is
    expect(layout("service_token", { send_credentials: "basic" }).hidden.has("credential_names")).toBe(true);
    expect(layout("service_token", { send_credentials: "headers" }).hidden.size).toBe(2); // only the signing settings
    expect(layout("fixed", {}).hidden.size).toBe(0);
  });

  it("says what a signed assertion sends instead of a secret", () => {
    expect(sendHelp("private_key_jwt")).toMatch(/No shared secret/);
    expect(sendHelp("basic")).toMatch(/HTTP Basic/);
  });
});

it("names a missing secret the way the form labels it", () => {
  expect(secretNeeded("client_secret")).toBe("the client secret");
  expect(secretNeeded("private_key")).toBe("the private key");
  expect(secretNeeded("client_key")).toBe("the client certificate's private key");
  expect(secretNeeded("header:X-Api-Key")).toBe("the value of X-Api-Key");
});

describe("tool arguments from a schema form", () => {
  const tool: JsonSchema = {
    type: "object",
    properties: {
      number: { type: "integer", title: "Number", description: "The ticket number" },
      ratio: { type: "number" },
      path: { type: "string" },
      type: { type: "string" },
      urgent: { type: "boolean" },
      level: { enum: [1, 2, 3] },
      tags: { type: "array", items: { type: "string" } },
      meta: { type: "object" },
      note: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
    },
    required: ["number"],
  };
  const fields = argFields(tool);

  it("uses the tool's own words and keeps every argument", () => {
    const byKey = Object.fromEntries(fields.map((f) => [f.key, f]));
    expect(Object.keys(byKey)).toContain("type"); // only sign-ins choose their type separately
    expect(byKey.path.label).toBe("Path"); // not the sign-in's "Token file"
    expect(byKey.number.help).toBe("The ticket number");
  });

  it("turns form values into typed JSON and leaves empty optional fields out", () => {
    const { args, errors } = argsFromForm(fields, {
      number: "7",
      ratio: "0.5",
      path: "a/b",
      type: "",
      urgent: "false",
      level: "2",
      tags: '["x", "y"]',
      meta: '{"k": 1}',
      note: "",
    });
    expect(errors).toEqual({});
    expect(args).toEqual({ number: 7, ratio: 0.5, path: "a/b", urgent: false, level: 2, tags: ["x", "y"], meta: { k: 1 } });
  });

  it("names fields that can't be read", () => {
    const { errors } = argsFromForm(fields, { number: "", ratio: "lots", tags: "[oops" });
    expect(errors).toEqual({ number: "Required", ratio: "Enter a number", tags: "This isn't valid JSON" });
  });

  it("goes back from JSON to the form", () => {
    const values = formFromArgs(fields, { number: 3, urgent: true, tags: ["a"] });
    expect(values.number).toBe("3");
    expect(values.urgent).toBe("true");
    expect(JSON.parse(values.tags)).toEqual(["a"]);
    expect(values.path).toBe("");
  });
});
