"""Lynch-Musterdepot (Papierdepot) auf Basis von docs/lynch.json.

Aufteilung der Arbeit:
- `mark`    läuft täglich in der GitHub Action: bewertet das Depot, schreibt NAV, Benchmark, Vorschläge. Handelt NIE.
- `propose` berechnet die regelbasierten Vorschläge (Käufe, Verkäufe, Kürzungen, Prüfungen).
- `order`   legt ausgewählte Vorschläge als offene Orders an (data/portfolio/orders.csv). Das macht die monatliche Review (Claude),
            nachdem die Story der Kandidaten qualitativ geprüft wurde.
- `fill`    bucht offene Orders zum ERÖFFNUNGSKURS der ersten US-Börsensitzung, die nach dem Zeitstempel der Daten beginnt
            (läuft in der GitHub Action, holt den Open per yfinance). Ergebnis: data/portfolio/trades.csv.
- `apply`   bucht Vorschläge sofort zum Datenlauf-Kurs (nur für Tests/Notfälle; die Review nutzt `order`).
- `init`    legt Konfiguration und Ledger an.

Ausführung: Eröffnungskurs der ersten Börsensitzung nach den Entscheidungsdaten, ganze Stücke, keine Gebühren, kein Slippage, nur Long, kein Hebel.
Alle Regeln stehen in PARAMS und in data/portfolio/config.json (dort änderbar, ohne Code).
"""
import argparse, csv, datetime as dt, json, math, sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lynch import peg_row

ROOT = Path(__file__).resolve().parent.parent
PDIR = ROOT / "data" / "portfolio"
VAL_LABEL = ["Sehr günstig", "Günstig", "Fair", "Teuer", "Sehr teuer", "Nicht bewertbar"]
TRADE_COLS = ["date", "ticker", "action", "shares", "price", "reason", "rule", "category", "row_label", "peg", "growth", "story_check", "note"]
ORDER_COLS = ["order_date", "data_ts", "ticker", "action", "shares", "decision_price", "reason", "rule", "category", "row_label", "peg", "growth", "story_check", "note", "status", "fill_date", "fill_price"]
NAV_COLS = ["date", "nav", "cash", "invested", "n_positions", "bench_price", "port_idx", "bench_idx", "drawdown_pct"]

PARAMS = {
    "start_cash": 30000.0, "currency": "USD", "benchmark": "SPY",
    "max_position_pct": 10.0,        # Obergrenze je Position beim Kauf
    "min_positions_sizing": 12,      # Sollgewicht = 100 % / max(12, Zahl der Positionen)
    "max_positions": 20,
    "sector_cap_pct": 35.0,          # beim Kauf geprüft
    "trim_threshold_pct": 12.0,      # Kürzung auf max_position_pct, wenn ein Gewicht darüber driftet
    # Kategorien (Playbook): Slow Grower und Asset Plays 0 %; Fast Grower nie über 30–40 %; Stalwarts 10–20 %; Zykliker 10–20 %; Turnarounds 20–50 %
    "buy_categories": ["fast_grower", "stalwart", "cyclical"],
    "category_cap_pct": {"fast_grower": 40.0, "stalwart": 20.0, "cyclical": 20.0, "turnaround": 20.0},      # erste Kaufrunde
    "category_soft_cap_pct": {"stalwart": 30.0, "cyclical": 30.0},   # zweite Runde nur, solange Cash über dem Cash-Ziel liegt (Obergrenzen = eigene Annahme)
    "cash_target_pct": 5.0,          # Lynch blieb voll investiert (Cash nur für Rückgaben): Ziel höchstens 5 % Cash, soweit zulässige Kandidaten da sind
    "buy_max_row": 1,                # Sehr günstig / Günstig (Punktwert)
    "buy_max_row_hi": 2,             # auch im schlechtesten Fall der Wachstumsspanne höchstens „Fair“
    "buy_qualities": ["A", "B"],
    "buy_max_fail": 3,               # verfehlte Tests; zusätzlich: erfüllt > verfehlt
    "buy_max_growth_fast": 50.0,     # Lynch warnt vor > 50 % Wachstum (ab 25 % nur Flag und Rang-Nachteil)
    "require_consistent_eps": True,  # Wachstumskategorien: stetige EPS-Historie und Historie stützt Prognose (kein „fail“)
    # Turnarounds: nur per Kategorie-Override, Bilanzfilter und Story-Check „intakt“ vor dem Kauf
    "turnaround_enabled": True, "turnaround_position_pct": 5.0, "turnaround_max_row": 2,
    "story_max_age_days": 60,        # ein Story-Check älter als das gilt als „offen“
    # Nachkauf (Memo 3b, Fast-Grower-Kapitel): Kurs mindestens so viel unter Einstand, Kaufkriterien weiter erfüllt, Story intakt
    "add_drop_pct": 15.0,
    # Verkauf
    "sell_fail": 5,                  # ab so vielen verfehlten Tests: Fundamentalverschlechterung
    "stalwart_sell_peg": 1.0,        # Stalwart: KGV über Wachstum („P > E“)
    "stalwart_pe_hist_max": 1.3,     # Stalwart: KGV über 130 % des eigenen Mehrjahresschnitts (und nicht unter dem Sektor-Median)
    "stalwart_gain_pct": 50.0,       # Stalwart: 30–50 % mitnehmen, in den nächsten Stalwart rotieren
    "fast_gain_story_pct": 50.0,     # Fast Grower: +50 % und Story „dubios“ -> verkaufen und rotieren
    "turnaround_review_gain_pct": 100.0,
    "drawdown_alarm_pct": 20.0,      # nur Alarm im Bericht, kein Zwangsverkauf
}


def ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


# ------------------------------------------------------------------ Ledger
def load_config(pdir=None):
    pdir = Path(pdir or PDIR)
    cfg = dict(PARAMS)
    p = pdir / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    return cfg


def read_trades(pdir=None):
    p = Path(pdir or PDIR) / "trades.csv"
    if not p.exists():
        return []
    rows = []
    for r in csv.DictReader(open(p, encoding="utf-8")):
        r["shares"] = int(float(r["shares"]))
        r["price"] = float(r["price"])
        rows.append(r)
    return rows


