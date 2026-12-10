"""Estimate replenishment from the workbook. Retailer-reported stock takes precedence."""
from datetime import date
from math import ceil

BATCH_SIZE = 3


def frequency(preferences):
    return max(1, int(preferences.get("Purchase_Frequency_Days") or 30))


def ranked_history(history, preferences, catalog, today):
    preferred = preferred_brands(preferences)
    interval = frequency(preferences)

    def rank(sku):
        row = history[sku]
        elapsed = max(0, (today - date.fromisoformat(row["Order_Date"])).days)
        last = int(row["Last_Order_Quantity_Units"])
        monthly = int(row.get("Average_Monthly_Quantity_Units") or 0)
        # Blend observed purchase size at the observed monthly rate with outlet cadence.
        cycle = (interval + 30 * last / monthly) / 2 if last and monthly else interval
        return (elapsed / max(1, cycle), catalog[sku]["brand"].casefold() in preferred, elapsed)

    return sorted(history, key=rank, reverse=True)


def preferred_brands(preferences):
    return {brand.strip().casefold() for brand in preferences.get("Preferred_Brands", "").split(",")}


def proposed_quantity(row, preferences, available, on_hand, minimum):
    if not available or available < minimum:
        return None
    last = int(row.get("Last_Order_Quantity_Units") or 0)
    monthly = int(row.get("Average_Monthly_Quantity_Units") or 0)
    expected = monthly * frequency(preferences) / 30 if monthly else last
    target = ceil((last + expected) / 2) if last and monthly else ceil(expected)
    needed = target - (on_hand or 0)
    return min(needed, available) if needed >= minimum else None
