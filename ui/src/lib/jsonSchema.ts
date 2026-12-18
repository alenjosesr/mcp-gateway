/**
 * Checks tool arguments against the tool's input schema before Try it sends
 * them, so a typo gets a clear message here instead of an error from the
 * server.
 *
 * Why our own: Ajv, the usual library, compiles schemas with `new Function`,
 * which the console's Content-Security-Policy (no 'unsafe-eval') blocks. This
 * covers the keywords tool schemas use in practice: type, required,
 * properties, additionalProperties, items, enum, const, anyOf, oneOf, allOf,
 * local $ref, and the length, size and range limits. An unknown keyword is
 * passed over, never refused: the server checks the arguments again.
 */
import type { JsonSchema } from "../api/types";

type Schema = JsonSchema & {
  oneOf?: JsonSchema[];
  allOf?: JsonSchema[];
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  minItems?: number;
  maxItems?: number;
  definitions?: Record<string, JsonSchema>;
};

/** The problems with `value`, each as "where: what". Empty when it fits the schema. */
export function validate(schema: JsonSchema, value: unknown): string[] {
  const problems: string[] = [];
  check(schema as Schema, value, "arguments", schema as Schema, problems, 0);
  return problems;
}

function typeOf(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "number") return Number.isInteger(value) ? "integer" : "number";
  return typeof value;
}

function fits(type: string, value: unknown): boolean {
  const actual = typeOf(value);
  return type === actual || (type === "number" && actual === "integer");
}

function resolve(schema: Schema, root: Schema): Schema {
  if (!schema.$ref) return schema;
  const name = schema.$ref.split("/").pop() ?? "";
  const target = (root.$defs?.[name] ?? root.definitions?.[name]) as Schema | undefined;
  return target ? { ...target, ...schema, $ref: undefined } : schema;
}

function check(raw: Schema | boolean, value: unknown, at: string, root: Schema, out: string[], depth: number): void {
  if (raw === true || depth > 32) return;
  if (raw === false) {
    out.push(`${at}: is not allowed`);
    return;
  }
  const s = resolve(raw, root);
  if (s.type !== undefined) {
    const types = Array.isArray(s.type) ? s.type : [s.type];
    if (!types.some((t) => fits(t, value))) {
      out.push(`${at}: should be ${types.join(" or ")}, not ${typeOf(value)}`);
      return;
    }
  }
  if (s.enum && !s.enum.some((e) => same(e, value))) out.push(`${at}: should be one of ${s.enum.map((e) => JSON.stringify(e)).join(", ")}`);
  if (s.const !== undefined && !same(s.const, value)) out.push(`${at}: should be ${JSON.stringify(s.const)}`);
  for (const [list, need] of [
    [s.anyOf, "any"],
    [s.oneOf, "one"],
  ] as const) {
    if (!list) continue;
    const passing = list.filter((sub) => {
      const probe: string[] = [];
      check(sub as Schema, value, at, root, probe, depth + 1);
      return probe.length === 0;
    }).length;
    if (need === "any" ? passing === 0 : passing !== 1) out.push(`${at}: doesn't match ${need === "any" ? "any" : "exactly one"} of the allowed forms`);
  }
  for (const sub of s.allOf ?? []) check(sub as Schema, value, at, root, out, depth + 1);

  if (typeof value === "string") {
    if (s.minLength !== undefined && [...value].length < s.minLength) out.push(`${at}: should have at least ${s.minLength} characters`);
    if (s.maxLength !== undefined && [...value].length > s.maxLength) out.push(`${at}: should have at most ${s.maxLength} characters`);
  }
  if (typeof value === "number") {
    if (s.minimum !== undefined && value < s.minimum) out.push(`${at}: should be at least ${s.minimum}`);
    if (s.maximum !== undefined && value > s.maximum) out.push(`${at}: should be at most ${s.maximum}`);
    if (s.exclusiveMinimum !== undefined && value <= s.exclusiveMinimum) out.push(`${at}: should be more than ${s.exclusiveMinimum}`);
    if (s.exclusiveMaximum !== undefined && value >= s.exclusiveMaximum) out.push(`${at}: should be less than ${s.exclusiveMaximum}`);
  }
  if (Array.isArray(value)) {
    if (s.minItems !== undefined && value.length < s.minItems) out.push(`${at}: should have at least ${s.minItems} items`);
    if (s.maxItems !== undefined && value.length > s.maxItems) out.push(`${at}: should have at most ${s.maxItems} items`);
    if (s.items) value.forEach((item, i) => check(s.items as Schema, item, `${at}[${i}]`, root, out, depth + 1));
  }
  if (typeOf(value) === "object") {
    const obj = value as Record<string, unknown>;
    for (const key of s.required ?? []) if (!(key in obj)) out.push(`${at}: ${key} is required`);
    for (const [key, v] of Object.entries(obj)) {
      const prop = s.properties?.[key];
      if (prop) check(prop as Schema, v, `${at}.${key}`, root, out, depth + 1);
      else if (s.additionalProperties !== undefined) check(s.additionalProperties as Schema | boolean, v, `${at}.${key}`, root, out, depth + 1);
    }
  }
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