def write_trades(rows, pdir=None):
    pdir = Path(pdir or PDIR)
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "trades.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def positions_from(trades):
    """{ticker: {shares, cost, avg_cost, category, buy_date}} aus dem Ledger. Teilverkäufe mindern die Kosten anteilig."""
    pos = {}
    for t in sorted(trades, key=lambda r: r["date"]):
        k = t["ticker"]
        if t["action"] == "BUY":
            p = pos.setdefault(k, {"shares": 0, "cost": 0.0, "category": t.get("category"), "buy_date": t["date"]})
            if p["shares"] == 0:
                p["category"], p["buy_date"] = t.get("category"), t["date"]
            p["shares"] += t["shares"]
            p["cost"] += t["shares"] * t["price"]
        elif t["action"] == "SELL":
            p = pos.get(k)
            if not p or t["shares"] > p["shares"]:
                raise ValueError(f"Verkauf ohne Bestand: {k}")
            p["cost"] -= p["cost"] * t["shares"] / p["shares"]
            p["shares"] -= t["shares"]
            if p["shares"] == 0:
                del pos[k]
    for p in pos.values():
        p["avg_cost"] = p["cost"] / p["shares"]
    return pos


def cash_from(cfg, trades):
    c = cfg["start_cash"]
    for t in trades:
        c += (-1 if t["action"] == "BUY" else 1) * t["shares"] * t["price"]
    return c


def price_of(stocks, ticker, fallback):
    s = stocks.get(ticker)
    return s["price"] if s and ok(s.get("price")) else fallback


# ------------------------------------------------------------------ Orders (Ausführung zum Eröffnungskurs)
NY = ZoneInfo("America/New_York")


def session_open_utc(day):
    """Beginn der US-Börsensitzung (9:30 Uhr New York) am Kalendertag `day` als UTC-Zeitpunkt."""
    return dt.datetime.combine(day, dt.time(9, 30), tzinfo=NY).astimezone(dt.timezone.utc)


def parse_ts(ts):
    t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def fill_day(data_ts, bar_days):
    """Erster Handelstag aus bar_days (sortierte Kalendertage mit Kursbalken), dessen Eröffnung NACH dem Daten-Zeitstempel liegt."""
    ts = parse_ts(data_ts)
    for d in bar_days:
        if session_open_utc(d) > ts:
            return d
    return None


def read_orders(pdir=None):
    p = Path(pdir or PDIR) / "orders.csv"
    if not p.exists():
        return []
    rows = []
    for r in csv.DictReader(open(p, encoding="utf-8")):
        r["shares"] = int(float(r["shares"]))
        r["decision_price"] = float(r["decision_price"])
        rows.append(r)
    return rows


def write_orders(rows, pdir=None):
    pdir = Path(pdir or PDIR)
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "orders.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ORDER_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def pending_as_trades(orders):
    """Offene Orders als Pseudo-Trades zum Entscheidungskurs: reserviert Cash und Bestände, damit nichts doppelt bestellt wird."""
    return [{"date": o["order_date"], "ticker": o["ticker"], "action": o["action"], "shares": o["shares"], "price": o["decision_price"],
             "reason": o["reason"], "rule": o["rule"], "category": o["category"], "row_label": o["row_label"], "peg": o["peg"],
             "growth": o["growth"], "story_check": o["story_check"], "note": o["note"]} for o in orders if o["status"] == "pending"]


def create_orders(cfg, stocks, trades, orders, proposals, tickers, order_date, data_ts, note="", story="offen"):
    """Legt die gewählten Vorschläge als offene Orders an. `proposals` müssen mit trades + offenen Orders berechnet sein."""
    eff = list(trades) + pending_as_trades(orders)
    new = apply_trades(cfg, stocks, eff, proposals, tickers, order_date, note, story)[len(eff):]
    out = list(orders)
    for t in new:
        out.append({"order_date": order_date, "data_ts": parse_ts(data_ts).isoformat(), "ticker": t["ticker"], "action": t["action"],
                    "shares": t["shares"], "decision_price": t["price"], "reason": t["reason"], "rule": t["rule"], "category": t["category"],
                    "row_label": t["row_label"], "peg": t["peg"], "growth": t["growth"], "story_check": t["story_check"], "note": t["note"],
                    "status": "pending", "fill_date": "", "fill_price": ""})
    return out


def fill_orders(cfg, trades, orders, get_bars):
    """Bucht offene Orders. get_bars(ticker) -> {Kalendertag(date): Eröffnungskurs} der bisher vorhandenen Handelstage.
    Rückgabe: (trades, orders, Meldungen). Eine Order bleibt offen, solange die Sitzung nach dem Daten-Zeitstempel noch keinen Kurs hat."""
    trades = list(trades)
    orders = [dict(o) for o in orders]
    msgs = []
    for o in sorted([o for o in orders if o["status"] == "pending"], key=lambda o: (o["order_date"], o["action"] != "SELL")):
        bars = get_bars(o["ticker"]) or {}
        day = fill_day(o["data_ts"], sorted(bars))
        if day is None or not ok(bars.get(day)):
            continue
        price = round(float(bars[day]), 2)
        shares = o["shares"]
        if o["action"] == "BUY":
            cash = cash_from(cfg, trades)
            while shares > 0 and shares * price > cash + 1e-9:
                shares -= 1
        else:
            held = positions_from(trades).get(o["ticker"], {}).get("shares", 0)
            shares = min(shares, held)
        dev = (price / o["decision_price"] - 1) * 100
        if shares <= 0:
            o.update(status="cancelled", fill_date=day.isoformat(), fill_price=price)
            msgs.append(f"{o['ticker']}: Order gestrichen (kein Cash bzw. kein Bestand bei Open {price})")
            continue
        extra = f"Eröffnungskurs {day.isoformat()} {price:.2f} (Entscheidungskurs {o['decision_price']:.2f}, {dev:+.1f} %)"
        if shares != o["shares"]:
            extra += f"; Stückzahl {o['shares']} auf {shares} gekürzt (Cash)"
        trades.append({"date": day.isoformat(), "ticker": o["ticker"], "action": o["action"], "shares": shares, "price": price,
                       "reason": o["reason"], "rule": o["rule"], "category": o["category"], "row_label": o["row_label"], "peg": o["peg"],
                       "growth": o["growth"], "story_check": o["story_check"], "note": (o["note"] + " | " if o["note"] else "") + extra})
        o.update(status="filled", fill_date=day.isoformat(), fill_price=price)
        msgs.append(f"{o['action']} {o['ticker']} {shares} × {price:.2f} ({dev:+.1f} % ggü. Entscheidungskurs)")
    positions_from(trades)
    return trades, orders, msgs


