import sys, re, urllib.request, urllib.error
sys.path.insert(0,"src")
import sec_history as sh
for u in (sh.TICKERS_URL, sh.FACTS_URL.format(cik=1045810)):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": sh.UA}), timeout=60) as r:
            print("DIAG", u, r.status, r.headers.get("Content-Length"))
    except urllib.error.HTTPError as e:
        print("DIAG", u, e.code, re.sub(r"\s+"," ",re.sub(r"<style.*?</style>|<[^>]+>"," ",e.read().decode("utf-8","replace"),flags=re.S))[:1500])
