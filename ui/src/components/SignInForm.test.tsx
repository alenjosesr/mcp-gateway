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
      properties: {
        ...common,
        token_url: { type: "string" },
        client_id: { type: "string" },
        send_credentials: { enum: ["basic", "form", "json", "headers", "query", "private_key_jwt"], default: "basic", type: "string" },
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
