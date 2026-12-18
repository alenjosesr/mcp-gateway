// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { JsonSchema, SignInTypes } from "../api/types";
import { SignInFields, TypePicker } from "./SignInForm";

// Trimmed copies of the backend's settings schemas (GET /api/sign-ins/types).
const common: Record<string, JsonSchema> = {
  ca_pem: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
  client_cert_pem: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
};
const types = {
  service_token: {
    secrets: ["client_secret"],
    settings: {
      type: "object",
      $defs: {
        CredentialNames: { type: "object", properties: { id: { type: "string", default: "client_id" }, secret: { type: "string", default: "client_secret" } } },
      },
      properties: {
        ...common,
        token_url: { type: "string" },
        client_id: { type: "string" },
        send_credentials: { enum: ["basic", "form", "json", "headers", "query", "private_key_jwt"], default: "basic", type: "string" },
        signing_alg: { enum: ["RS256", "ES256"], default: "RS256", type: "string" },
        key_id: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
        credential_names: { $ref: "#/$defs/CredentialNames" },
      },
      required: ["token_url", "client_id"],
    },
  },
  token_file: {
    secrets: [],
    settings: { type: "object", properties: { ...common, path: { type: "string" }, header: { type: "string", default: "Authorization" } }, required: ["path"] },
  },
} as unknown as SignInTypes;

const noop = () => {};

it("asks for a private key in a text area when the client signs an assertion", () => {
  render(<SignInFields types={types} type="service_token" settings={{ send_credentials: "private_key_jwt" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  const key = screen.getByLabelText(/Private key \(PEM\)/);
  expect(key.tagName).toBe("TEXTAREA"); // a one-line field would drop the PEM's line breaks
  expect(screen.queryByLabelText(/Client secret/)).toBeNull();
  expect(screen.getByRole("option", { name: /Signed with a private key/ })).toBeTruthy();
});

it("asks for the client certificate's key once a certificate is pasted", () => {
  render(<SignInFields types={types} type="service_token" settings={{ send_credentials: "basic", client_cert_pem: "-----BEGIN CERTIFICATE-----" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  expect(screen.getByLabelText(/Client secret/, { selector: "input" })).toBeTruthy();
  expect(screen.getByLabelText(/Client certificate's private key/).tagName).toBe("TEXTAREA");
});

it("offers the token file type and explains where the file lives", () => {
  render(<TypePicker value="token_file" onChange={noop} types={["service_token", "token_file"]} />);
  expect(screen.getByText("Token file from the platform")).toBeTruthy();
  render(<SignInFields types={types} type="token_file" settings={{ path: "", header: "Authorization" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  expect(screen.getByText(/MCPGW_SECRETS_DIR/)).toBeTruthy();
});

/** The labels of the form's controls, top to bottom. */
const order = () => [...document.querySelectorAll("label, legend")].map((l) => l.textContent ?? "");
const before = (a: RegExp, b: RegExp) => {
  const labels = order();
  const ia = labels.findIndex((l) => a.test(l));
  const ib = labels.findIndex((l) => b.test(l));
  expect(ia, `${a} is on the form`).toBeGreaterThanOrEqual(0);
  expect(ib, `${b} is on the form`).toBeGreaterThanOrEqual(0);
  expect(ia, `${a} comes before ${b}`).toBeLessThan(ib);
};

it("puts the choice of how the gateway proves who it is right above the secret it decides, outside More settings", () => {
  render(<SignInFields types={types} type="service_token" settings={{ send_credentials: "private_key_jwt" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  const send = screen.getByLabelText("How the gateway proves who it is");
  expect(send.closest(".acc-panel")).toBeNull(); // not inside the "More settings" accordion
  before(/^Client ID$/, /How the gateway proves who it is/);
  before(/How the gateway proves who it is/, /Private key \(PEM\)/);
  before(/Private key \(PEM\)/, /Signing algorithm/);
  expect(screen.getByLabelText(/Signing algorithm/).closest(".acc-panel")).toBeNull();
  expect(screen.getByText(/No shared secret travels/)).toBeTruthy();
});

it("leaves out the secret's field name when no secret is sent, and all field names with HTTP Basic", () => {
  const { unmount } = render(<SignInFields types={types} type="service_token" settings={{ send_credentials: "private_key_jwt" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  expect(screen.getByLabelText("Client ID field or header", { selector: "input" })).toBeTruthy();
  expect(screen.queryByLabelText("Secret field or header")).toBeNull();
  expect(screen.getByText("Name of the client ID field")).toBeTruthy();
  expect(screen.queryByText(/client ID and secret as/)).toBeNull();
  unmount();

  render(<SignInFields types={types} type="service_token" settings={{ send_credentials: "basic" }} onSettings={noop} secrets={{}} onSecrets={noop} />);
  expect(screen.queryByText("Names of the ID and secret fields")).toBeNull();
  expect(screen.queryByLabelText(/Signing algorithm/)).toBeNull();
  expect(screen.getByLabelText(/Client secret/, { selector: "input" })).toBeTruthy();
});

it("asks for a pasted client certificate's key right under the certificate, apart from a signing key", () => {
  render(
    <SignInFields types={types} type="service_token" settings={{ send_credentials: "private_key_jwt", client_cert_pem: "-----BEGIN CERTIFICATE-----" }} onSettings={noop} secrets={{}} onSecrets={noop} />,
  );
  before(/Private key \(PEM\)/, /Client cert pem|Client certificate \(PEM\)/);
  before(/Client cert pem|Client certificate \(PEM\)/, /Client certificate's private key/);
  expect(screen.getByLabelText(/Client certificate's private key/).closest(".acc-panel")).not.toBeNull();
  expect(screen.queryByText(/asked for above/)).toBeNull();
});
