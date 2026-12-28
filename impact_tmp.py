import json, sys
sys.path.insert(0,"src")
import lynch, sec_history as sh, portfolio as pf, inspect
raw=json.load(open("data/raw.json")); sec=sh.load()
def run(s):
    o=lynch.build(raw=raw,sec=s); o=o[0] if isinstance(o,tuple) else o
    st=o["stocks"] if isinstance(o,dict) else o
    return {x["ticker"]:x for x in st}
a,b=run({}),run(sec)
print("ANZAHL",len(a),"mit SEC",sum(1 for t in b if (sec.get(t) or {}).get("years")),"bewertbar",sum(1 for x in b.values() if x["slump_years"]))
for t in b:
    x,y=a[t],b[t]
    if x["category"]!=y["category"]:
        print("WECHSEL",t,"|",x["category_label"],x["range_label"],x["metric"],f"{x['pass']}/{x['fail']}","->",y["range_label"],y["metric"],f"{y['pass']}/{y['fail']}","|",lynch.slump_text([h for h in sec[t]["years"] if h["end"] in y["slumps"]]))
for t,y in b.items():
    if y["slumps"] and len(y["slumps"])==1 and y["category"] in lynch.GROWTH_CATS:
        print("HINWEIS",t,y["category_label"],lynch.slump_text([h for h in sec[t]["years"] if h["end"] in y["slumps"]]))
print("MANUELL", {t:(len(y["slumps"]) if y["slumps"] is not None else None, y["slump_years"]) for t,y in b.items() if y["category_source"]=="manuell"})
print("OHNE", [t for t in b if not b[t]["slump_years"]])
print("FINANZ", [t for t in b if (raw["stocks"].get(t) or {}).get("sector")=="Financial Services"])
cfg=pf.load_config(); tr=pf.read_trades()+pf.pending_as_trades(pf.read_orders())
for n,s in (("ALT",a),("NEU",b)):
    r=pf.propose(cfg,s,tr,pf.read_stories(),raw["as_of"])
    print("DEPOT",n,[(p["action"],p["ticker"],p["rule"],p["reason"][:90]) for p in r["proposals"]],"Kandidaten",r["n_candidates"],[t for t,x in s.items() if pf.eligible(cfg,x)[0]])
for t in list(pf.positions_from(tr))+["NVDA","AMD","MU"]:
    print("REIHE",t,b.get(t,{}).get("category_label"),[(y["end"][:7],round(y["ni"]/1e6),y["ni_chg"],y["rev_chg"]) for y in (sec.get(t) or {}).get("years",[])])
