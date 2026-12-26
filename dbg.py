import collections as C, json, pandas as pd, numpy as np
import journal, ma200
P=ma200.Params(); now=pd.Timestamp.now(tz=ma200.ET)
t=sorted({r['ticker'] for r in json.load(open('cache/ma200.json'))['rows']})[:400]
px=journal.fetch_daily([x.replace('.','-') for x in t],'2005-01-01'); print('px',len(px))
print('last',C.Counter(str(d.index[-1].date()) for d in px.values()).most_common(5))
k=list(px)[0]; print(k); print(px[k].tail(4)); print('SPY'); print(journal.fetch_daily(['SPY'],'2026-12-10')['SPY'].tail(6))
flat=C.Counter(str(d.index[-1].date()) for d in px.values() if d.high.iloc[-1]==d.low.iloc[-1]); print('flat',flat)
for back in range(0,12):
    n=C.Counter()
    for d in px.values():
        e=d.iloc[:len(d)-back] if back else d
        if len(e)<202: continue
        r=ma200.touch200(e,P,'D'); n['fresh']+=bool(r)
        m=e.close.rolling(200).mean(); n['plain']+=bool(e.low.iloc[-1]<=m.iloc[-1] and e.close.iloc[-2]>m.iloc[-2])
    print('DAY',back,dict(n))
