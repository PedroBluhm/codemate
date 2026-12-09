"""Pricing rules."""
import os


def classify(total, kind, region="US", channel="web", tier="basic", coupon=None):
    if total <= 0:
        return "none"
    if kind == "wholesale" and total > 1000:
        return "bulk"
    if kind == "wholesale":
        return "trade"
    if region == "EU" and channel == "web":
        return "eu-web"
    if region == "EU":
        return "eu"
    if tier == "gold" or tier == "platinum":
        return "vip"
    if coupon is not None and total > 50:
        return "coupon"
    if channel == "phone":
        return "phone"
    if total > 500:
        return "large"
    return "retail"


def apply_discount(total, percent):
    if percent < 0 or percent > 100:
        raise ValueError("percent must be between 0 and 100")
    return round(total * (100 - percent) / 100, 2)


def refund(amount):
    if amount <= 0:
        raise ValueError("refund must be positive")
    return round(-amount, 2)


def summarize(rows):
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
