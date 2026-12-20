"""Lynch-Prüfungen nach der Logik des Deep-Dive-Tools (Modus „Peter Lynch“).

Eingabe: data/raw.json + tickers.csv. Ausgabe: data/lynch.csv, docs/lynch.json.
Alle Schwellen stehen in den Funktionen; Abweichungen zum Tool sind im README genannt.
"""
import csv, json, math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GROWTH_CATS = ("slow_grower", "stalwart", "fast_grower")
CAT_LABEL = {"slow_grower": "Slow Grower", "stalwart": "Stalwart", "fast_grower": "Fast Grower",
             "cyclical": "Cyclical", "turnaround": "Turnaround", "asset_play": "Asset Play"}
VAL_LABEL = ["Sehr günstig", "Günstig", "Fair", "Teuer", "Sehr teuer", "Nicht bewertbar"]
BANK_SECTORS = ("Financial Services",)


def ok(x):
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def growth(r):
    """Reihenfolge: FMP (Forward-CAGR) > eigene Konsens-Datei (overrides.csv) > Yahoo +5y > Yahoo nächstes GJ > Historie."""
    if ok(r.get("g_fmp")):
        return r["g_fmp"], "FMP-Konsens, Forward-CAGR (3 J.)"
    if ok(r.get("g_override")):
        return r["g_override"], "Konsens 3 J. Stand " + str(r.get("g_override_asof", "?"))
    if ok(r.get("g_lt")):
        return r["g_lt"], "Konsens langfristig (+5y)"
    if ok(r.get("g_1y")):
        return r["g_1y"], "Konsens nächstes GJ (Ersatz)"
    if ok(r.get("g_hist")):
        return r["g_hist"], "historisch (EPS-CAGR)"
    return None, ""


def auto_category(r, g, override):
    if override:
        return override
    if g is None:
        return "stalwart"
    return "slow_grower" if g < 8 else "stalwart" if g < 18 else "fast_grower"


def tests(r, cat, g, basis):
    """Liste von {id,label,value,status,rule}. status: pass|fail|neutral|unknown."""
    T = []
    add = lambda i, l, v, s, rule: T.append({"id": i, "label": l, "value": v, "status": s, "rule": rule})
    gc = cat in GROWTH_CATS
    pe = r.get("pe_ttm") if ok(r.get("pe_ttm")) and r["pe_ttm"] > 0 else None
    y = r["div_yield"] if ok(r.get("div_yield")) else 0.0
    price = r.get("price")

    if pe and g is not None:
        q = (g + y) / pe
        add("lynch_ratio", "Lynch-Verhältnis (Wachstum + Div.) ÷ KGV", round(q, 2),
            "neutral" if not gc else "pass" if q >= 1.5 else "neutral" if q >= 1 else "fail", "≥1,5 erfüllt, ≥1 neutral")
    else:
        add("lynch_ratio", "Lynch-Verhältnis", None, "unknown", "braucht positives KGV und Wachstum")
    if pe and g is not None and g > 0:
        p = pe / g
        add("peg", "PEG (Trailing-KGV ÷ Wachstum)", round(p, 2),
            "neutral" if not gc else "pass" if p <= 1 else "neutral" if p <= 2 else "fail", "≤1 erfüllt, ≤2 neutral, >2 verfehlt")
    else:
        add("peg", "PEG", None, "unknown", "braucht positives Wachstum")
    if g is not None:
        st = "neutral"
        if cat == "fast_grower":
            st = "fail" if g > 50 else "neutral" if g > 25 else "pass" if g >= 18 else "fail"
        elif cat == "stalwart":
            st = "pass" if 8 <= g <= 15 else "neutral"
        elif cat == "slow_grower":
            st = "pass" if g <= 6 else "neutral"
        add("growth_fit", "Wachstum passt zur Kategorie", round(g, 1), st, "Fast: 18–25 % erfüllt, >50 % verfehlt · Stalwart 8–15 % · Slow ≤6 %")
    pe5 = r.get("pe_5y_avg")
    if pe and ok(pe5) and pe5 > 0:
        add("pe_hist", "KGV vs. eigener Mehrjahresschnitt", f"{pe:.1f} vs. {pe5:.1f}", "neutral" if cat == "cyclical" else "pass" if pe < pe5 else "fail", "unter Schnitt erfüllt (Zykliker neutral)")
    de = r.get("de")
    if ok(de):
        add("debt_equity", "Schulden ÷ Eigenkapital (%)", round(de, 0), "fail" if de < 0 else "pass" if de <= 25 else "neutral" if de <= 80 else "fail", "≤25 % erfüllt, ≤80 % neutral")
    # Nettocash je Aktie nur bei gleicher Währung von Kurs und Bilanz
    same_ccy = r.get("currency") and r.get("currency") == r.get("fin_currency")
    ltd = r.get("lt_debt") if ok(r.get("lt_debt")) else r.get("total_debt")
    if same_ccy and ok(r.get("cash")) and ok(ltd) and ok(r.get("shares")) and r["shares"] > 0 and price:
        nc = (r["cash"] - ltd) / r["shares"]
        st = "pass" if nc > 0 else "fail" if cat in ("turnaround", "asset_play") else "neutral"
        add("net_cash", "Nettocash je Aktie (Cash − langfr. Schulden)", f"{nc:.2f} ({nc / price * 100:.0f} % des Kurses)", st, "positiv erfüllt; bei Turnaround/Asset Play negativ = verfehlt")
    inv, sg = r.get("inventory_growth"), r.get("sales_growth")
    if ok(inv) and ok(sg):
        add("inventory", "Lagerbestand vs. Umsatz (YoY, %)", f"{inv:.1f} vs. {sg:.1f}", "pass" if inv <= sg + 5 else "fail", "Lager darf nicht schneller wachsen als Umsatz (+5 Pkt. Toleranz)")
    inst = r.get("inst_pct")
    if ok(inst):
        add("institutions", "Institutioneller Anteil (%)", round(inst, 0), "pass" if inst < 50 else "neutral" if inst <= 65 else "fail", "<50 % erfüllt, ≤65 % neutral")
    sc = r.get("share_change")
    if ok(sc):
        add("buybacks", "Aktienanzahl ggü. Vorjahr (%)", round(sc, 1), "pass" if sc < -0.5 else "neutral" if sc <= 2 else "fail", "Rückkäufe erfüllt, Verwässerung >2 % verfehlt")
    if cat in ("slow_grower", "stalwart") and ok(r.get("payout")):
        add("dividend", "Ausschüttungsquote (%)", round(r["payout"], 0), "pass" if r["payout"] <= 60 else "neutral", "≤60 % erfüllt (Erhöhungsjahre nicht verfügbar)")
    return T


