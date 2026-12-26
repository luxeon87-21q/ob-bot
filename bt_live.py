import sys,json,time
import numpy as np,pandas as pd
from concurrent.futures import ThreadPoolExecutor
HOR=120
def J(x): print(json.dumps(x,ensure_ascii=False,separators=(',',':'),default=float))
def ep():
    import seasonal,earnings as E,yfinance as yf,logging
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    COST=.001                                             # 0,1% за сторону
    tk=seasonal.prefilter(seasonal.all_us_stocks(),seasonal.Params()); hs=seasonal.download(sorted(set(tk)|{'APP','SPY'}),6)
    end=max(d.index[-1] for d in hs.values()); Y=end-pd.DateOffset(years=5); print('##',len(hs),Y.date(),end.date(),flush=True)
    D={};ev=[]
    for t,df in hs.items():
        df=df.dropna(subset=['open','high','low','close','volume']); df=df[(df['open']>0)&(df['low']>0)]
        if len(df)<90: continue
        o,h,l,c,v=(df[k].to_numpy(float) for k in('open','high','low','close','volume')); ix=df.index
        pc=np.r_[c[0],c[:-1]]; tr=np.maximum(h,pc)-np.minimum(l,pc); atr=pd.Series(tr).rolling(14).mean().to_numpy()
        sma=pd.Series(c).rolling(20).mean().to_numpy(); dv=pd.Series(c*v).rolling(20).median().to_numpy(); av=pd.Series(v).rolling(20).mean().to_numpy()
        D[t]=dict(o=o,h=h,l=l,c=c,atr=atr,sma=sma,dv=dv,ix=ix,y=max(61,int(np.searchsorted(ix,Y))))
        g=o/pc-1
        for i in np.nonzero(g>=.08)[0]:
            if i<61 or ix[i]<Y or i>len(c)-3 or c[i-1]<3 or not dv[i-1]>=5e6 or g[i]>1.5: continue
            if atr[i-1]<.01*c[i-1]: continue
            ev.append(dict(t=t,i=int(i),d=str(ix[i].date()),gap=round(float(g[i]),4),vol=round(float(v[i]/av[i-1]),2),pre=round(float(c[i-1]/c[i-61]-1),3),
              green=int(c[i]>o[i]),top=round(float((c[i]-l[i])/max(h[i]-l[i],1e-9)),2),day=round(float(c[i]/pc[i]-1),4)))
    ts=sorted({e['t'] for e in ev}); print('## гэпов',len(ev),'тикеров',len(ts),flush=True)
    from curl_cffi import requests as cr
    ses=cr.Session(impersonate='chrome'); 
    spy=[str(x.date()) for x in D['SPY']['ix']]; prev={b:a for a,b in zip(spy,spy[1:])}
    days=sorted({e['d'] for e in ev}|{prev[e['d']] for e in ev if e['d'] in prev})
    def day(d):
        for a in range(4):
            try:
                x=ses.get('https://api.nasdaq.com/api/calendar/earnings?date='+d,timeout=20,headers={'Accept':'application/json','Origin':'https://www.nasdaq.com','Referer':'https://www.nasdaq.com/'})
                return d,((x.json().get('data') or {}).get('rows') or [])
            except Exception as ex: time.sleep(3*(a+1))
        return d,None
    with ThreadPoolExecutor(3) as p: CAL=dict(p.map(day,days))
    print('## дней',len(days),'нет ответа',sum(v is None for v in CAL.values()),'пусто',sum(v==[] for v in CAL.values()),'пример',next((v[0] for v in CAL.values() if v),None),flush=True)
    IDX={d:{r['symbol'].replace('.','-').replace('/','-'):r for r in v} for d,v in CAL.items() if v}
    def num(x):
        try: return float(str(x).replace('$','').replace('(','-').replace(')','').replace(',',''))
        except Exception: return None
    def found(t,d):
        """строка календаря, если гэп в день d — реакция на отчёт; None — данных нет; False — отчёта не было"""
        a,b=IDX.get(d),IDX.get(prev.get(d))
        if a is None and b is None: return None
        r=(a or {}).get(t.replace('.','-'))
        if r and 'after' not in str(r.get('time')): return r
        r=(b or {}).get(t.replace('.','-'))
        if r and 'pre' not in str(r.get('time')): return r
        return False
    def trade(q,i,e,stop,first):
        """вход e, первая проверяемая свеча first; стоп, выход на открытии после закрытия под SMA20"""
        o,h,l,c,s=q['o'],q['h'],q['l'],q['c'],q['sma']; n=min(len(c),first+HOR); x=None
        for j in range(first,n):
            if l[j]<=stop: x=min(stop,o[j]) if j>i else stop; break
            if c[j]<s[j] and j+1<len(c): x=o[j+1]; j+=1; break
        op=0
        if x is None: j=n-1; x=c[j]; op=int(n<first+HOR)
        net=x*(1-COST)-e*(1+COST); return net/(e-stop),net/e,j,op
    def fw(q,i,e,k): return round(q['c'][i+k]*(1-COST)/(e*(1+COST))-1,4) if i+k<len(q['c']) else None
    names=[t for t in D if t!='SPY']; rng=np.random.default_rng(7); T=[]
    for e in ev:
        q=D[e['t']]; i=e['i']; o,h,l,c=q['o'],q['h'],q['l'],q['c']
        rw=found(e['t'],e['d']); e['er']=-1 if rw is None else int(bool(rw))
        if rw: e['sp']=num(rw.get('surprise')); e['eps']=num(rw.get('eps')); e['est']=num(rw.get('epsForecast'))
        for nm,j,px,first in(('close',i,c[i],i+1),('next',i+1,o[i+1],i+1)):
            st=l[i]
            if px-st<.01*px: st=px*.99
            if px<=l[i]: continue
            R,p,xj,op=trade(q,j,px,st,first); k=(px-st)/q['atr'][i-1]
            r=dict(e,n=nm,R=round(R,3),p=round(p,4),rk=round((px-st)/px,4),op=op,x=str(q['ix'][xj].date()),f5=fw(q,j,px,5),f20=fw(q,j,px,20),f60=fw(q,j,px,60)); r.pop('i')
            z=[];tr=0                                  # случайная акция в случайный день 5 лет
            while len(z)<5 and tr<100:
                tr+=1; w=D[names[rng.integers(len(names))]]; m=len(w['c'])
                if m-w['y']<70: continue
                a=int(rng.integers(w['y'],m-61))
                if w['c'][a-1]<3 or not w['dv'][a-1]>=5e6 or w['atr'][a-1]<.01*w['c'][a-1]: continue
                E0=w['o'][a]; S0=E0-k*w['atr'][a-1]
                if S0<=0: continue
                y=trade(w,a,E0,S0,a); z.append((y[0],y[1],fw(w,a,E0,20),fw(w,a,E0,60)))
            r['ctl']=[round(float(u),4) for u in np.mean(z,0)] if z else None; print('@@',end=''); J(r)
    s=D['SPY']; print('%%SPY',round(s['c'][-1]/s['c'][s['y']]-1,4))
def vb():
    import yfinance as yf
    for t,cost in(('BTC-USD',.0015),('ETH-USD',.0015),('SPY',.0003),('QQQ',.0003),('SOXX',.0003),('TQQQ',.0005),('SOXL',.0005)):
        d=yf.download(t,period='6y',interval='1d',auto_adjust=True,progress=False); d.columns=[(x[0] if isinstance(x,tuple) else x).lower() for x in d.columns]
        d=d[['open','high','low','close']].dropna(); d=d[~d.index.duplicated()]
        for a,r in d.iterrows(): print('$$',t,cost,a.date(),*(round(float(r[k]),4) for k in('open','high','low','close')))
{'ep':ep,'vb':vb}[sys.argv[1]]()
