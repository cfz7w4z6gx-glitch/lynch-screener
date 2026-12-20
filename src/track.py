"""Out-of-sample-Auswertung: Wie entwickelten sich Titel je Bewertungsband seit dem Schnappschuss?

Liest data/history.csv (täglich von lynch.py geschrieben), vergleicht den Kurs am Schnappschuss-Tag mit dem neuesten Kurs
und fasst je Gruppe zusammen (Mittel, Median, Trefferquote, Überrendite ggü. Universum). Schreibt data/track.csv.
Kein Backtest: Konsensschätzungen früherer Jahre sind nicht verfügbar, daher zählt nur, was ab Betriebsstart gespeichert wurde.
Aussagekraft bei 48 Titeln und kurzer Laufzeit gering – Gruppen mit n < 5 werden markiert.
"""
import csv, statistics, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def evaluate(rows, min_days=90):
    import datetime as dt
    if not rows:
        return []
    latest = max(r["date"] for r in rows)
    last_price = {r["ticker"]: f(r["price"]) for r in rows if r["date"] == latest}
    groups = defaultdict(list)
    allr = []
    for r in rows:
        if r["date"] == latest:
            continue
        age = (dt.date.fromisoformat(latest) - dt.date.fromisoformat(r["date"])).days
        p0, p1 = f(r["price"]), last_price.get(r["ticker"])
        if age < min_days or not p0 or not p1:
            continue
        ret = (p1 / p0 - 1) * 100
        allr.append(ret)
        groups[("Bewertung", r["row_label"] + (" (stabil)" if r["stable"] == "1" else " (unsicher)"))].append(ret)
        groups[("Kategorie", r["category"])].append(ret)
        groups[("Qualität", r["quality"])].append(ret)
    base = statistics.mean(allr) if allr else None
    out = []
    for (kind, name), v in sorted(groups.items()):
        out.append({"gruppe": kind, "wert": name, "n_beobachtungen": len(v), "mittel_pct": round(statistics.mean(v), 2),
                    "median_pct": round(statistics.median(v), 2), "trefferquote_pct": round(100 * sum(x > 0 for x in v) / len(v), 1),
                    "ueberrendite_pct": None if base is None else round(statistics.mean(v) - base, 2), "n_klein": len(v) < 5})
    return out


def main(min_days=90):
    p = ROOT / "data" / "history.csv"
    if not p.exists():
        print("keine history.csv")
        return
    res = evaluate(list(csv.DictReader(open(p, encoding="utf-8"))), min_days)
    if not res:
        print(f"noch keine Schnappschüsse älter als {min_days} Tage")
        return
    with open(ROOT / "data" / "track.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(res[0]))
        w.writeheader(); w.writerows(res)
    for r in res:
        print(r)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 90)
