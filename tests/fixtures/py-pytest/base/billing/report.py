"""Plain-text billing reports."""


def render_rows(rows):
    lines = []
    total = 0
    count = 0
    for row in rows:
        name = row["name"]
        amount = row["amount"]
        label = name.strip().title()
        if amount < 0:
            label = label + " (credit)"
        lines.append(label.ljust(24) + str(amount).rjust(10))
        total = total + amount
        count = count + 1
    lines.append("-" * 34)
    lines.append("Total".ljust(24) + str(total).rjust(10))
    lines.append("Rows".ljust(24) + str(count).rjust(10))
    return "\n".join(lines)
