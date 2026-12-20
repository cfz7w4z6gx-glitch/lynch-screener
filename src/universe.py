"""Universum = Kern (tickers.csv, manuell gepflegte Top 50) + Erweiterung (universe_ext.csv, vom Screener erzeugt)."""
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLS = ["ticker", "yahoo", "name", "category_override", "tier"]


def load_universe(root=None):
    root = Path(root or ROOT)
    out, seen = [], set()
    for fname, tier in (("tickers.csv", "core"), ("universe_ext.csv", "ext")):
        p = root / fname
        if not p.exists():
            continue
        for r in csv.DictReader(open(p, encoding="utf-8")):
            t = (r.get("ticker") or "").strip()
            if not t or t in seen:
                continue
            seen.add(t)
            out.append({"ticker": t, "yahoo": (r.get("yahoo") or t).strip(), "name": r.get("name") or t,
                        "category_override": r.get("category_override") or "", "tier": r.get("tier") or tier})
    return out