def valuation_row(r, cat, g, peg):
    """Zeile der Matrix. Nicht Tool-Regel, sondern Lynchs PEG-Aussage: ≤0,5 sehr günstig, ≤0,9 günstig, ≤1,2 fair, ≤2 teuer."""
    notes = []
    if cat == "turnaround":
        ev = r.get("ev_fcf")
        if not ok(ev):
            return 5, "EV/FCF n.m.", notes
        notes.append("Turnaround bewertet über EV/FCF (Ersatzmaß)")
        return (0 if ev <= 20 else 1 if ev <= 30 else 2 if ev <= 45 else 3 if ev <= 80 else 4), f"EV/FCF {ev:.1f}", notes
    if cat == "asset_play":
        pe = r.get("pe_ttm")
        if not ok(pe) or not ok(r.get("cash")) or not ok(r.get("mcap")) or not r["mcap"]:
            return 5, "KGV ex Cash n.m.", notes
        nd = (r.get("total_debt") or 0) - r["cash"]
        cashshare = max(0.0, -nd) / r["mcap"]
        x = pe * (1 - cashshare)
        notes.append("Asset Play bewertet über KGV ex Nettocash (Ersatzmaß)")
        return (0 if x <= 12 else 1 if x <= 16 else 2 if x <= 22 else 3 if x <= 30 else 4), f"KGV ex Cash {x:.1f}", notes
    if peg is None or g is None or g <= 0:
        return 5, "PEG n.m.", notes
    row = 0 if peg <= 0.5 else 1 if peg <= 0.9 else 2 if peg <= 1.2 else 3 if peg <= 2 else 4
    pe = r.get("pe_ttm")
    if cat == "cyclical" and ok(pe) and pe < 12 and row < 2:
        row = 2
        notes.append("Zykliker mit KGV < 12: mögliches Gewinn-Peak, auf „fair“ gedeckelt")
    return row, f"PEG {peg:.2f}", notes


