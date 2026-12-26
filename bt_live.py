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
    need=sorted({e['t'] for e in ev if e['gap']>=.10 and e['pre']<=.2 and e['vol']>=3 and e['green']}); ev=[e for e in ev if e['t'] in set(need) and e['gap']>=.10 and e['pre']<=.2 and e['vol']>=3 and e['green']]; ts=need; print('## нужно',len(ev),len(ts),flush=True)
    def get(t):
        time.sleep(1.2)
        for a in range(5):
            try:
                x=yf.Ticker(t.replace('.','-')).get_earnings_dates(limit=32)
                if x is None or not len(x):
                    if a<3: time.sleep(20*(a+1)); continue
                    return t,{}
                r={}
                for q,row in x.iterrows():
                    s=E.session_of(q); rd=E.reaction_day(q.date(),s); sp=[row[k] for k in x.columns if 'urprise' in k]
                    r[str(rd)]=(float(sp[0]) if sp and sp[0]==sp[0] else None)
                return t,r
            except Exception as ex: err=ex; time.sleep(4*(a+1))
        return t,None
    with ThreadPoolExecutor(2) as p: ED=dict(p.map(get,ts))
    for t in list(ED)[:0]: pass
    print('## даты отчётов: нет ответа',sum(v is None for v in ED.values()),'пусто',sum(v=={} for v in ED.values()),flush=True)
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
        ds=ED.get(e['t']); 
        if not ds: e['er']=-1
        else:
            hit=e['d'] if e['d'] in ds else None; e['er']=int(hit is not None); e['sp']=ds.get(hit) if hit else None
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
