export interface Row {
  name: string;
  amount: number;
}

export function renderRows(rows: Row[]): string {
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
