export function classify(total: number, kind: string): string {
  if (total <= 0) {
    return "none";
  }
  if (kind === "wholesale") {
    return "bulk";
  }
  return "retail";
}

export function applyDiscount(total: number, percent: number): number {
  if (percent < 0 || percent > 100) {
    throw new Error("percent must be between 0 and 100");
  }
  return Math.round(((total * (100 - percent)) / 100) * 100) / 100;
}
