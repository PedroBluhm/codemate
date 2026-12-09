"""Pricing rules."""


def classify(total, kind):
    if total <= 0:
        return "none"
    if kind == "wholesale":
        return "bulk"
    return "retail"


def apply_discount(total, percent):
    if percent < 0 or percent > 100:
        raise ValueError("percent must be between 0 and 100")
    return round(total * (100 - percent) / 100, 2)