def yf_open_bars(tickers, start):
    """Eröffnungskurse der Handelstage ab `start` per yfinance: {ticker: {date: open}}. Nur auf dem Runner nutzbar."""
    import yfinance as yf
    res = {}
    for t in sorted(set(tickers)):
        try:
            h = yf.Ticker(t).history(start=str(start), interval="1d", auto_adjust=False)
            res[t] = {i.date(): float(v) for i, v in h["Open"].dropna().items()}
        except Exception as e:
            print(f"WARN Open {t}: {e}")
            res[t] = {}
    return res


# ------------------------------------------------------------------ Story-Status
STORY_COLS = ["date", "ticker", "status", "note"]
STORY_STATES = ("intakt", "dubios", "gebrochen", "offen")


def read_stories(pdir=None):
    p = Path(pdir or PDIR) / "stories.csv"
    return list(csv.DictReader(open(p, encoding="utf-8"))) if p.exists() else []


def write_stories(rows, pdir=None):
    pdir = Path(pdir or PDIR)
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "stories.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=STORY_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def add_story(rows, ticker, status, note, date):
    if status not in STORY_STATES:
        raise ValueError(f"Status muss einer von {STORY_STATES} sein")
    return rows + [{"date": date, "ticker": ticker, "status": status, "note": note}]


def story_of(stories, ticker, as_of, max_age):
    """Jüngster Eintrag {status, date, note}; älter als max_age Tage zählt als „offen“. Kein Eintrag -> None."""
    mine = sorted((r for r in (stories or []) if r["ticker"] == ticker), key=lambda r: r["date"])
    if not mine:
        return None
    last = dict(mine[-1])
    try:
        age = (dt.date.fromisoformat(str(as_of)[:10]) - dt.date.fromisoformat(last["date"][:10])).days
    except (TypeError, ValueError):
        age = 0
    if age > max_age and last["status"] in ("intakt", "dubios"):
        last["status"] = "offen"
    return last


# ------------------------------------------------------------------ Regeln
def test_status(s, tid):
    return next((t["status"] for t in s.get("tests", []) if t["id"] == tid), None)


def eligible(cfg, s):
    """(True, "") oder (False, Grund) für Käufe der Kategorien in buy_categories."""
    if s.get("currency") != cfg["currency"]:
        return False, f"Kurswährung {s.get('currency')}"
    if not ok(s.get("price")) or s["price"] <= 0:
        return False, "kein Kurs"
    if s["category"] not in cfg["buy_categories"]:
        return False, f"Kategorie {s['category_label']} nicht kaufbar"
    if s["row"] > cfg["buy_max_row"]:
        return False, f"Bewertung {s['row_label']}"
    if s["row_hi"] > cfg["buy_max_row_hi"]:
        return False, f"Urteil unsicher ({s['range_label']})"
    if s["quality"] not in cfg["buy_qualities"]:
        return False, f"Datenqualität {s['quality']}"
    if s["fail"] > cfg["buy_max_fail"] or s["pass"] <= s["fail"]:
        return False, f"Tests {s['pass']}✓ {s['fail']}✗"
    if s["category"] == "fast_grower" and ok(s.get("growth")) and s["growth"] > cfg["buy_max_growth_fast"]:
        return False, f"Wachstum {s['growth']:.0f} % > {cfg['buy_max_growth_fast']:.0f} %"
    if s["category"] == "cyclical" and any("Peak-Risiko" in f for f in s["flags"]):
        return False, "Zyklus-Peak-Risiko"
    if cfg.get("require_consistent_eps", True) and s["category"] in ("fast_grower", "stalwart", "slow_grower"):
        if test_status(s, "eps_consistency") == "fail":
            return False, "EPS-Historie nicht stetig (Rückgänge oder Verlustjahr)"
        if test_status(s, "hist_support") == "fail":
            return False, "Historie stützt die Wachstumsprognose nicht"
    return True, ""


def eligible_turnaround(cfg, s):
    """Datenfilter für Turnarounds (Kategorie kommt per Override). Der Story-Check kommt zusätzlich und ist Pflicht."""
    if not cfg.get("turnaround_enabled") or s.get("category") != "turnaround":
        return False, "kein Turnaround-Pfad"
    if s.get("currency") != cfg["currency"] or not ok(s.get("price")) or s["price"] <= 0:
        return False, "Kurs/Währung"
    if s["row"] == 5 or s["row"] > cfg["turnaround_max_row"]:
        return False, f"Bewertung {s['row_label']}"
    if s["quality"] not in cfg["buy_qualities"]:
        return False, f"Datenqualität {s['quality']}"
    if s["fail"] > cfg["buy_max_fail"]:
        return False, f"Tests {s['pass']}✓ {s['fail']}✗"
    for tid, why in (("debt_equity", "Verschuldung zu hoch"), ("inventory", "Lager wächst schneller als Umsatz")):
        if test_status(s, tid) == "fail":
            return False, why
    if s.get("inventory_red") or s.get("debt_relapse"):
        return False, "Lager- oder Schuldenwarnsignal"
    return True, ""