def evaluate(ticker, meta, r):
    g, basis = growth(r)
    cat = auto_category(r, g, meta.get("category_override") or None)
    pe = r.get("pe_ttm") if ok(r.get("pe_ttm")) and r["pe_ttm"] > 0 else None
    peg = pe / g if pe and g and g > 0 else None
    pe_f = r.get("pe_fwd") if ok(r.get("pe_fwd")) and r["pe_fwd"] > 0 else None
    peg_f = pe_f / g if pe_f and g and g > 0 else None
    T = tests(r, cat, g, basis)
    row, metric, notes = valuation_row(r, cat, g, peg)
    flags = list(notes)
    if r.get("g_override_note"):
        flags.append(r["g_override_note"])
    if basis.startswith("Konsens 3 J. Stand"):
        flags.append("Wachstum aus eigener Konsens-Datei (" + str(r.get("g_override_asof")) + "), nicht live")
    pt, pf = r.get("pe_ttm"), r.get("pe_fwd")
    if ok(pt) and ok(pf) and pt > 0 and pf > 0 and pt / pf > 3:
        flags.append(f"Trailing-KGV {pt:.0f} vs. Forward {pf:.0f}: Einmaleffekt im Basisjahr möglich")
    if basis.endswith("(Ersatz)"):
        flags.append("Wachstum nur 1-Jahres-Konsens – PEG grob")
    if basis.startswith("historisch"):
        flags.append("Wachstum aus Vergangenheit, kein Konsens")
    if g is not None and g > 50:
        flags.append("Wachstum > 50 %: Lynch warnt")
    if r.get("currency") and r.get("fin_currency") and r["currency"] != r["fin_currency"]:
        flags.append(f"Kurs in {r['currency']}, Bilanz in {r['fin_currency']}: Nettocash nicht berechnet")
    if r.get("sector") in BANK_SECTORS:
        flags.append("Finanzwert: Verschuldung, FCF und Lager nur eingeschränkt aussagekräftig")
    if r.get("fcf_negative"):
        flags.append("Free Cashflow negativ")
    fair = (min(g, 30) / pe - 1) * 100 if pe and g and g > 0 else None
    return {
        "ticker": ticker, "name": meta["name"], "category": cat, "category_label": CAT_LABEL[cat],
        "row": row, "row_label": VAL_LABEL[row], "metric": metric,
        "pass": sum(t["status"] == "pass" for t in T), "fail": sum(t["status"] == "fail" for t in T),
        "rated": sum(t["status"] in ("pass", "fail", "neutral") for t in T),
        "growth": g, "growth_basis": basis, "g_fmp": r.get("g_fmp"), "g_override": r.get("g_override"), "g_lt": r.get("g_lt"), "g_1y": r.get("g_1y"), "g_hist": r.get("g_hist"),
        "pe_ttm": r.get("pe_ttm"), "pe_fwd": r.get("pe_fwd"), "peg_ttm": peg, "peg_fwd": peg_f,
        "lynch_ratio": next((t["value"] for t in T if t["id"] == "lynch_ratio"), None),
        "fair_gap_pct": fair, "div_yield": r.get("div_yield"), "ev_fcf": r.get("ev_fcf"),
        "price": r.get("price"), "mcap": r.get("mcap"), "tests": T, "flags": flags,
        "fetched": r.get("fetched"),
    }


def build(raw=None, tickers=None):
    raw = raw or json.loads((ROOT / "data" / "raw.json").read_text(encoding="utf-8"))
    tickers = tickers or list(csv.DictReader(open(ROOT / "tickers.csv", encoding="utf-8")))
    ov_path = ROOT / "overrides.csv"
    ov = {}
    if ov_path.exists():
        for o in csv.DictReader(open(ov_path, encoding="utf-8")):
            try:
                ov[o["ticker"]] = o
            except KeyError:
                pass
    out, missing = [], []
    for m in tickers:
        r = raw["stocks"].get(m["ticker"])
        if not r:
            missing.append(m["ticker"])
            continue
        o = ov.get(m["ticker"])
        if o and o.get("g_3y_eps_pct") not in (None, ""):
            r = dict(r, g_override=float(o["g_3y_eps_pct"]), g_override_asof=o.get("as_of"), g_override_note=o.get("note") or None)
        out.append(evaluate(m["ticker"], m, r))
    return {"as_of": raw.get("as_of"), "missing": missing, "errors": raw.get("errors", {}), "stocks": out}


def main():
    res = build()
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "lynch.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    cols = ["ticker", "name", "category_label", "row_label", "pass", "fail", "rated", "peg_ttm", "peg_fwd", "lynch_ratio", "pe_ttm", "pe_fwd", "growth", "growth_basis", "fair_gap_pct", "ev_fcf", "div_yield", "flags"]
    with open(ROOT / "data" / "lynch.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for s in res["stocks"]:
            w.writerow([("; ".join(s[c]) if c == "flags" else (round(s[c], 3) if isinstance(s[c], float) else s[c])) for c in cols])
    print(f"{len(res['stocks'])} bewertet, {len(res['missing'])} ohne Rohdaten: {res['missing']}")


if __name__ == "__main__":
    main()
