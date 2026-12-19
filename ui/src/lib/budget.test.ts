import { describe, expect, it } from "vitest";
import type { AppBudget } from "../api/types";
import { approxTokens, endsAllApproved, rulesWithout } from "./budget";

const B = {
  servers: [
    { server: "tickets", tools: 2, tokens: 0, covers: ["get_ticket", "delete_ticket", "slow_report"] },
    { server: "docs", tools: 1, tokens: 0, covers: ["search_docs"] },
  ],
  rules: [
    { server: "tickets", tools: "all-approved" },
    { server: "docs", tools: ["search_docs"] },
  ],
  tools: [
    { name: "tickets_get_ticket", server: "tickets", tool: "get_ticket" },
    { name: "tickets_delete_ticket", server: "tickets", tool: "delete_ticket" },
    { name: "docs_search_docs", server: "docs", tool: "search_docs" },
  ],
} as unknown as AppBudget;

describe("budget", () => {
  it("rounds tokens the way an estimate should read", () => {
    expect(approxTokens(840)).toBe("≈840");
    expect(approxTokens(3449)).toBe("≈3.4k");
    expect(approxTokens(31200)).toBe("≈31k");
  });

  it("leaves rules of other servers alone", () => {
    expect(rulesWithout(B, ["docs_search_docs"])).toEqual([{ server: "tickets", tools: "all-approved" }]);
    expect(endsAllApproved(B, ["docs_search_docs"])).toEqual([]);
  });

  it("turns all-approved into the other tools it gives, served or not", () => {
    expect(rulesWithout(B, ["tickets_delete_ticket"])).toEqual([
      { server: "tickets", tools: ["get_ticket", "slow_report"] },
      { server: "docs", tools: ["search_docs"] },
    ]);
    expect(endsAllApproved(B, ["tickets_delete_ticket"])).toEqual(["tickets"]);
  });

  it("drops a rule with nothing left, and ignores names it doesn't serve", () => {
    expect(rulesWithout(B, ["docs_search_docs", "nope_tool"])).toEqual([{ server: "tickets", tools: "all-approved" }]);
    expect(rulesWithout(B, [])).toEqual(B.rules);
  });

  it("keeps the groups and every other field of a rule it changes", () => {
    const g = {
      servers: [{ server: "crm", tools: 3, tokens: 0, covers: ["delete_customer", "list_customers", "old_report"] }],
      rules: [
        { server: "crm", tools: ["list_customers", "old_report"] },
        { server: "crm", tools: ["delete_customer", "old_report"], groups: ["crm-admins"] },
        { server: "crm", tools: "all-approved", groups: ["auditors"] },
      ],
      tools: [
        { name: "crm_old_report", server: "crm", tool: "old_report" },
        { name: "crm_delete_customer", server: "crm", tool: "delete_customer" },
        { name: "crm_list_customers", server: "crm", tool: "list_customers" },
      ],
    } as unknown as AppBudget;
    expect(rulesWithout(g, ["crm_old_report"])).toEqual([
      { server: "crm", tools: ["list_customers"] },
      { server: "crm", tools: ["delete_customer"], groups: ["crm-admins"] },
      { server: "crm", tools: ["delete_customer", "list_customers"], groups: ["auditors"] },
    ]);
    // A group rule left with nothing is dropped, never widened to everyone.
    expect(rulesWithout(g, ["crm_delete_customer", "crm_old_report"])).toEqual([
      { server: "crm", tools: ["list_customers"] },
      { server: "crm", tools: ["list_customers"], groups: ["auditors"] },
    ]);
    expect(endsAllApproved(g, ["crm_old_report"])).toEqual(["crm"]);
  });
});
