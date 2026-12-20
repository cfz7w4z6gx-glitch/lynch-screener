"""Baut die Universum-Erweiterung (universe_ext.csv) mit dem Yahoo-Screener (yfinance.screen).

Lynch suchte vernachlässigte Werte: kleinere Unternehmen, wenig institutionell gehalten, wenig beachtet. Der Screener liefert nur die
Vorauswahl (Größe, Liquidität, positives Gewinnwachstum, vernünftiges KGV, institutioneller Anteil). Die eigentliche Prüfung
(Analystenabdeckung, EPS-Historie, PEG, Bilanz) macht der Screener danach je Titel.

Läuft in der GitHub Action und höchstens alle `max_age_days` Tage neu. Schlägt der Abruf fehl oder liefert er zu wenig, bleibt eine
vorhandene Datei unverändert. Das Ergebnis ist ohne Live-Test nur über Mocks geprüft.
"""
import csv, datetime as dt, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "universe_ext.csv"
COLS = ["ticker", "yahoo", "name", "category_override", "tier"]
PARAMS = dict(cap_min=5e8, cap_max=1e10, inst_max=65, eps_growth_min=5, pe_min=4, pe_max=40, vol_min=3e5, price_min=5,
              exchanges=("NMS", "NYQ"), max_names=100, page=250, max_pages=4, min_names=20, max_age_days=30)


def build_query(p=PARAMS):
    from yfinance import EquityQuery as Q
    return Q("and", [
        Q("eq", ["region", "us"]),
        Q("is-in", ["exchange", *p["exchanges"]]),
        Q("btwn", ["intradaymarketcap", p["cap_min"], p["cap_max"]]),
        Q("lt", ["pctheldinst", p["inst_max"]]),
        Q("gt", ["epsgrowth.lasttwelvemonths", p["eps_growth_min"]]),
        Q("btwn", ["peratio.lasttwelvemonths", p["pe_min"], p["pe_max"]]),
        Q("gt", ["avgdailyvol3m", p["vol_min"]]),
        Q("gt", ["eodprice", p["price_min"]]),
    ])


def fetch_quotes(p=PARAMS, screen=None, query=None, sleep=1.0):
    """Alle Seiten des Screeners. `screen` ist injizierbar (Tests)."""
    if screen is None:
        from yfinance import screen
    query = query if query is not None else build_query(p)
    quotes = []
    for page in range(p["max_pages"]):
        res = screen(query, offset=page * p["page"], size=p["page"], sortField="intradaymarketcap", sortAsc=False)
        batch = (res or {}).get("quotes") or []
        quotes += batch
        if len(batch) < p["page"]:
            break
        time.sleep(sleep)
    return quotes


def select(quotes, core_tickers, p=PARAMS):
    """Gewöhnliche Aktien ohne Dubletten und ohne Kernuniversum. Bei Überhang gleichmäßig über die Größenklassen verteilt (nicht nur die größten)."""
    seen, rows = set(core_tickers), []
    for q in quotes:
        sym = (q.get("symbol") or "").strip()
        if not sym or q.get("quoteType", "EQUITY") != "EQUITY" or "^" in sym or "=" in sym or "." in sym.replace("-", ""):
            continue
        t = sym.replace("-", ".")
        if t in seen:
            continue
        seen.add(t)
        rows.append({"ticker": t, "yahoo": sym, "name": q.get("shortName") or q.get("longName") or sym,
                     "mcap": q.get("marketCap") or 0})
    rows.sort(key=lambda r: -r["mcap"])
    n = p["max_names"]
    if len(rows) > n:
        step = len(rows) / n
        rows = [rows[int(i * step)] for i in range(n)]
    return [{"ticker": r["ticker"], "yahoo": r["yahoo"], "name": r["name"], "category_override": "", "tier": "ext"} for r in rows]


def is_fresh(path=None, max_age_days=30, today=None):
    path = path or OUT
    if not Path(path).exists():
        return False
    age = ((today or dt.date.today()) - dt.date.fromtimestamp(Path(path).stat().st_mtime)).days
    return age < max_age_days


def write(rows, path=None):
    with open(path or OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)


def main(force=False, screen=None):
    p = PARAMS
    if not force and is_fresh(OUT, p["max_age_days"]):
        print("universe_ext.csv ist aktuell, übersprungen")
        return 0
    try:
        quotes = fetch_quotes(p, screen=screen)
    except Exception as e:  # Netzwerk, API-Änderung
        print(f"Screener-Abruf fehlgeschlagen ({type(e).__name__}: {str(e)[:150]}); vorhandene Datei bleibt")
        return 1
    core = [r["ticker"] for r in csv.DictReader(open(ROOT / "tickers.csv", encoding="utf-8"))]
    rows = select(quotes, core, p)
    if len(rows) < p["min_names"]:
        print(f"Nur {len(rows)} Treffer (< {p['min_names']}); vorhandene Datei bleibt")
        return 1
    write(rows)
    print(f"{len(rows)} Titel in universe_ext.csv ({len(quotes)} Screener-Treffer)")
    return 0


if __name__ == "__main__":
    sys.exit(main(force="--force" in sys.argv))