def rank_key(s):
    # bei gleicher Bewertung und Stabilität: Wachstum ≤ 25 % vor > 25 % (Playbook-Warnzone), dann vernachlässigte Werte, Datenqualität, Testbilanz
    return (s["row"], 0 if s["stable"] else 1, 1 if s.get("g_warn") else 0, 0 if s.get("neglected") else 1, s["quality"],
            -(s["pass"] - s["fail"]), s["peg"] if ok(s.get("peg")) else 99)


def sell_reason(cfg, pos, s, story=None, gain=None):
    """(regel, text) oder None. Reihenfolge: Story, kategoriespezifische Playbook-Regeln, allgemeine Regeln."""
    cat, stat = s["category"], (story or {}).get("status")
    if stat == "gebrochen":
        return "S5", "Story-Check: These gebrochen, Fundamentaldaten haben sich geändert"
    if stat == "dubios" and cat == "fast_grower" and gain is not None and gain >= cfg["fast_gain_story_pct"]:
        return "S6", f"Fast Grower +{gain:.0f} % und Story dubios: verkaufen und rotieren"
    if cat == "fast_grower":
        if s["row"] == 4:
            return "S1", f"PEG über 2 („sehr negativ“, {s['metric']})"
    elif cat == "stalwart":
        peg, hr, pr = s.get("peg"), s.get("pe_hist_ratio"), s.get("pe_peer_ratio")
        if ok(peg) and peg > cfg["stalwart_sell_peg"]:
            return "S7", f"Stalwart: KGV über Wachstum (PEG {peg:.2f})"
        if ok(hr) and hr > cfg["stalwart_pe_hist_max"] and (pr is None or pr > 1.0):
            return "S7", f"Stalwart: KGV {hr:.2f}× über eigenem Mehrjahresschnitt"
        if gain is not None and gain >= cfg["stalwart_gain_pct"]:
            return "S8", f"Stalwart +{gain:.0f} %: mitnehmen und in nächsten Stalwart rotieren"
    else:
        if s["row"] == 4:
            return "S1", f"Sehr teuer ({s['metric']})"
        if s["row"] == 3 and s["row_lo"] >= 3:
            return "S1", f"Teuer, auch bei optimistischem Wachstum ({s['range_label']})"
    if s["fail"] >= cfg["sell_fail"]:
        return "S2", f"{s['fail']} verfehlte Tests (Fundamentalverschlechterung)"
    if pos.get("category") and cat != pos["category"] and s["row"] >= 2:
        return "S3", f"Kategorie von {pos['category']} zu {cat} gewechselt, Bewertung {s['row_label']}"
    if cat == "cyclical" and any("Peak-Risiko" in f for f in s["flags"]):
        return "S4", "Zykliker mit Gewinn-Peak-Risiko"
    if cat == "cyclical" and ok(s.get("eps_outlook_pct")) and s["eps_outlook_pct"] < -5 and (s.get("inventory_red") or test_status(s, "inventory") == "fail"):
        return "S9", f"Zykliker: Konsens erwartet {s['eps_outlook_pct']:.0f} % Gewinn und Lager wächst schneller als Umsatz"
    if cat == "turnaround" and s.get("inventory_red"):
        return "S10", "Turnaround: Lager wächst mehr als doppelt so schnell wie der Umsatz"
    if cat == "turnaround" and s.get("debt_relapse"):
        return "S11", "Turnaround: Schulden sanken mehrere Quartale und steigen wieder"
    return None


def newly_cyclical(pos, s):
    """Gehaltener Titel, den erst die Gewinnhistorie (nicht eine manuelle Vorgabe) nach dem Kauf zum Zykliker gemacht hat."""
    return (s.get("category") == "cyclical" and s.get("category_source") == "Gewinnhistorie"
            and pos.get("category") in ("fast_grower", "stalwart", "slow_grower"))


def held_view(pos, s):
    """Sicht für die Verkaufsregeln: neu erkannte Zykliker werden weiter nach ihrer Kaufkategorie (PEG) beurteilt, dazu kommt die Prüfung R7."""
    if not newly_cyclical(pos, s):
        return s
    row = peg_row(s["peg"]) if ok(s.get("peg")) and s["peg"] > 0 else s["row"] if s["row"] < 3 else 2
    return dict(s, category=pos["category"], row=row, row_lo=min(row, s["row_lo"]), metric=f"PEG {s['peg']:.2f}" if ok(s.get("peg")) else s["metric"])


