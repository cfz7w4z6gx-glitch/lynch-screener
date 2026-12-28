"""Lynch-Screener: eigenständige Bewertungslogik (angelehnt an Peter Lynchs Kriterien, unabhängig vom Deep-Dive-Tool).

Eingabe: data/raw.json, tickers.csv, overrides.csv. Ausgabe: data/lynch.csv, docs/lynch.json, data/history.csv.
Alle Schwellen stehen in den Funktionen; Details im README.

Kernideen
- Wachstum einheitlich als EPS-CAGR ab dem nächsten vollen Geschäftsjahr (FY+1 -> FY+3). Quellen werden zu einer Spanne (low/high) und einem Punktwert verdichtet.
- PEG mit Forward-KGV (FY+1) und Forward-Wachstum; trailing nur zur Anzeige.
- Das Urteil gilt als „stabil“, wenn die ganze Wachstumsspanne in derselben Matrixzeile landet, sonst „unsicher“.
- Zykliker: kein PEG, sondern KGV auf normalisierten Gewinn (Mehrjahresschnitt).
"""
import csv, datetime as dt, json, math, statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sec_history
from universe import load_universe
GROWTH_CATS = ("slow_grower", "stalwart", "fast_grower")
CAT_LABEL = {"slow_grower": "Slow Grower", "stalwart": "Stalwart", "fast_grower": "Fast Grower",
             "cyclical": "Cyclical", "turnaround": "Turnaround", "asset_play": "Asset Play"}
VAL_LABEL = ["Sehr günstig", "Günstig", "Fair", "Teuer", "Sehr teuer", "Nicht bewertbar"]
BANK_SECTORS = ("Financial Services",)
STALE_DAYS = 45          # manuelle Konsenswerte gelten danach als veraltet
CONFLICT_PP = 10         # FMP vs. manuelle Quelle: ab dieser Abweichung Warnung
MIN_REL_UNCERT = 0.20    # Annahme: Einzelquelle ist mindestens ±20 % unsicher
# Zykliker-Erkennung aus der SEC-Historie (eigene Annahmen, Lynch nennt keine Zahlen)
CYC_NI_DROP = -30.0      # Gewinnrückgang ggü. Vorjahr in %, ab dem ein Einbruch zählt
CYC_REV_MAX = 2.0        # nur wenn der Umsatz höchstens so stark wuchs: trennt Nachfragezyklen von Übernahme-, Steuer- und Einmaleffekten
CYC_HITS = 2             # so viele Einbrüche in CYC_YEARS Jahren machen einen Titel zum Zykliker
CYC_YEARS = 10
# Finanzwerte: Umsatz nicht vergleichbar. Defensive Sektoren: Einbrüche stammen meist aus Abschreibungen, Steuern oder Übernahmen (Beispiel Merck 2017/2023)
CYC_SKIP_SECTORS = BANK_SECTORS + ("Healthcare", "Consumer Defensive", "Utilities")


