"""Purchasing authority comes from a separate register, never from the quote or model."""
import csv
import io

from .settings import register_root


def parse(text):
    rows = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    if rows.fieldnames != ["vendor", "name", "purchasing"]:
        raise ValueError("Use the columns vendor,name,purchasing in that order.")
    vendors = {}
    for row in rows:
        if None in row or None in row.values() or len(vendors) >= 5000:
            raise ValueError("Invalid register row or more than 5,000 suppliers.")
        key = row["vendor"].strip().casefold()
        name = row["name"].strip()
        flag = row["purchasing"].strip().lower()
        if not name or not key or key in vendors or flag not in ("yes", "no"):
            raise ValueError("Every supplier needs a unique code, a name and purchasing set to yes or no.")
        vendors[key] = {"name": name, "purchasing": flag == "yes"}
    if not vendors:
        raise ValueError("The supplier register is empty.")
    return vendors


def read():
    path = register_root() / "suppliers.csv"
    if not path.exists():
        raise ValueError("Install a supplier register before running procurement.")
    return parse(path.read_text(encoding="utf-8-sig"))