def propose(cfg, stocks, trades, stories=None, as_of=None):
    """Regelbasierte Vorschläge. stocks = {ticker: Eintrag aus lynch.json}; stories = Zeilen aus stories.csv."""
    as_of = as_of or dt.date.today().isoformat()
    pos = positions_from(trades)
    cash = cash_from(cfg, trades)
    nav = cash + sum(p["shares"] * price_of(stocks, k, p["avg_cost"]) for k, p in pos.items())
    out, keep, freed = [], {}, 0.0
    story = lambda k: story_of(stories, k, as_of, cfg["story_max_age_days"])

    def item(action, ticker, shares, price, rule, reason, s=None):
        s = s or stocks.get(ticker) or {}
        return {"action": action, "ticker": ticker, "name": s.get("name", ticker), "shares": shares, "price": price,
                "value": round(shares * price, 2), "rule": rule, "reason": reason, "category": s.get("category"),
                "row_label": s.get("row_label"), "peg": s.get("peg"), "growth": s.get("growth"), "sector": s.get("sector")}

    for k, p in sorted(pos.items()):
        s = stocks.get(k)
        if not s:
            out.append(item("REVIEW", k, 0, p["avg_cost"], "R1", "keine Screener-Daten für diesen Titel"))
            keep[k] = p
            continue
        neu = newly_cyclical(p, s)
        if s["row"] == 5 and not neu:
            out.append(item("REVIEW", k, 0, s["price"], "R2", "Urteil nicht mehr bewertbar", s))
            keep[k] = p
            continue
        gain = (s["price"] / p["avg_cost"] - 1) * 100 if ok(s.get("price")) and p["avg_cost"] else None
        st = story(k)
        r = sell_reason(cfg, p, held_view(p, s), st, gain)
        if not r and neu:                     # S9 beruht auf Konsens und Lager, nicht auf dem Mehrjahresschnitt, und gilt deshalb sofort
            c = sell_reason(cfg, dict(p, category="cyclical"), dict(s, row=2, row_lo=2, flags=[]), st, gain)
            r = c if c and c[0] == "S9" else None
        if r:
            out.append(item("SELL", k, p["shares"], s["price"], r[0], r[1], s))
            freed += p["shares"] * s["price"]
            continue
        keep[k] = p
        if neu:
            out.append(item("REVIEW", k, 0, s["price"], "R7", f"Neu als Zykliker erkannt (gekauft als {p['category']}), Zykliker-Sicht: {s['row_label']} ({s['metric']}). "
                            "Prüfen: Zyklusphase, Lager, Gewinnausblick; ist die These widerlegt, Story auf ‚gebrochen‘ setzen", s))
        if s["quality"] == "C":
            out.append(item("REVIEW", k, 0, s["price"], "R3", "Datenqualität C: Wachstumsquelle prüfen", s))
        if st and st["status"] == "dubios":
            out.append(item("REVIEW", k, 0, s["price"], "R4", f"Story-Check „dubios“: {st.get('note', '')}", s))
        if s["category"] == "fast_grower" and ok(s.get("gm_change_pp")) and s["gm_change_pp"] < -3:
            out.append(item("REVIEW", k, 0, s["price"], "R5", f"Bruttomarge {s['gm_change_pp']:.1f} PP: Wettbewerb prüfen", s))
        if s["category"] == "turnaround" and gain is not None and gain >= cfg["turnaround_review_gain_pct"]:
            out.append(item("REVIEW", k, 0, s["price"], "R6", f"Turnaround +{gain:.0f} %: ist die Wende abgeschlossen und allgemein bekannt?", s))
    # Kürzungen
    for k, p in sorted(keep.items()):
        s = stocks.get(k)
        if not s or not ok(s.get("price")):
            continue
        w = p["shares"] * s["price"] / nav * 100
        if w > cfg["trim_threshold_pct"]:
            target = math.floor(cfg["max_position_pct"] / 100 * nav / s["price"])
            n = p["shares"] - target
            if n > 0:
                out.append(item("TRIM", k, n, s["price"], "T1", f"Gewicht {w:.1f} % > {cfg['trim_threshold_pct']:.0f} %, zurück auf {cfg['max_position_pct']:.0f} %", s))
                freed += n * s["price"]
    # Kandidaten (Kategorien nach Playbook), Turnarounds nur mit Story-Check
    cands, tstory = [], []
    for k, s in stocks.items():
        if k in keep:
            continue
        if s.get("category") == "turnaround":
            good, _ = eligible_turnaround(cfg, s)
            if good:
                st = story(k)
                (cands if st and st["status"] == "intakt" else tstory).append(s)
        elif eligible(cfg, s)[0]:
            st = story(k)
            if st and st["status"] == "gebrochen":
                continue                      # nur eine gebrochene These sperrt den Kauf; „dubios“ ist ein Review-Punkt
            cands.append(s)
    cands.sort(key=rank_key)
    for s in sorted(tstory, key=rank_key):
        out.append(item("STORY", s["ticker"], 0, s["price"], "B2", f"Turnaround-Kandidat ({s['metric']}): Story-Check nötig (Plan, Überleben, Bilanz), dann ‚story {s['ticker']} intakt …‘", s))
    n_target = min(cfg["max_positions"], len(keep) + len(cands))
    w = min(cfg["max_position_pct"], 100.0 / max(cfg["min_positions_sizing"], n_target))
    cash_after = cash + freed
    sector_w, cat_w = {}, {}
    for k, p in keep.items():
        s = stocks.get(k) or {}
        v = p["shares"] * price_of(stocks, k, p["avg_cost"]) / nav * 100
        sector_w[s.get("sector") or "?"] = sector_w.get(s.get("sector") or "?", 0.0) + v
        cat_w[s.get("category") or p.get("category")] = cat_w.get(s.get("category") or p.get("category"), 0.0) + v
    n_pos = len(keep)

    def room(s, cost, caps):
        sec, cat = s.get("sector") or "?", s["category"]
        if sector_w.get(sec, 0.0) + cost / nav * 100 > cfg["sector_cap_pct"] + 1e-9:
            return False
        cap = caps.get(cat)
        return not (cap is not None and cat_w.get(cat, 0.0) + cost / nav * 100 > cap + 1e-9)

    def book(s, cost):
        nonlocal cash_after
        cash_after -= cost
        sec = s.get("sector") or "?"
        sector_w[sec] = sector_w.get(sec, 0.0) + cost / nav * 100
        cat_w[s["category"]] = cat_w.get(s["category"], 0.0) + cost / nav * 100

    # Nachkäufe: Kurs deutlich unter Einstand, Kaufkriterien weiter erfüllt, Story intakt
    for k, p in sorted(keep.items()):
        s = stocks.get(k)
        if not s or not ok(s.get("price")) or s["price"] > p["avg_cost"] * (1 - cfg["add_drop_pct"] / 100):
            continue
        if not eligible(cfg, s)[0]:
            continue
        st = story(k)
        if not st or st["status"] != "intakt":
            out.append(item("STORY", k, 0, s["price"], "A0", f"Kurs {(s['price'] / p['avg_cost'] - 1) * 100:.0f} % unter Einstand, Kaufkriterien erfüllt: Story-Check für Nachkauf nötig", s))
            continue
        val = p["shares"] * s["price"]
        shares = math.floor((cfg["max_position_pct"] / 100 * nav - val) / s["price"])
        cost = shares * s["price"]
        if shares >= 1 and cost <= cash_after + 1e-9 and room(s, cost, {}):
            out.append(item("ADD", k, shares, s["price"], "A1", f"Nachkauf: Kurs {(s['price'] / p['avg_cost'] - 1) * 100:.0f} % unter Einstand, Story intakt, {s['row_label']} ({s['metric']})", s))
            book(s, cost)

    bought = set()

    def attempt(s, weight, caps):
        nonlocal n_pos
        if n_pos >= cfg["max_positions"]:
            return
        shares = math.floor(weight / 100 * nav / s["price"])
        cost = shares * s["price"]
        if shares < 1 or cost > cash_after + 1e-9 or not room(s, cost, caps):
            return
        out.append(item("BUY", s["ticker"], shares, s["price"], "B1",
                        f"{s['category_label']}, {s['row_label']} ({s['metric']}), Wachstum {s['growth']:.1f} % ({s['growth_low']:.0f}–{s['growth_high']:.0f}), {s['pass']}✓ {s['fail']}✗, Daten {s['quality']}", s))
        book(s, cost)
        bought.add(s["ticker"])
        n_pos += 1

    wt = lambda s: min(w, cfg["turnaround_position_pct"]) if s["category"] == "turnaround" else w
    for s in cands:                                                   # Runde 1: harte Kategorie-Obergrenzen
        attempt(s, wt(s), cfg["category_cap_pct"])
    soft = {**cfg["category_cap_pct"], **cfg["category_soft_cap_pct"]}
    if cash_after / nav * 100 > cfg["cash_target_pct"]:               # Runde 2: Cash-Ziel (voll investiert), weiche Grenzen für Stalwarts/Zykliker
        for s in cands:
            if s["ticker"] not in bought and cash_after / nav * 100 > cfg["cash_target_pct"]:
                attempt(s, wt(s), soft)
    return {"nav": nav, "cash": cash, "target_weight_pct": w, "n_candidates": len(cands), "proposals": out}


