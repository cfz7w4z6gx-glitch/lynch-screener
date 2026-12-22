"""Lädt Rohdaten je Ticker von Yahoo Finance (yfinance) nach data/raw.json.

Jedes Feld ist eine Zahl oder None. Fehlende Werte werden NICHT geschätzt.
"""
import csv, json, math, os, re, sys, time, urllib.error, urllib.parse, urllib.request, datetime as dt
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from universe import load_universe


def num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def row_val(df, names, col=0):
    """Wert aus einer yfinance-Statement-Tabelle (Zeilen = Positionen, Spalten = Perioden, neueste zuerst)."""
    if df is None or getattr(df, "empty", True):
        return None
    for n in names:
        if n in df.index and col < df.shape[1]:
            return num(df.loc[n].iloc[col])
    return None


def hist_cagr(vals):
    """CAGR aus einer Liste [neueste, ..., älteste]; None wenn Anfang/Ende nicht positiv."""
    v = [x for x in vals if x is not None]
    if len(v) < 3 or v[0] <= 0 or v[-1] <= 0:
        return None
    return ((v[0] / v[-1]) ** (1 / (len(v) - 1)) - 1) * 100


def gross_margins(inc, n=4):
    """Bruttomargen in % je Geschäftsjahr, neueste zuerst (None, wenn Bruttogewinn oder Umsatz fehlen)."""
    out = []
    for i in range(min(n, inc.shape[1] if inc is not None and not getattr(inc, "empty", True) else 0)):
        gp, rev = row_val(inc, ["Gross Profit"], i), row_val(inc, ["Total Revenue", "Operating Revenue"], i)
        out.append(gp / rev * 100 if gp is not None and rev else None)
    return out


def quarterly_debt(qbs, n=6):
    """Gesamtschulden der letzten Quartale, neueste zuerst."""
    if qbs is None or getattr(qbs, "empty", True):
        return []
    return [v for v in (row_val(qbs, ["Total Debt"], i) for i in range(min(n, qbs.shape[1]))) if v is not None]


def monthly_closes(hp):
    """Monatsschlusskurse als Liste [{"m": "YYYY-MM", "c": Kurs}], alt -> neu, ohne Lücken-Werte (für den Lynch-Chart)."""
    out = []
    for idx, v in hp.items():
        c = num(v)
        if c is not None and c > 0:
            out.append({"m": pd.Timestamp(idx).strftime("%Y-%m"), "c": round(c, 2)})
    return out


def price_perf(closes, months):
    """Kursänderung in % über `months` Monatsschlusskurse (Reihe alt -> neu); None wenn zu kurz."""
    try:
        c = [float(x) for x in closes if x == x]
    except (TypeError, ValueError):
        return None
    if len(c) <= months or c[-months - 1] <= 0:
        return None
    return (c[-1] / c[-months - 1] - 1) * 100


FMP_URL = "https://financialmodelingprep.com/stable/analyst-estimates"


