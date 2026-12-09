import { type Row } from "./report";

export function classify(
  total: number,
  kind: string,
  region = "US",
  channel = "web",
  tier = "basic",
  coupon: string | null = null,
): string {
  if (total <= 0) {
    return "none";
  }
  if (kind === "wholesale" && total > 1000) {
    return "bulk";
  }
  if (kind === "wholesale") {
    return "trade";
  }
  if (region === "EU" && channel === "web") {
    return "eu-web";
  }
  if (region === "EU") {
    return "eu";
  }
  if (tier === "gold" || tier === "platinum") {
    return "vip";
  }
  if (coupon !== null && total > 50) {
    return "coupon";
  }
  if (channel === "phone") {
    return "phone";
  }
  if (total > 500) {
    return "large";
  }
  return "retail";
}

export function applyDiscount(total: number, percent: number): number {
  if (percent < 0 || percent > 100) {
    throw new Error("percent must be between 0 and 100");
  }
  return Math.round(((total * (100 - percent)) / 100) * 100) / 100;
}

export function refund(amount: number): number {
  if (amount <= 0) {
    throw new Error("refund must be positive");
  }
  return Math.round(-amount * 100) / 100;
}

export function summarize(rows: Row[]): string {
  const unusedCount = rows.length;
  const lines: string[] = [];
  let total = 0;
  let count = 0;
  for (const row of rows) {
    const name = row.name;
    const amount = row.amount;
    let label = name.trim().toUpperCase();
    if (amount < 0) {
      label = label + " (credit)";
    }
    lines.push(label.padEnd(24) + String(amount).padStart(10));
    total = total + amount;
    count = count + 1;
  }
  lines.push("-".repeat(34));
  lines.push("Total".padEnd(24) + String(total).padStart(10));
  lines.push("Rows".padEnd(24) + String(count).padStart(10));
  return lines.join("\n");
}