def skipped_candidates(cfg, stocks, trades, stories=None, as_of=None):
    """Gut bewertete Titel, die nur wegen Sektor-/Kategorielimit, Cash oder Positionszahl nicht im Kaufvorschlag stehen (für den Bericht)."""
    held = set(positions_from(trades))
    res = propose(cfg, stocks, trades, stories, as_of)
    bought = {p["ticker"] for p in res["proposals"] if p["action"] == "BUY"}
    blocked = lambda k: (story_of(stories, k, as_of or dt.date.today().isoformat(), cfg["story_max_age_days"]) or {}).get("status") == "gebrochen"
    return [k for k, s in stocks.items() if k not in held and k not in bought and s.get("category") != "turnaround" and eligible(cfg, s)[0] and not blocked(k)]


# ------------------------------------------------------------------ Ausführung
def apply_trades(cfg, stocks, trades, proposals, tickers, date, note="", story="offen"):
    """Fügt die gewählten Vorschläge (BUY/SELL/TRIM) dem Ledger hinzu. Rückgabe: neue Liste von Trades."""
    new = list(trades)
    by = {p["ticker"]: p for p in proposals if p["action"] in ("BUY", "ADD", "SELL", "TRIM")}
    cash = cash_from(cfg, trades)
    for t in tickers:
        p = by.get(t)
        if not p:
            raise ValueError(f"kein ausführbarer Vorschlag für {t}")
        action = "BUY" if p["action"] in ("BUY", "ADD") else "SELL"
        amount = p["shares"] * p["price"]
        if action == "BUY":
            if amount > cash + 1e-9:
                raise ValueError(f"nicht genug Cash für {t}")
            cash -= amount
        else:
            cash += amount
        prev = next((x["story_check"] for x in reversed(new) if x["ticker"] == t and x["action"] == "BUY"), "")
        new.append({"date": date, "ticker": t, "action": action, "shares": p["shares"], "price": p["price"],
                    "reason": p["reason"], "rule": p["rule"], "category": p.get("category"), "row_label": p.get("row_label"),
                    "peg": "" if p.get("peg") is None else round(p["peg"], 3),
                    "growth": "" if p.get("growth") is None else round(p["growth"], 2),
                    "story_check": (prev if p["action"] == "ADD" and story == "offen" else story) if action == "BUY" else "", "note": note or ("Nachkauf" if p["action"] == "ADD" else "")})
    positions_from(new)       # validiert Bestände
    return new


def set_story(trades, ticker, text):
    """Trägt den Story-Check beim jüngsten Kauf des Titels ein (z. B. „ok: Cloud-Backlog, Risiko Verschuldung“)."""
    for t in reversed(trades):
        if t["ticker"] == ticker and t["action"] == "BUY":
            t["story_check"] = text
            return trades
    raise ValueError(f"kein Kauf von {ticker} im Ledger")


# ------------------------------------------------------------------ Bewertung / Ausgabe
def read_nav(pdir=None):
    p = Path(pdir or PDIR) / "nav.csv"
    return list(csv.DictReader(open(p, encoding="utf-8"))) if p.exists() else []


def mark(cfg, stocks, trades, as_of, bench_price, nav_rows):
    """Neue NAV-Zeile für as_of (gleiches Datum wird ersetzt). Rückgabe: (nav_rows, summary)."""
    pos = positions_from(trades)
    cash = cash_from(cfg, trades)
    invested = sum(p["shares"] * price_of(stocks, k, p["avg_cost"]) for k, p in pos.items())
    nav = cash + invested
    rows = [r for r in nav_rows if r["date"] != as_of]
    base = cfg.get("bench_start_price") or next((float(r["bench_price"]) for r in rows if r.get("bench_price")), None)
    if base is None and ok(bench_price):
        base = bench_price
    peak = max([float(r["nav"]) for r in rows] + [nav])
    row = {"date": as_of, "nav": round(nav, 2), "cash": round(cash, 2), "invested": round(invested, 2), "n_positions": len(pos),
           "bench_price": "" if not ok(bench_price) else round(bench_price, 4),
           "port_idx": round(nav / cfg["start_cash"] * 100, 3),
           "bench_idx": "" if not (ok(bench_price) and base) else round(bench_price / base * 100, 3),
           "drawdown_pct": round((nav / peak - 1) * 100, 2)}
    rows.append(row)
    rows.sort(key=lambda r: r["date"])
    return rows, row


