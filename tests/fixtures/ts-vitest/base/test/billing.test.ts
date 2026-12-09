import { describe, expect, it } from "vitest";
import { applyDiscount, classify } from "../src/billing";
import { renderRows } from "../src/report";

describe("billing", () => {
  it("classifies retail and wholesale", () => {
    expect(classify(100, "retail")).toBe("retail");
    expect(classify(2000, "wholesale")).toBe("bulk");
    expect(classify(0, "retail")).toBe("none");
  });

  it("applies a discount", () => {
    expect(applyDiscount(200, 25)).toBe(150);
    expect(() => applyDiscount(200, 150)).toThrow();
  });

  it("renders totals", () => {
    const text = renderRows([
      { name: "a", amount: 5 },
      { name: "b", amount: -2 },
    ]);
    expect(text).toContain("Total");
    expect(text).toContain("(credit)");
  });
});
