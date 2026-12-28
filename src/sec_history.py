"""Gewinn- und Umsatzhistorie (bis 12 Geschäftsjahre) aus den Pflichtmeldungen der US-Börsenaufsicht SEC -> data/sec_history.json.

Warum: Yahoo liefert nur etwa 4 Geschäftsjahre. Frühere Gewinneinbrüche (z. B. NVIDIA GJ 2020 und GJ 2023) bleiben damit unsichtbar.
Quelle: data.sec.gov (kostenlos, kein Key). Verwendet wird der Jahresüberschuss statt EPS, damit Aktiensplits keine Rolle spielen.
Nicht-US-Firmen mit 20-F/40-F sind enthalten, sofern sie XBRL melden. Fehlende Daten bleiben leer und werden nicht geschätzt.

Je Titel wird höchstens alle MAX_AGE_DAYS neu geladen. Schlägt ein Abruf fehl, bleibt der letzte Stand erhalten.
"""
import datetime as dt, json, os, sys, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from universe import load_universe

OUT = ROOT / "data" / "sec_history.json"
# Die SEC verlangt eine echte Kontaktangabe (Name und E-Mail) im User-Agent und höchstens 10 Abrufe je Sekunde; sonst antwortet sie mit 403.
# Sie kommt aus dem GitHub-Secret SEC_CONTACT und steht nie im Repo.
CONTACT = os.environ.get("SEC_CONTACT", "").strip()
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
MAX_AGE_DAYS = 7
MAX_YEARS = 12
ANNUAL_FORMS = ("10-K", "20-F", "40-F")
NI_TAGS = (("us-gaap", "NetIncomeLoss"), ("us-gaap", "ProfitLoss"),
           ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"), ("ifrs-full", "ProfitLoss"))
REV_TAGS = (("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"), ("us-gaap", "Revenues"), ("us-gaap", "SalesRevenueNet"),
            ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"), ("ifrs-full", "Revenue"), ("ifrs-full", "RevenueFromContractsWithCustomers"))


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": CONTACT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def annual(facts, taxonomy, tag):
    """{Geschäftsjahresende: Wert} für Zeiträume von rund einem Jahr. Bei Mehrfachmeldung zählt die jüngste; nur eine Währung je Position."""
    units = (((facts.get("facts") or {}).get(taxonomy) or {}).get(tag) or {}).get("units") or {}
    best = {}
    for entries in units.values():
        cur = {}
        for e in entries:
            if not str(e.get("form", "")).startswith(ANNUAL_FORMS) or not e.get("start") or not e.get("end") or e.get("val") is None:
                continue
            days = (dt.date.fromisoformat(e["end"]) - dt.date.fromisoformat(e["start"])).days
            if 345 <= days <= 385 and (e["end"] not in cur or str(e.get("filed", "")) >= cur[e["end"]][0]):
                cur[e["end"]] = (str(e.get("filed", "")), float(e["val"]))
        if len(cur) > len(best):
            best = cur
    return {k: v for k, (_, v) in best.items()}


def prev_year(ends, end):
    """Vorjahresende zu `end` (330 bis 400 Tage davor) oder None."""
    d = dt.date.fromisoformat(end)
    return next((x for x in ends if 330 <= (d - dt.date.fromisoformat(x)).days <= 400), None)


def parse_facts(facts):
    """[{end, ni, ni_chg, rev_chg}], alt -> neu. Veränderungen in % werden nur innerhalb derselben Position gerechnet (keine Mischung verschiedener Umsatzdefinitionen)."""
    ni_series = [s for s in (annual(facts, *t) for t in NI_TAGS) if s]
    if not ni_series:
        return []
    ni = max(ni_series, key=lambda s: (max(s), len(s)))     # aktuellste, dann längste Reihe
    revs = [s for s in (annual(facts, *t) for t in REV_TAGS) if s]
    out = []
    for end in sorted(ni)[-MAX_YEARS:]:
        p = prev_year(ni, end)
        ni_chg = (ni[end] / ni[p] - 1) * 100 if p and ni[p] > 0 else None       # nach einem Verlustjahr nicht sinnvoll
        rev_chg = None
        for s in revs:
            q = prev_year(s, end) if end in s else None
            if q and s[q] > 0:
                rev_chg = (s[end] / s[q] - 1) * 100
                break
        out.append({"end": end, "ni": ni[end], "ni_chg": None if ni_chg is None else round(ni_chg, 1), "rev_chg": None if rev_chg is None else round(rev_chg, 1)})
    return out


def load(path=None):
    p = Path(path or OUT)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def update(universe, cache, fetch=get_json, today=None, pause=0.15):
    """Aktualisiert den Cache. Gibt (cache, status) zurück; wirft nie wegen einzelner Titel."""
    today = today or dt.date.today()
    status = {}
    due = [u for u in universe if not cache.get(u["ticker"], {}).get("fetched")
           or (today - dt.date.fromisoformat(cache[u["ticker"]]["fetched"])).days >= MAX_AGE_DAYS]
    if not due:
        return cache, status
    try:
        ciks = {str(v["ticker"]).upper().replace(".", "-"): int(v["cik_str"]) for v in fetch(TICKERS_URL).values()}
    except Exception as e:
        return cache, {"*": f"Ticker-Liste nicht ladbar: {type(e).__name__} {getattr(e, 'code', '')}".strip()}
    for u in due:
        cik = ciks.get(u["yahoo"].upper().replace(".", "-"))
        if not cik:
            status[u["ticker"]] = "nicht bei der SEC gelistet"
            continue
        try:
            years = parse_facts(fetch(FACTS_URL.format(cik=cik)))
        except Exception as e:
            status[u["ticker"]] = f"Fehler: {type(e).__name__} {getattr(e, 'code', '')}".strip()
            continue
        if years:
            cache[u["ticker"]] = {"fetched": today.isoformat(), "cik": cik, "years": years}
            status[u["ticker"]] = f"ok ({len(years)} Jahre)"
        else:
            status[u["ticker"]] = "keine Jahreswerte"
        time.sleep(pause)
    return cache, status


def main():
    if "@" not in CONTACT:
        print("SEC_CONTACT nicht gesetzt: SEC-Historie übersprungen, vorhandener Stand bleibt")
        return
    uni = load_universe()
    cache, status = update(uni, load())
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(cache, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    have = sum(1 for u in uni if cache.get(u["ticker"], {}).get("years"))
    print(f"SEC-Historie: {have} von {len(uni)} Titeln, {sum(s.startswith('ok') for s in status.values())} neu geladen")
    for t, s in status.items():
        if not s.startswith("ok"):
            print(f"  {t}: {s}")


if __name__ == "__main__":
    main()