def build_output(cfg, stocks, trades, nav_rows, as_of, stories=None, orders=None):
    pos = positions_from(trades)
    res = propose(cfg, stocks, trades, stories, as_of)
    eff = list(trades) + pending_as_trades(orders or [])          # offene Orders sind für neue Vorschläge schon reserviert
    res_p = propose(cfg, stocks, eff, stories, as_of) if len(eff) != len(trades) else res
    nav = res["nav"]
    plist, sectors, cats = [], {}, {}
    for k, p in sorted(pos.items()):
        s = stocks.get(k) or {}
        pr = price_of(stocks, k, p["avg_cost"])
        val = p["shares"] * pr
        sec = s.get("sector") or "?"
        sectors[sec] = sectors.get(sec, 0.0) + val / nav * 100
        cats[s.get("category_label") or p.get("category") or "?"] = cats.get(s.get("category_label") or p.get("category") or "?", 0.0) + val / nav * 100
        st = story_of(stories, k, as_of, cfg["story_max_age_days"]) or {}
        buy = next((t for t in reversed(trades) if t["ticker"] == k and t["action"] == "BUY"), {})
        plist.append({"ticker": k, "name": s.get("name", k), "sector": sec, "shares": p["shares"], "avg_cost": p["avg_cost"], "price": pr,
                      "value": val, "weight_pct": val / nav * 100, "pnl_pct": (pr / p["avg_cost"] - 1) * 100, "pnl_usd": val - p["cost"],
                      "buy_date": p["buy_date"], "category_buy": p.get("category"), "category_now": s.get("category_label"),
                      "row_now": s.get("row_label"), "range_now": s.get("range_label"), "quality": s.get("quality"),
                      "peg": s.get("peg"), "growth": s.get("growth"), "story_check": buy.get("story_check", ""), "story_status": st.get("status", "offen"), "story_note": st.get("note", ""), "flags": s.get("flags", [])})
    last = nav_rows[-1] if nav_rows else None
    bench_idx = next((float(r["bench_idx"]) for r in reversed(nav_rows) if r.get("bench_idx")), None)
    port_idx = nav / cfg["start_cash"] * 100
    summary = {"nav": nav, "cash": res["cash"], "cash_pct": res["cash"] / nav * 100, "invested_pct": 100 - res["cash"] / nav * 100,
               "return_pct": port_idx - 100, "bench_return_pct": None if bench_idx is None else bench_idx - 100,
               "excess_pct": None if bench_idx is None else port_idx - bench_idx,
               "drawdown_pct": float(last["drawdown_pct"]) if last else 0.0, "n_positions": len(pos),
               "drawdown_alarm": bool(last and float(last["drawdown_pct"]) <= -cfg["drawdown_alarm_pct"]),
               "target_weight_pct": res["target_weight_pct"], "n_candidates": res["n_candidates"]}
    return {"as_of": as_of, "params": cfg, "summary": summary, "positions": plist,
            "sectors": [{"sector": k, "weight_pct": v} for k, v in sorted(sectors.items(), key=lambda x: -x[1])],
            "categories": [{"category": k, "weight_pct": v} for k, v in sorted(cats.items(), key=lambda x: -x[1])],
            "proposals": res_p["proposals"], "skipped_candidates": skipped_candidates(cfg, stocks, eff, stories, as_of),
            "nav": [{k: (None if v == "" else (v if k == "date" else float(v))) for k, v in r.items()} for r in nav_rows],
            "pending_orders": [o for o in (orders or []) if o["status"] == "pending"],
            "trades": trades[-60:][::-1]}


def write_nav(rows, pdir=None):
    pdir = Path(pdir or PDIR)
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "nav.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=NAV_COLS)
        w.writeheader()
        w.writerows(rows)


# ------------------------------------------------------------------ CLI
def load_stocks():
    d = json.loads((ROOT / "docs" / "lynch.json").read_text(encoding="utf-8"))
    return {s["ticker"]: s for s in d["stocks"]}, d["as_of"]


def cmd_init(args):
    PDIR.mkdir(parents=True, exist_ok=True)
    cfg = dict(PARAMS)
    if args.cash:
        cfg["start_cash"] = float(args.cash)
    cfg["start_date"] = args.date or dt.date.today().isoformat()
    (PDIR / "config.json").write_text(json.dumps(cfg, indent=1, ensure_ascii=False), encoding="utf-8")
    if not (PDIR / "trades.csv").exists():
        write_trades([])
    print("Depot angelegt:", cfg["start_cash"], cfg["currency"], "ab", cfg["start_date"])


def data_timestamp(args=None):
    """Zeitstempel der Daten, auf denen die Entscheidung beruht: --data-ts oder generated_utc aus docs/lynch.json."""
    ts = getattr(args, "data_ts", None)
    if ts:
        return parse_ts(ts).isoformat()
    d = json.loads((ROOT / "docs" / "lynch.json").read_text(encoding="utf-8"))
    if not d.get("generated_utc"):
        raise SystemExit("docs/lynch.json hat kein generated_utc: --data-ts angeben (Zeitpunkt des Datenlaufs, UTC)")
    return parse_ts(d["generated_utc"]).isoformat()


def cmd_order(args):
    cfg = load_config()
    stocks, as_of = load_stocks()
    trades, orders = read_trades(), read_orders()
    eff = trades + pending_as_trades(orders)
    order_date = args.date or dt.datetime.now(dt.timezone.utc).date().isoformat()
    res = propose(cfg, stocks, eff, read_stories(), as_of)
    tickers = args.tickers or [p["ticker"] for p in res["proposals"] if p["action"] in ("BUY", "ADD", "SELL", "TRIM")]
    ts = data_timestamp(args)
    new = create_orders(cfg, stocks, trades, orders, res["proposals"], tickers, order_date, ts, args.note or "", args.story or "offen")
    stories = read_stories()
    for o in new[len(orders):]:
        st = story_of(stories, o["ticker"], as_of, cfg["story_max_age_days"])
        if st and o["action"] == "BUY":
            o["story_check"] = f"{st['status']}: {st['note']}"
    write_orders(new)
    d0 = parse_ts(ts).date()
    first = fill_day(ts, [d for d in (d0 + dt.timedelta(days=i) for i in range(6)) if d.weekday() < 5])
    print(f"{len(new) - len(orders)} Orders angelegt (Ausführung zum Eröffnungskurs, frühestens {first}):", ", ".join(tickers))