def fmp_growth(symbol, key):
    """Forward-zu-Forward-EPS-CAGR aus FMP-Jahresschätzungen: erstes bis drittes künftiges GJ (2 Jahre). Das laufende GJ (Ende in < 60 Tagen oder schon vorbei) wird übersprungen, weil dort Einmaleffekte stecken.

    Rückgabe: (g_prozent | None, status). Der Key taucht nie in Status- oder Fehlertexten auf.
    """
    q = urllib.parse.urlencode({"symbol": symbol, "period": "annual", "limit": 10, "apikey": key})
    try:
        with urllib.request.urlopen(f"{FMP_URL}?{q}", timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # Netzwerk, JSON
        return None, type(e).__name__
    if isinstance(body, dict):  # FMP meldet Einschränkungen als Objekt
        msg = re.sub(r"apikey=\S+", "apikey=***", str(body.get("Error Message") or body.get("message") or body))[:120]
        return None, "API: " + msg
    if not body:
        return None, "keine Daten (Symbol evtl. nicht im Free-Plan)"
    cutoff = (dt.date.today() + dt.timedelta(days=60)).isoformat()  # laufendes, fast abgeschlossenes GJ überspringen (Basiseffekte)
    fut = []
    for r in body:
        d, e = r.get("date"), num(r.get("epsAvg") if r.get("epsAvg") is not None else r.get("estimatedEpsAvg"))
        if d and e is not None and d > cutoff:
            fut.append((d, e))
    fut.sort()
    fut = fut[:3]
    if len(fut) < 3:
        return None, f"nur {len(fut)} künftige Jahre"
    if fut[0][1] <= 0 or fut[-1][1] <= 0:
        return None, "EPS-Schätzung <= 0"
    n = len(fut) - 1
    return ((fut[-1][1] / fut[0][1]) ** (1 / n) - 1) * 100, f"ok ({fut[0][0][:4]}-{fut[-1][0][:4]}, 2J-CAGR)"


def fetch_one(sym):
    t = yf.Ticker(sym)
    info = t.get_info() or {}
    out = {"yahoo": sym, "fetched": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"}
    price = num(info.get("currentPrice") or info.get("regularMarketPrice"))
    out.update(
        currency=info.get("currency"), fin_currency=info.get("financialCurrency"),
        sector=info.get("sector"), price=price, mcap=num(info.get("marketCap")),
        pe_ttm=num(info.get("trailingPE")), pe_fwd=num(info.get("forwardPE")),
        eps_ttm=num(info.get("trailingEps")), eps_fwd=num(info.get("forwardEps")),
        sales_growth=None if info.get("revenueGrowth") is None else num(info.get("revenueGrowth")) * 100,
        payout=None if info.get("payoutRatio") is None else num(info.get("payoutRatio")) * 100,
        de=num(info.get("debtToEquity")),
        inst_pct=None if info.get("heldPercentInstitutions") is None else num(info.get("heldPercentInstitutions")) * 100,
        analysts=num(info.get("numberOfAnalystOpinions")),
        cash=num(info.get("totalCash")), total_debt=num(info.get("totalDebt")),
        shares=num(info.get("sharesOutstanding")), pb=num(info.get("priceToBook")),
    )
    # Dividendenrendite robust aus Jahresdividende / Kurs (yfinance-Einheit von dividendYield wechselte)
    rate = num(info.get("dividendRate") or info.get("trailingAnnualDividendRate"))
    out["div_yield"] = (rate / price * 100) if rate is not None and price else 0.0 if info.get("dividendRate") is None else None
    ev, fcf = num(info.get("enterpriseValue")), num(info.get("freeCashflow"))
    out["ev_fcf"] = ev / fcf if ev and fcf and fcf > 0 else None
    out["fcf_negative"] = bool(fcf is not None and fcf <= 0)

    # --- Wachstum: langfristiger Konsens (+5y), sonst nächstes GJ, sonst Historie
    out["g_lt"] = out["g_1y"] = out["g_hist"] = None
    try:
        ge = t.growth_estimates
        if ge is not None and "+5y" in ge.index:
            out["g_lt"] = None if num(ge.loc["+5y"].iloc[0]) is None else num(ge.loc["+5y"].iloc[0]) * 100
    except Exception:
        pass
    try:
        ee = t.earnings_estimate
        if ee is not None and "+1y" in ee.index and "growth" in ee.columns:
            g = num(ee.loc["+1y", "growth"])
            out["g_1y"] = None if g is None else g * 100
    except Exception:
        pass

    # --- Statements: EPS-Historie, 5J-KGV-Näherung, Lager, Aktienzahl
    try:
        inc = t.income_stmt
        eps_hist = [row_val(inc, ["Diluted EPS", "Basic EPS"], i) for i in range(inc.shape[1])] if inc is not None and not inc.empty else []
        out["g_hist"] = hist_cagr(eps_hist)
        hp = t.history(period="6y", interval="1mo")["Close"]
        hp.index = pd.DatetimeIndex(hp.index).tz_localize(None)
        out["perf_3m"], out["perf_3y"] = price_perf(hp.values, 3), price_perf(hp.values, 36)
        out["price_history"] = monthly_closes(hp)
        pes = []
        for i, e in enumerate(eps_hist):
            if e and e > 0:
                end = pd.Timestamp(inc.columns[i]).tz_localize(None)
                s = hp[hp.index <= end]
                if len(s):
                    pes.append(float(s.iloc[-1]) / e)
        out["pe_5y_avg"] = sum(pes) / len(pes) if len(pes) >= 3 else None
        out["pe_avg_years"] = len(pes)
        out["eps_history"] = [{"fy_end": str(inc.columns[i].date()), "eps": e} for i, e in enumerate(eps_hist) if e is not None]
    except Exception as e:
        out.update(pe_5y_avg=None, pe_avg_years=0, eps_history=[], perf_3m=None, perf_3y=None, note_income=str(e)[:120])
        out.setdefault("price_history", [])
    try:
        out["gm_hist"] = gross_margins(t.income_stmt)
    except Exception:
        out["gm_hist"] = []
    try:
        out["debt_q"] = quarterly_debt(t.quarterly_balance_sheet)
    except Exception:
        out["debt_q"] = []
    try:
        bs = t.balance_sheet
        inv0, inv1 = row_val(bs, ["Inventory"], 0), row_val(bs, ["Inventory"], 1)
        out["inventory_growth"] = (inv0 / inv1 - 1) * 100 if inv0 and inv1 else None
        out["lt_debt"] = row_val(bs, ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"], 0)
        sh0, sh1 = row_val(bs, ["Ordinary Shares Number", "Share Issued"], 0), row_val(bs, ["Ordinary Shares Number", "Share Issued"], 1)
        out["share_change"] = (sh0 / sh1 - 1) * 100 if sh0 and sh1 else None
    except Exception:
        out.update(inventory_growth=None, lt_debt=None, share_change=None)
    out["insider_buys"] = out["insider_sells"] = None
    try:
        out["insider_buys"], out["insider_sells"] = insider_counts(t.insider_transactions)
    except Exception:
        pass
    return out


def insider_counts(df, today=None, days=180):
    """(Käufe, Verkäufe) der letzten `days` Tage aus yfinance.insider_transactions.

    Ausgewertet werden die Spalten „Transaction“ und „Text“ zusammen (yfinance füllt je nach Version nur eine).
    Unbekannte Struktur oder keine einzige erkennbare Transaktion -> (None, None), damit „0 / 0“ nicht als Ergebnis zählt.
    """
    if df is None or getattr(df, "empty", True):
        return None, None
    cols = {str(c).lower(): c for c in df.columns}
    dcol = cols.get("start date") or cols.get("date")
    tcols = [cols[k] for k in ("transaction", "text") if k in cols]
    if dcol is None or not tcols:
        return None, None
    today = pd.Timestamp(today or dt.date.today())
    d = pd.to_datetime(df[dcol], errors="coerce").dt.tz_localize(None)
    recent = df[d >= today - pd.Timedelta(days=days)]
    if recent.empty:
        return None, None
    txt = pd.Series([" ".join(map(str, row)).lower() for row in recent[tcols].itertuples(index=False)])
    buys = int(txt.str.contains("purchase|buy|acquisition").sum())
    sells = int(txt.str.contains("sale|sell").sum())
    if buys == 0 and sells == 0:
        return None, None
    return buys, sells


def fetch_benchmark(symbol="SPY"):
    """Kurs des Benchmarks (investierbarer Proxy für den S&P 500). Bei Fehler None."""
    try:
        info = yf.Ticker(symbol).get_info() or {}
        price = num(info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose"))
        return {"symbol": symbol, "price": price} if price else None
    except Exception:
        return None


def main():
    rows = load_universe()
    only = set(sys.argv[1:])
    data, errors, fmp_status = {}, {}, {}
    fmp_key = os.environ.get("FMP_API_KEY", "").strip()
    for r in rows:
        if only and r["ticker"] not in only:
            continue
        for attempt in range(3):
            try:
                data[r["ticker"]] = fetch_one(r["yahoo"])
                break
            except Exception as e:  # Rate-Limit etc.
                errors[r["ticker"]] = f"{type(e).__name__}: {e}"[:200]
                time.sleep(5 * (attempt + 1))
        else:
            continue
        errors.pop(r["ticker"], None)
        data[r["ticker"]]["tier"] = r["tier"]
        if fmp_key and r["tier"] == "core":     # FMP-Free-Plan deckt Nebenwerte nicht ab, Aufrufe sparen
            g, status = fmp_growth(r["yahoo"], fmp_key)
            data[r["ticker"]]["g_fmp"] = g
            fmp_status[r["ticker"]] = status
        time.sleep(1.0 if r["tier"] == "core" else 1.5)
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "raw.json").write_text(json.dumps({"as_of": dt.date.today().isoformat(), "stocks": data, "errors": errors, "fmp_status": fmp_status, "benchmark": fetch_benchmark()}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(data)} geladen, {len(errors)} Fehler", errors if errors else "")
    if fmp_key:
        ok_n = sum(v.startswith("ok") for v in fmp_status.values())
        print(f"FMP: {ok_n} von {len(fmp_status)} mit Wachstum")
        for t, v in fmp_status.items():
            if not v.startswith("ok"):
                print(f"  FMP {t}: {v}")
        with open(ROOT / "data" / "fmp_status.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f); w.writerow(["ticker", "status", "g_fmp_pct"])
            for t, v in fmp_status.items():
                g = data[t].get("g_fmp")
                w.writerow([t, v, "" if g is None else round(g, 2)])
    else:
        print("FMP_API_KEY nicht gesetzt: FMP-Stufe übersprungen")
    if not data:
        sys.exit(1)


if __name__ == "__main__":
    main()
