import { describe, expect, it } from "vitest";
import { ago, percent, suggestName, until } from "./format";

const now = Date.parse("2026-12-18T10:00:00Z");

describe("format", () => {
  it("says how old something is", () => {
    expect(ago(null)).toBe("never");
    expect(ago("2026-12-18T09:59:58Z", now)).toBe("just now");
    expect(ago("2026-12-18T09:59:30Z", now)).toBe("30 s ago");
    expect(ago("2026-12-18T09:55:00Z", now)).toBe("5 min ago");
    expect(ago("2026-12-18T07:00:00Z", now)).toBe("3 h ago");
  });

  it("counts down to an expiry", () => {
    expect(until("2026-12-18T10:04:10Z", now)).toBe("in 4 min 10 s");
    expect(until("2026-12-18T09:58:00Z", now)).toBe("expired 2 min 0 s ago");
    expect(until("2027-01-17T10:00:00Z", now)).toBe("in 30 days");
  });

  it("formats error rates", () => {
    expect(percent(0)).toBe("0%");
    expect(percent(0.004)).toBe("0.40%");
    expect(percent(0.125)).toBe("12.5%");
  });

  it("suggests a valid server name from an address", () => {
    expect(suggestName("https://tickets.internal.example.com/mcp")).toBe("tickets");
    expect(suggestName("http://127.0.0.1:9011/mcp")).toBe("127");
    expect(suggestName("http://My_Server:8000/mcp")).toBe("my-server");
  });
});