def cmd_fill(args):
    cfg = load_config()
    orders = read_orders()
    pend = [o for o in orders if o["status"] == "pending"]
    if not pend:
        print("keine offenen Orders")
        return
    start = min(parse_ts(o["data_ts"]).date() for o in pend) - dt.timedelta(days=1)
    bench = cfg.get("benchmark", "SPY")
    bars = yf_open_bars([o["ticker"] for o in pend] + [bench], start)
    trades = read_trades()
    new_trades, new_orders, msgs = fill_orders(cfg, trades, orders, lambda t: bars.get(t, {}))
    for m in msgs:
        print(m)
    if not msgs:
        print(f"{len(pend)} Orders weiter offen (Sitzung noch nicht eröffnet oder keine Kurse)")
        return
    write_trades(new_trades)
    write_orders(new_orders)
    if not cfg.get("bench_start_price"):
        day = next((dt.date.fromisoformat(o["fill_date"]) for o in new_orders if o["status"] == "filled"), None)
        b = bars.get(bench, {}).get(day) if day else None
        if ok(b):
            raw = json.loads((PDIR / "config.json").read_text(encoding="utf-8"))
            raw["bench_start_price"] = round(float(b), 4)
            (PDIR / "config.json").write_text(json.dumps(raw, indent=1, ensure_ascii=False), encoding="utf-8")
            print(f"Benchmark-Start {bench}: Open {day} {b:.2f}")


def cmd_propose(args):
    cfg = load_config()
    stocks, as_of = load_stocks()
    res = propose(cfg, stocks, read_trades() + pending_as_trades(read_orders()), read_stories(), as_of)
    print(f"NAV {res['nav']:.2f} | Cash {res['cash']:.2f} | Sollgewicht {res['target_weight_pct']:.2f} % | Kandidaten {res['n_candidates']}")
    for p in res["proposals"]:
        print(f"{p['action']:6} {p['ticker']:6} {p['shares']:4} × {p['price']:.2f} = {p['value']:>9.2f}  [{p['rule']}] {p['reason']}")


def cmd_apply(args):
    cfg = load_config()
    stocks, as_of = load_stocks()
    trades = read_trades()
    res = propose(cfg, stocks, trades, read_stories(), args.date or as_of)
    tickers = args.tickers or [p["ticker"] for p in res["proposals"] if p["action"] in ("BUY", "ADD", "SELL", "TRIM")]
    new = apply_trades(cfg, stocks, trades, res["proposals"], tickers, args.date or as_of, args.note or "", args.story or "offen")
    write_trades(new)
    print(f"{len(new) - len(trades)} Trades ausgeführt:", ", ".join(tickers))


def cmd_story(args):
    """story TICKER TEXT [--status intakt|dubios|gebrochen|offen]: mit --status wird der Story-Status geführt (stories.csv), der Verkaufs-, Nachkauf- und Turnaround-Regeln steuert."""
    trades = read_trades()
    if args.status:
        _, as_of = load_stocks()
        write_stories(add_story(read_stories(), args.ticker, args.status, args.text, args.date or as_of))
        try:
            write_trades(set_story(trades, args.ticker, f"{args.status}: {args.text}"))
        except ValueError:
            pass                     # Titel noch nicht im Depot (z. B. Turnaround-Kandidat vor dem Kauf)
    else:
        write_trades(set_story(trades, args.ticker, args.text))
    print("Story-Check eingetragen:", args.ticker, args.status or "")


def cmd_mark(args):
    if not (PDIR / "config.json").exists():
        print("Depot nicht angelegt (python src/portfolio.py init), nichts zu bewerten")
        return
    cfg = load_config()
    stocks, as_of = load_stocks()
    raw = json.loads((ROOT / "data" / "raw.json").read_text(encoding="utf-8"))
    bench = (raw.get("benchmark") or {}).get("price")
    trades = read_trades()
    rows, row = mark(cfg, stocks, trades, as_of, bench, read_nav())
    write_nav(rows)
    out = build_output(cfg, stocks, trades, rows, as_of, read_stories(), read_orders())
    (ROOT / "docs" / "portfolio.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    s = out["summary"]
    print(f"NAV {s['nav']:.2f} ({s['return_pct']:+.2f} %), Benchmark {s['bench_return_pct'] if s['bench_return_pct'] is None else round(s['bench_return_pct'], 2)} %, Cash {s['cash_pct']:.0f} %, Drawdown {s['drawdown_pct']:.1f} %")
    if s["drawdown_alarm"]:
        print("ALARM: Drawdown-Budget überschritten")
    for p in out["proposals"]:
        print(f"  Vorschlag {p['action']} {p['ticker']} ({p['rule']}): {p['reason']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init"); i.add_argument("--cash"); i.add_argument("--date"); i.set_defaults(f=cmd_init)
    sub.add_parser("propose").set_defaults(f=cmd_propose)
    o = sub.add_parser("order"); o.add_argument("tickers", nargs="*"); o.add_argument("--date"); o.add_argument("--data-ts", dest="data_ts"); o.add_argument("--note"); o.add_argument("--story"); o.set_defaults(f=cmd_order)
    sub.add_parser("fill").set_defaults(f=cmd_fill)
    a = sub.add_parser("apply"); a.add_argument("tickers", nargs="*"); a.add_argument("--date"); a.add_argument("--note"); a.add_argument("--story"); a.set_defaults(f=cmd_apply)
    sub.add_parser("mark").set_defaults(f=cmd_mark)
    sc = sub.add_parser("story"); sc.add_argument("ticker"); sc.add_argument("text"); sc.add_argument("--status", choices=STORY_STATES); sc.add_argument("--date"); sc.set_defaults(f=cmd_story)
    args = ap.parse_args()
    args.f(args)


if __name__ == "__main__":
    main()
