import { describe, expect, it } from "vitest";
import type { JsonSchema } from "../api/types";
import { validate } from "./jsonSchema";

const schema: JsonSchema = {
  type: "object",
  properties: {
    number: { type: "integer", minimum: 1 },
    title: { type: "string", minLength: 3 },
    priority: { enum: ["low", "high"] },
    tags: { type: "array", items: { type: "string" } },
    note: { anyOf: [{ type: "string" }, { type: "null" }] },
    owner: { $ref: "#/$defs/Owner" },
  },
  required: ["number"],
  additionalProperties: false,
  $defs: { Owner: { type: "object", properties: { id: { type: "integer" } }, required: ["id"] } },
};

describe("checking arguments against a tool's input schema", () => {
  it("accepts arguments that fit", () => {
    expect(validate(schema, { number: 2, title: "VPN", priority: "high", tags: ["a"], note: null, owner: { id: 1 } })).toEqual([]);
  });

  it("names each problem and where it is", () => {
    expect(validate(schema, { title: "x", priority: "urgent", tags: ["a", 2], extra: true, owner: {} })).toEqual([
      "arguments: number is required",
      "arguments.title: should have at least 3 characters",
      'arguments.priority: should be one of "low", "high"',
      "arguments.tags[1]: should be string, not integer",
      "arguments.extra: is not allowed",
      "arguments.owner: id is required",
    ]);
  });

  it("tells integers from other numbers", () => {
    expect(validate(schema, { number: 1.5 })).toEqual(["arguments.number: should be integer, not number"]);
    expect(validate({ type: "number" }, 3)).toEqual([]);
    expect(validate(schema, { number: 0 })).toEqual(["arguments.number: should be at least 1"]);
  });

  it("passes over keywords it doesn't know: the server checks again", () => {
    expect(validate({ type: "string", format: "email" } as JsonSchema, "not an email")).toEqual([]);
  });
});