def ok(x):
    return x is not None and isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def fnum(s):
    try:
        v = float(str(s).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def age_days(asof, ref):
    try:
        return (ref - dt.date.fromisoformat(str(asof)[:10])).days
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- Wachstum
def growth(r, ref=None):
    """Verdichtet alle Quellen zu {g, low, high, basis, kind, stale, single}.

    Punktwert = Mittel der frischen Quellen (FMP, manuelle Datei <= 45 Tage). Spanne = min/max dieser Quellen.
    Eine veraltete Datei zählt nur, wenn nichts Frisches da ist (dann mit Flag). Ohne beides: Yahoo +5y > nächstes GJ > Historie.
    Einzelquelle ohne eigene Spanne: Spanne ±20 % des Punktwerts angenommen (MIN_REL_UNCERT), damit ein Einzelwert nicht „stabil“ wirkt.
    """
    ref = ref or dt.date.today()
    pts, vals, parts = [], [], []
    stale = False
    if ok(r.get("g_fmp")):
        pts.append(r["g_fmp"]); vals.append(r["g_fmp"]); parts.append("FMP 2J-Forward-CAGR")
    lo, hi = r.get("ov_low"), r.get("ov_high")
    kind = None
    if ok(lo) and ok(hi):
        mid = r["ov_point"] if ok(r.get("ov_point")) else (lo + hi) / 2
        a = age_days(r.get("ov_asof"), ref)
        fresh = a is not None and a <= STALE_DAYS
        if fresh or not pts:
            pts.append(mid); vals += [lo, hi]
            parts.append(f"Konsens-Datei {r.get('ov_horizon') or ''} Stand {r.get('ov_asof')}".replace("  ", " "))
            stale = not fresh
        else:
            parts.append(f"(Konsens-Datei {r.get('ov_asof')} veraltet, ignoriert)")
    if pts:
        kind = "fmp+datei" if ok(r.get("g_fmp")) and len(pts) == 2 else "fmp" if ok(r.get("g_fmp")) else "datei"
    elif ok(r.get("g_lt")):
        pts, vals, parts, kind = [r["g_lt"]], [r["g_lt"]], ["Konsens langfristig (+5y)"], "lt"
    elif ok(r.get("g_hist")) and ok(r.get("g_1y")):
        # Lynch-nah für Nebenwerte ohne Mehrjahreskonsens: Wachstumsbilanz der Vergangenheit und Konsens fürs nächste GJ
        pts, vals, kind = [(r["g_hist"] + r["g_1y"]) / 2], [r["g_hist"], r["g_1y"]], "hist+1y"
        parts = ["EPS-Historie (bis 3 Intervalle) + Konsens nächstes GJ"]
    else:
        for k, label, kd in (("g_1y", "Konsens nächstes GJ (Ersatz)", "1y"), ("g_hist", "historisch (EPS-CAGR)", "hist")):
            if ok(r.get(k)):
                pts, vals, parts, kind = [r[k]], [r[k]], [label], kd
                break
    if not pts:
        return {"g": None, "low": None, "high": None, "basis": "", "kind": "none", "stale": False, "single": False}
    g = sum(pts) / len(pts)
    low, high = min(vals), max(vals)
    single = high - low < 1e-9
    if single:
        low, high = sorted((g * (1 - MIN_REL_UNCERT), g * (1 + MIN_REL_UNCERT)))
        parts.append(f"Einzelquelle, ±{int(MIN_REL_UNCERT * 100)} % Spanne angenommen")
    return {"g": g, "low": low, "high": high, "basis": " + ".join(parts), "kind": kind, "stale": stale, "single": single}


def auto_category(g, override=None):
    if override:
        return override
    if g is None:
        return "stalwart"
    return "slow_grower" if g < 8 else "stalwart" if g < 18 else "fast_grower"


def profit_slumps(r):
    """Nachfragebedingte Gewinneinbrüche der letzten CYC_YEARS Geschäftsjahre aus der SEC-Historie: {hits, checked} oder None ohne Daten."""
    ys = [y for y in (r.get("sec_years") or [])[-CYC_YEARS:]]
    rated = [y for y in ys if ok(y.get("ni_chg")) and ok(y.get("rev_chg"))]
    if len(rated) < 3:
        return None
    return {"hits": [y for y in rated if y["ni_chg"] <= CYC_NI_DROP and y["rev_chg"] <= CYC_REV_MAX], "checked": len(rated)}


def slump_text(hits):
    return ", ".join(f"GJ bis {h['end'][:7]}: " + ("Verlust" if h["ni"] < 0 else f"Gewinn {h['ni_chg']:.0f} %") + f", Umsatz {h['rev_chg']:+.0f} %" for h in hits)


def eps_track(r):
    """Gewinnhistorie aus den Jahresabschlüssen (yfinance liefert meist 4 Jahre): {status, declines, negatives, n, years} oder None.

    pass = Gewinn steigt jedes Jahr (Rückgang < 3 % zählt nicht), neutral = ein Rückgang, fail = ≥ 2 Rückgänge oder Verlustjahr.
    """
    hist = [h["eps"] for h in (r.get("eps_history") or []) if ok(h.get("eps"))]
    if len(hist) < 3:
        return None
    chrono = hist[::-1]                       # alt -> neu
    declines = sum(1 for a, b in zip(chrono, chrono[1:]) if b < a - 0.03 * abs(a))
    negatives = sum(1 for e in chrono if e <= 0)
    status = "fail" if negatives or declines >= 2 else "neutral" if declines == 1 else "pass"
    return {"status": status, "declines": declines, "negatives": negatives, "n": len(chrono), "years": len(chrono) - 1}


def gm_change(r):
    """Veränderung der Bruttomarge (Prozentpunkte, letztes GJ vs. Vorjahr) oder None."""
    gm = r.get("gm_hist") or []
    return gm[0] - gm[1] if len(gm) >= 2 and ok(gm[0]) and ok(gm[1]) else None


def inventory_red(r):
    """Playbook (Turnaround): Lager wächst mehr als doppelt so schnell wie der Umsatz."""
    inv, sg = r.get("inventory_growth"), r.get("sales_growth")
    if not (ok(inv) and ok(sg)):
        return None
    return inv > 5 and inv > 2 * max(sg, 0)


def debt_relapse(r):
    """Schulden sanken mehrere Quartale in Folge und steigen jetzt wieder. Playbook: 5 Quartale; yfinance liefert meist nur ~5 Quartalswerte, geprüft werden daher 3 Rückgänge."""
    dq = r.get("debt_q") or []
    if len(dq) < 4:
        return None
    return dq[0] > dq[1] * 1.02 and dq[1] < dq[2] < dq[3]


def quality(r, gi, ref):
    """Datenqualität A/B/C aus Quellenzahl, Frische, Analystenzahl, Spannenbreite."""
    pts, why = 0, []
    if ok(r.get("g_fmp")):
        pts += 1; why.append("FMP")
    a = age_days(r.get("ov_asof"), ref) if ok(r.get("ov_low")) else None
    if a is not None:
        if a <= STALE_DAYS:
            pts += 1; why.append(f"Datei {a} Tage alt")
        else:
            why.append(f"Datei veraltet ({a} Tage)")
    an = max([x for x in (r.get("analysts"), r.get("ov_analysts")) if ok(x)] or [0])
    if an >= 10:
        pts += 1; why.append(f"{int(an)} Analysten")
    else:
        why.append(f"{int(an)} Analysten" if an else "Analystenzahl unbekannt")
    if gi["kind"] == "hist+1y":
        # Nebenwerte: kein Mehrjahres-Analystenkonsens. Zwei Quellen, Mindestabdeckung, stetige Historie, enge Spanne. Maximal B.
        pts = 1
        why = ["Historie + Konsens nächstes GJ"]
        if an >= 3:
            pts += 1; why.append(f"{int(an)} Analysten")
        else:
            why.append("weniger als 3 Analysten")
        trk = eps_track(r)
        if trk and trk["status"] == "pass":
            pts += 1; why.append("stetige EPS-Historie")
        elif trk:
            why.append(f"EPS-Historie {trk['status']}")
        spread = gi["high"] - gi["low"]
        if spread <= 10:
            pts += 1; why.append(f"Spanne {spread:.1f} PP")
        else:
            why.append(f"Spanne {spread:.1f} PP breit")
        return ("B" if pts >= 3 else "C"), why + ["kein Mehrjahreskonsens (max. B)"]
    if gi["single"]:
        why.append("Einzelquelle")
    elif gi["low"] is not None:
        spread = gi["high"] - gi["low"]
        if spread <= 5:
            pts += 1; why.append(f"Spanne {spread:.1f} PP")
        else:
            why.append(f"Spanne {spread:.1f} PP breit")
    grade = "A" if pts >= 3 else "B" if pts == 2 else "C"
    if gi["kind"] in ("1y", "hist", "none"):
        grade = "C"; why.append("kein Mehrjahreskonsens")
    return grade, why


# ---------------------------------------------------------------- Normalisierter Gewinn (Zykliker)
def normalized_pe(r):
    """KGV auf Mehrjahresgewinn. (wert, hinweis, peak_ratio)"""
    hist = [h["eps"] for h in (r.get("eps_history") or []) if ok(h.get("eps"))][:5]
    pos = [e for e in hist if e > 0]
    if len(pos) < 3:
        return None, "weniger als 3 Jahre Gewinnhistorie", None
    price = r.get("price")
    same = r.get("currency") and r.get("currency") == r.get("fin_currency")
    if same and price:
        series = pos + ([r["eps_fwd"]] if ok(r.get("eps_fwd")) and r["eps_fwd"] > 0 else [])
        norm = sum(series) / len(series)
        last = hist[0]
        return price / norm, f"Schnitt aus {len(series)} Gewinnjahren (inkl. Forward)", (last / (sum(pos) / len(pos)) if last else None)
    pe = r.get("pe_ttm")
    if ok(pe) and pe > 0 and hist[0] > 0:
        mean = sum(pos) / len(pos)
        return pe * hist[0] / mean, "Näherung (Kurs- und Bilanzwährung verschieden)", hist[0] / mean
    return None, "nicht berechenbar", None


# ---------------------------------------------------------------- Tests
def tests(r, cat, g, pe):
    """Liste von {id,label,value,status,rule}. pe = KGV der PEG-Basis (Forward, sonst Trailing)."""
    T = []
    add = lambda i, l, v, s, rule: T.append({"id": i, "label": l, "value": v, "status": s, "rule": rule})
    gc = cat in GROWTH_CATS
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
        add("peg", "PEG (Forward-KGV ÷ Wachstum)", round(p, 2),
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
    trk = eps_track(r)
    if trk:
        add("eps_consistency", "Gewinnhistorie stetig (Jahresabschlüsse)", f"{trk['declines']} Rückgänge, {trk['negatives']} Verlustjahre in {trk['years']} Intervallen",
            "neutral" if not gc else trk["status"], "keine Rückgänge/Verluste erfüllt, ein Rückgang neutral, ≥ 2 oder Verlustjahr verfehlt (nur Wachstumskategorien)")
    gh = r.get("g_hist")
    if g is not None and g > 0 and ok(gh):
        ratio = gh / g
        add("hist_support", "Historie stützt Wachstumsprognose", f"Historie {gh:.1f} % vs. Prognose {g:.1f} %",
            "neutral" if not gc else "pass" if ratio >= 0.6 else "neutral" if ratio >= 0.3 else "fail", "Historie ≥ 60 % der Prognose erfüllt, ≥ 30 % neutral, darunter verfehlt (nur Wachstumskategorien)")
    an_ = r.get("analysts")
    if ok(an_):
        add("coverage", "Analystenabdeckung (vernachlässigt = besser)", int(an_), "pass" if an_ <= 10 else "neutral" if an_ <= 20 else "fail", "≤ 10 erfüllt, ≤ 20 neutral, > 20 verfehlt (Lynch: wenig beachtete Werte)")
    if cat == "cyclical":
        pn, note, _ = normalized_pe(r)
        if pn:
            add("pe_norm", "KGV auf normalisierten Gewinn", f"{pn:.1f} ({note})", "pass" if pn <= 14 else "neutral" if pn <= 20 else "fail", "≤14 erfüllt, ≤20 neutral, >20 verfehlt")
    pt = r.get("pe_ttm") if ok(r.get("pe_ttm")) and r["pe_ttm"] > 0 else None
    pe5 = r.get("pe_5y_avg")
    if pt and ok(pe5) and pe5 > 0:
        yrs = r.get("pe_avg_years")
        add("pe_hist", "KGV vs. eigener Mehrjahresschnitt", f"{pt:.1f} vs. {pe5:.1f}" + (f" ({yrs} J.)" if yrs else ""), "neutral" if cat == "cyclical" else "pass" if pt < pe5 else "fail", "unter Schnitt erfüllt (Zykliker neutral)")
    gmc = gm_change(r)
    if gmc is not None and cat == "fast_grower":
        add("gross_margin", "Bruttomarge ggü. Vorjahr (PP)", round(gmc, 1), "pass" if gmc >= -1 else "neutral" if gmc >= -3 else "fail",
            "Playbook: sinkende Bruttomarge signalisiert Wettbewerb. ≥ −1 PP erfüllt, ≥ −3 PP neutral, darunter verfehlt (Schwellen: eigene Annahme)")
    pp, pn_ = r.get("peer_pe"), r.get("peer_n")
    if ok(pp) and ok(r.get("pe_fwd")) and r["pe_fwd"] > 0 and (pn_ or 0) >= 4:
        ratio = r["pe_fwd"] / pp
        add("pe_peer", "Forward-KGV vs. Sektor-Median im Universum", f"{r['pe_fwd']:.1f} vs. {pp:.1f} (n={pn_})", "pass" if ratio <= 0.9 else "neutral" if ratio <= 1.1 else "fail", "≤90 % des Medians erfüllt, ≤110 % neutral")
    de = r.get("de")
    if ok(de):
        add("debt_equity", "Schulden ÷ Eigenkapital (%)", round(de, 0), "fail" if de < 0 else "pass" if de <= 25 else "neutral" if de <= 80 else "fail", "≤25 % erfüllt, ≤80 % neutral")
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
    ib, isl = r.get("insider_buys"), r.get("insider_sells")
    if ok(ib) and ok(isl):
        add("insiders", "Insider-Transaktionen (6 Monate): Käufe / Verkäufe", f"{int(ib)} / {int(isl)}", "pass" if ib > 0 else "neutral", "Insiderkäufe erfüllt; Verkäufe sind häufig und zählen nicht negativ")
    cc = r.get("customer_conc")
    if ok(cc):
        add("customers", "Größter Kunde (% Umsatz, manuell)", round(cc, 0), "fail" if cc >= 25 else "neutral" if cc >= 10 else "pass", "<10 % erfüllt, ≥25 % verfehlt")
    return T


# ---------------------------------------------------------------- Bewertungszeile
def peg_row(peg):
    return 0 if peg <= 0.5 else 1 if peg <= 0.9 else 2 if peg <= 1.2 else 3 if peg <= 2 else 4


def valuation_row(r, cat, g, pe, gi):
    """(row, metric, notes, row_lo, row_hi). Lynchs PEG: ≤0,5 sehr günstig, ≤0,9 günstig, ≤1,2 fair, ≤2 teuer."""
    notes = []
    if r.get("not_rated"):
        pb = r.get("pb")
        notes.append("Nicht per PEG bewertbar (Holding/GAAP-Verzerrung): Look-through oder P/B nötig")
        return 5, (f"P/B {pb:.2f}" if ok(pb) else "n.m."), notes, 5, 5
    if cat == "turnaround":
        ev = r.get("ev_fcf")
        if not ok(ev):
            return 5, "EV/FCF n.m.", notes, 5, 5
        notes.append("Turnaround bewertet über EV/FCF (Ersatzmaß)")
        row = 0 if ev <= 20 else 1 if ev <= 30 else 2 if ev <= 45 else 3 if ev <= 80 else 4
        return row, f"EV/FCF {ev:.1f}", notes, row, row
    if cat == "asset_play":
        p = r.get("pe_ttm")
        if not ok(p) or not ok(r.get("cash")) or not ok(r.get("mcap")) or not r["mcap"]:
            return 5, "KGV ex Cash n.m.", notes, 5, 5
        nd = (r.get("total_debt") or 0) - r["cash"]
        x = p * (1 - max(0.0, -nd) / r["mcap"])
        notes.append("Asset Play bewertet über KGV ex Nettocash (Ersatzmaß)")
        row = 0 if x <= 12 else 1 if x <= 16 else 2 if x <= 22 else 3 if x <= 30 else 4
        return row, f"KGV ex Cash {x:.1f}", notes, row, row
    if cat == "cyclical":
        pn, note, peak = normalized_pe(r)
        if pn is None:
            return 5, "norm. KGV n.m.", notes + [f"Zykliker: {note}"], 5, 5
        row = 0 if pn <= 10 else 1 if pn <= 14 else 2 if pn <= 20 else 3 if pn <= 28 else 4
        notes.append(f"Zykliker: KGV auf normalisierten Gewinn {pn:.1f} ({note}); kein PEG")
        if peak and peak > 1.5:
            notes.append(f"Letzter Jahresgewinn {peak:.1f}× über Mehrjahresschnitt: Peak-Risiko")
            if row < 2:
                row = 2
        p = r.get("pe_ttm")
        if ok(p) and 0 < p < 12 and row < 2:
            row = 2
            notes.append("Zykliker mit KGV < 12: mögliches Gewinn-Peak, auf „fair“ gedeckelt")
        row_lo = row_hi = row
        if pe and g is not None and g > 0:
            alt = peg_row(pe / g)
            notes.append(f"PEG-Sicht (nur zum Vergleich): {VAL_LABEL[alt]}")
            row_lo, row_hi = min(row, alt), max(row, alt)
        return row, f"norm. KGV {pn:.1f}", notes, row_lo, row_hi
    if not pe or g is None or g <= 0:
        return 5, "PEG n.m.", notes, 5, 5
    row = peg_row(pe / g)
    lo, hi = gi["low"], gi["high"]
    row_lo = peg_row(pe / hi) if hi and hi > 0 else 4        # höchstes Wachstum = günstigstes PEG
    row_hi = peg_row(pe / lo) if lo and lo > 0 else 4        # niedrigstes Wachstum = teuerstes PEG
    return row, f"PEG {pe / g:.2f}", notes, min(row_lo, row), max(row_hi, row)


# ---------------------------------------------------------------- Auswertung je Titel
def evaluate(ticker, meta, r, ref=None):
    ref = ref or dt.date.today()
    gi = growth(r, ref)
    g = gi["g"]
    override = meta.get("category_override") or None
    cat = auto_category(g, override)
    # Wiederholte Gewinneinbrüche bei stagnierendem Umsatz -> Zykliker. Manuelle Vorgabe und CYC_SKIP_SECTORS bleiben unberührt.
    slumps = None if r.get("sector") in CYC_SKIP_SECTORS else profit_slumps(r)
    auto_cyc = bool(slumps and not override and not r.get("not_rated") and len(slumps["hits"]) >= CYC_HITS)
    growth_cat = cat
    if auto_cyc:
        cat = "cyclical"
    pe_f = r.get("pe_fwd") if ok(r.get("pe_fwd")) and r["pe_fwd"] > 0 else None
    pe_t = r.get("pe_ttm") if ok(r.get("pe_ttm")) and r["pe_ttm"] > 0 else None
    pe, pe_label = (pe_f, "Forward") if pe_f else (pe_t, "Trailing (Ersatz)") if pe_t else (None, "")
    peg = pe / g if pe and g and g > 0 and not r.get("not_rated") else None
    peg_t = pe_t / g if pe_t and g and g > 0 else None
    peg_f = pe_f / g if pe_f and g and g > 0 else None
    T = tests(r, cat, g, pe)
    row, metric, notes, row_lo, row_hi = valuation_row(r, cat, g, pe, gi)
    grade, qwhy = quality(r, gi, ref)
    flags = list(notes)
    if auto_cyc:
        flags.append(f"Als Zykliker erkannt (nach Wachstum: {CAT_LABEL[growth_cat]}): {slump_text(slumps['hits'])}")
    elif slumps and len(slumps["hits"]) == 1 and cat in GROWTH_CATS:
        flags.append(f"Zyklik prüfen: ein Gewinneinbruch in {slumps['checked']} geprüften Jahren ({slump_text(slumps['hits'])})")
    if r.get("ov_note"):
        flags.append(r["ov_note"])
    if gi["stale"]:
        flags.append("Wachstum aus veralteter Konsens-Datei – bitte aktualisieren")
    if pe_label.startswith("Trailing"):
        flags.append("Kein Forward-KGV verfügbar: PEG mit Trailing-KGV")
    pt, pf = r.get("pe_ttm"), r.get("pe_fwd")
    if ok(pt) and ok(pf) and pt > 0 and pf > 0 and pt / pf > 3:
        flags.append(f"Trailing-KGV {pt:.0f} vs. Forward {pf:.0f}: Einmaleffekt im Basisjahr möglich (Rating nutzt Forward)")
    if gi["kind"] == "hist+1y":
        flags.append("Kein Mehrjahres-Analystenkonsens: Wachstum aus EPS-Historie und Konsens fürs nächste GJ")
    if gi["kind"] == "1y":
        flags.append("Wachstum nur 1-Jahres-Konsens – PEG grob")
    if gi["kind"] == "hist":
        flags.append("Wachstum aus Vergangenheit, kein Konsens")
    if g is not None and g > 50:
        flags.append("Wachstum > 50 %: Lynch warnt")
    elif g is not None and g > 25 and cat == "fast_grower":
        flags.append("Wachstum > 25 %: Playbook hält 20–25 % für nachhaltig, 30 % über 3 Jahre für sehr schwer")
    eps_out = (r["eps_fwd"] / r["eps_ttm"] - 1) * 100 if ok(r.get("eps_fwd")) and ok(r.get("eps_ttm")) and r["eps_ttm"] > 0 and r["eps_fwd"] > 0 else None
    if cat == "cyclical" and eps_out is not None and eps_out < -5:
        flags.append(f"Konsens erwartet {eps_out:.0f} % Gewinnrückgang (Playbook: Zyklus von exzellent auf gut)")
    ws_sat = bool(ok(r.get("analysts")) and r["analysts"] > 20 and ok(r.get("inst_pct")) and r["inst_pct"] >= 60)
    if gi["kind"] == "fmp+datei" and ok(r.get("g_fmp")):
        mid = r["ov_point"] if ok(r.get("ov_point")) else (r["ov_low"] + r["ov_high"]) / 2
        if abs(r["g_fmp"] - mid) > CONFLICT_PP:
            flags.append(f"Quellen widersprechen sich: FMP {r['g_fmp']:.1f} % vs. Datei {mid:.1f} % (> {CONFLICT_PP} PP)")
    if gi["single"]:
        flags.append("Einzelquelle für Wachstum: Spanne ±20 % angenommen")
    if gi["low"] is not None and gi["high"] - gi["low"] > 10:
        flags.append(f"Quellen weit auseinander: {gi['low']:.1f} bis {gi['high']:.1f} % p.a.")
    if not override and not auto_cyc and gi["low"] is not None:
        cl, ch = auto_category(gi["low"]), auto_category(gi["high"])
        if cl != ch:
            flags.append(f"Kategorie unsicher: {CAT_LABEL[cl]} bis {CAT_LABEL[ch]} je nach Quelle")
    if r.get("currency") and r.get("fin_currency") and r["currency"] != r["fin_currency"]:
        flags.append(f"Kurs in {r['currency']}, Bilanz in {r['fin_currency']}: Nettocash nicht berechnet")
    if r.get("sector") in BANK_SECTORS:
        flags.append("Finanzwert: Verschuldung, FCF und Lager nur eingeschränkt aussagekräftig")
    if r.get("fcf_negative"):
        flags.append("Free Cashflow negativ")
    stable = row_lo == row_hi
    fair = (min(g, 30) / pe - 1) * 100 if pe and g and g > 0 else None
    return {
        "ticker": ticker, "name": meta["name"], "category": cat, "category_label": CAT_LABEL[cat],
        "category_source": "manuell" if override else "Gewinnhistorie" if auto_cyc else "Wachstum", "growth_category": growth_cat,
        "slumps": [h["end"] for h in slumps["hits"]] if slumps else None, "slump_years": slumps["checked"] if slumps else 0,
        "row": row, "row_label": VAL_LABEL[row], "row_lo": row_lo, "row_hi": row_hi, "stable": stable,
        "range_label": VAL_LABEL[row_lo] if stable else f"{VAL_LABEL[row_lo]} bis {VAL_LABEL[row_hi]}",
        "metric": metric, "quality": grade, "quality_why": qwhy,
        "pass": sum(t["status"] == "pass" for t in T), "fail": sum(t["status"] == "fail" for t in T),
        "rated": sum(t["status"] in ("pass", "fail", "neutral") for t in T),
        "growth": g, "growth_low": gi["low"], "growth_high": gi["high"], "growth_basis": gi["basis"],
        "g_fmp": r.get("g_fmp"), "g_lt": r.get("g_lt"), "g_1y": r.get("g_1y"), "g_hist": r.get("g_hist"),
        "pe_ttm": r.get("pe_ttm"), "pe_fwd": r.get("pe_fwd"), "pe_basis": pe_label,
        "peg": peg, "peg_ttm": peg_t, "peg_fwd": peg_f,
        "peg_low": pe / gi["high"] if pe and gi["high"] and gi["high"] > 0 else None,
        "peg_high": pe / gi["low"] if pe and gi["low"] and gi["low"] > 0 else None,
        "lynch_ratio": next((t["value"] for t in T if t["id"] == "lynch_ratio"), None),
        "fair_gap_pct": fair, "div_yield": r.get("div_yield"), "ev_fcf": r.get("ev_fcf"),
        "tier": meta.get("tier") or "core", "analysts": r.get("analysts"), "inst_pct": r.get("inst_pct"), "g_hist_pct": r.get("g_hist"),
        "neglected": bool(ok(r.get("analysts")) and r["analysts"] <= 12 and ok(r.get("inst_pct")) and r["inst_pct"] < 60),
        "g_warn": bool(g is not None and g > 25 and cat == "fast_grower"),
        "eps_outlook_pct": eps_out, "ws_saturated": ws_sat, "gm_change_pp": gm_change(r), "inventory_red": inventory_red(r), "debt_relapse": debt_relapse(r),
        "pe_hist_ratio": r["pe_ttm"] / r["pe_5y_avg"] if ok(r.get("pe_ttm")) and r["pe_ttm"] > 0 and ok(r.get("pe_5y_avg")) and r["pe_5y_avg"] > 0 else None,
        "pe_peer_ratio": r["pe_fwd"] / r["peer_pe"] if ok(r.get("pe_fwd")) and r["pe_fwd"] > 0 and ok(r.get("peer_pe")) and (r.get("peer_n") or 0) >= 4 else None,
        "insider_buys": r.get("insider_buys"), "perf_3m": r.get("perf_3m"), "perf_3y": r.get("perf_3y"), "inventory_growth": r.get("inventory_growth"), "sales_growth": r.get("sales_growth"),
        "price": r.get("price"), "mcap": r.get("mcap"), "sector": r.get("sector"), "currency": r.get("currency"), "tests": T, "flags": flags, "fetched": r.get("fetched"),
        "chart": chart_data(r),
    }


# ---------------------------------------------------------------- Lynch-Chart
def chart_data(r):
    """Daten für den Lynch-Chart im Dashboard: Monatskurse und Jahres-EPS (Gewinnlinie = 15 × EPS).
    Weicht die Bilanzwährung von der Kurswährung ab, entfällt die Gewinnlinie (sonst falscher Maßstab)."""
    same = not (r.get("currency") and r.get("fin_currency") and r["currency"] != r["fin_currency"])
    eps = sorted(({"m": str(h["fy_end"])[:7], "eps": round(h["eps"], 4)}
                  for h in (r.get("eps_history") or []) if ok(h.get("eps")) and h.get("fy_end")), key=lambda x: x["m"])
    px = [{"m": p["m"], "c": p["c"]} for p in (r.get("price_history") or []) if p.get("m") and ok(p.get("c")) and p["c"] > 0]
    return {"px": px, "eps": eps if same else [], "eps_ccy_mismatch": None if same else r.get("fin_currency")}


# ---------------------------------------------------------------- Gesamtlauf
def read_overrides(path=None):
    path = path or ROOT / "overrides.csv"
    ov = {}
    if Path(path).exists():
        for o in csv.DictReader(open(path, encoding="utf-8")):
            if o.get("ticker"):
                ov[o["ticker"]] = o
    return ov


def merge_override(r, o):
    if not o:
        return r
    r = dict(r)
    r.update(ov_low=fnum(o.get("g_low")), ov_high=fnum(o.get("g_high")), ov_point=fnum(o.get("g_point")), ov_asof=o.get("as_of"),
             ov_horizon=o.get("horizon") or None, ov_analysts=fnum(o.get("analysts")), ov_note=o.get("note") or None)
    if str(o.get("not_rated", "")).strip() in ("1", "ja", "true", "yes"):
        r["not_rated"] = True
    cc = fnum(o.get("customer_conc_pct"))
    if cc is not None:
        r["customer_conc"] = cc
    return r


def sector_medians(raw_stocks, tickers):
    by = {}
    for m in tickers:
        r = raw_stocks.get(m["ticker"]) or {}
        if r.get("sector") and ok(r.get("pe_fwd")) and r["pe_fwd"] > 0:
            by.setdefault(r["sector"], []).append(r["pe_fwd"])
    return {s: (statistics.median(v), len(v)) for s, v in by.items() if len(v) >= 4}


def warnings_for(stocks):
    W = []
    for s in stocks:
        for f in s["flags"]:
            if "veralteter Konsens-Datei" in f or "Quellen widersprechen" in f:
                W.append(f"{s['ticker']}: {f}")
    return W


def cycle_gap(stocks):
    """Hinweis auf Titel, deren Zyklik mangels langer Historie nicht geprüft wurde."""
    unchecked = [s["ticker"] for s in stocks if s.get("category_source") == "Wachstum" and not s.get("slump_years") and s.get("sector") not in CYC_SKIP_SECTORS]
    if unchecked:
        return [f"Zyklik nicht geprüft bei {len(unchecked)} Titeln (keine lange Gewinnhistorie): Einteilung nur nach Wachstum. " + ", ".join(unchecked[:12]) + (" …" if len(unchecked) > 12 else "")]
    return []


def build(raw=None, tickers=None, overrides=None, ref=None, sec=None):
    raw = raw or json.loads((ROOT / "data" / "raw.json").read_text(encoding="utf-8"))
    tickers = tickers or load_universe()
    ov = overrides if overrides is not None else read_overrides()
    if ref is None:
        try:
            ref = dt.date.fromisoformat(raw.get("as_of"))
        except (TypeError, ValueError):
            ref = dt.date.today()
    sec = sec_history.load() if sec is None else sec
    med = sector_medians(raw["stocks"], tickers)
    out, missing = [], []
    for m in tickers:
        r = raw["stocks"].get(m["ticker"])
        if not r:
            missing.append(m["ticker"])
            continue
        r = merge_override(r, ov.get(m["ticker"]))
        r = dict(r, sec_years=(sec.get(m["ticker"]) or {}).get("years"))
        if r.get("sector") in med:
            r = dict(r, peer_pe=med[r["sector"]][0], peer_n=med[r["sector"]][1])
        out.append(evaluate(m["ticker"], m, r, ref))
    return {"as_of": raw.get("as_of"), "generated_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(), "missing": missing, "errors": raw.get("errors", {}), "warnings": warnings_for(out) + cycle_gap(out), "stocks": out}


def write_history(res, path=None):
    """Tagesschnappschuss für spätere Auswertung (src/track.py). Gleiches Datum wird ersetzt."""
    path = Path(path or ROOT / "data" / "history.csv")
    cols = ["date", "ticker", "category", "row_label", "stable", "peg", "growth", "quality", "price"]
    rows = []
    if path.exists():
        rows = [r for r in csv.DictReader(open(path, encoding="utf-8")) if r["date"] != res["as_of"]]
    for s in res["stocks"]:
        rows.append({"date": res["as_of"], "ticker": s["ticker"], "category": s["category"], "row_label": s["row_label"],
                     "stable": int(s["stable"]), "peg": "" if s["peg"] is None else round(s["peg"], 3),
                     "growth": "" if s["growth"] is None else round(s["growth"], 2), "quality": s["quality"],
                     "price": "" if s["price"] is None else round(s["price"], 4)})
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def main():
    res = build()
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "lynch.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    cols = ["ticker", "name", "tier", "category_label", "row_label", "range_label", "quality", "pass", "fail", "rated", "peg", "peg_ttm", "peg_fwd", "lynch_ratio", "pe_ttm", "pe_fwd", "growth", "growth_low", "growth_high", "growth_basis", "analysts", "inst_pct", "neglected", "fair_gap_pct", "ev_fcf", "div_yield", "flags"]
    with open(ROOT / "data" / "lynch.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for s in res["stocks"]:
            w.writerow([("; ".join(s[c]) if c == "flags" else (round(s[c], 3) if isinstance(s[c], float) else s[c])) for c in cols])
    if res["as_of"]:
        write_history(res)
    print(f"{len(res['stocks'])} bewertet, {len(res['missing'])} ohne Rohdaten: {res['missing']}")
    for w_ in res["warnings"]:
        print("WARNUNG:", w_)


if __name__ == "__main__":
    main()
