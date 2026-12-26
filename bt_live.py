import json,sys
import numpy as np,pandas as pd,seasonal
COST=.0005; ST=(.5,1.,2.,3.)
def sim(o,h,l,c,i,e,k,same):
    """k — стоп в $. -> [R при цели 2R, 3R, 60 дней со стопом], та же доходность %"""
    st=e-k; n=min(len(c),i+60); r=[None]*3; tg=(e+2*k,e+3*k,None); fee=lambda x:COST*(e+x)
    for j in range(i,n):
        if l[j]<=st:
            x=st if j==i else min(st,o[j]); r=[(x-e-fee(x))/k if a is None else a for a in r]; break
        if not(same and j==i):
            for q in(0,1):
                if r[q] is None and h[j]>=tg[q]: x=tg[q] if j==i else max(tg[q],o[j]); r[q]=(x-e-fee(x))/k
    x=c[n-1]; return [(x-e-fee(x))/k if a is None else a for a in r]
tk=seasonal.prefilter(seasonal.all_us_stocks(),seasonal.Params()); hs=seasonal.download(sorted(set(tk)|{'SPY'}),17)
end=max(d.index[-1] for d in hs.values()); Y=end-pd.DateOffset(years=10); print('##',len(hs),Y.date(),end.date(),flush=True)
D={};EV=[]
for t,df in hs.items():
    df=df.dropna(subset=['open','high','low','close','volume']); df=df[(df['open']>0)&(df['low']>0)]
    if len(df)<500: continue
    o,h,l,c,v=(df[k].to_numpy(float) for k in('open','high','low','close','volume')); ix=df.index
    pc=np.r_[c[0],c[:-1]]; tr=np.maximum(h,pc)-np.minimum(l,pc); atr=pd.Series(tr).rolling(14).mean().to_numpy(); dv=pd.Series(c*v).rolling(20).median().to_numpy()
    y=max(260,int(np.searchsorted(ix,Y))); D[t]=(o,h,l,c,atr,dv,y)
    for typ in('SMA',):
        ma=(pd.Series(c).rolling(200).mean() if typ=='SMA' else pd.Series(c).ewm(span=200,adjust=False).mean()).to_numpy()
        hist=[]; last=-99
        ab=c>ma; run=0
        for i in range(221,len(c)-1):
            run=run+1 if ab[i-1] else 0
            if run<10 or i-last<10 or l[i]>ma[i-1] or not atr[i-1]>0: continue
            last=i; m=ma[i-1]; a=atr[i-1]
            # исход касания: +3 ATR раньше, чем закрытие на 1,5 ATR ниже средней
            res=None;dn=None
            for j in range(i,min(len(c),i+40)):
                if c[j]<m-1.5*a: res=0;dn=j;break
                if j>i and h[j]>=m+3*a: res=1;dn=j;break
            if res is None and i+40<=len(c): res=0;dn=i+39
            if i>=y and i<len(c)-1 and c[i-1]>=5 and dv[i-1]>=1e7 and a>=.01*c[i-1]:
                past=[r for r,d in hist if d<i]; nb=sum(past); e=min(o[i],m)
                if e>m-a and 5<=nb<=10: EV.append((t,typ,i,str(ix[i].date()),nb,len(past),float(ma[i-1]>ma[i-21]),e,a,res))
            if res is not None: hist.append((res,dn))
print('## касаний',len(EV),flush=True)
import yfinance as yf
g=yf.download('^GSPC',start='1989-01-01',auto_adjust=True,progress=False); g.columns=[(x[0] if isinstance(x,tuple) else x).lower() for x in g.columns]
for a,x in g['close'].dropna().items(): print('$$',a.date(),round(float(x),2))
IX={t:hs[t].dropna(subset=['open','high','low','close','volume']) for t in D}; IX={t:d[(d['open']>0)&(d['low']>0)].index for t,d in IX.items()}
for t,typ,i,d,nb,nt,up,e,a,res in EV:
    o,h,l,c,at,dv,y=D[t]
    if i+60>len(c): continue
    print('@@',d,up*1,*(round(sim(o,h,l,c,i,e,s*a,True)[1],3) for s in ST),round(c[i+59]/e-1,4))
names=[t for t in D if t!='SPY']; rng=np.random.default_rng(5); n=0
SM={}
while n<40000:
    t=names[rng.integers(len(names))]; o,h,l,c,at,dv,y=D[t]
    if len(c)-y<80: continue
    q=int(rng.integers(y,len(c)-61))
    # чтобы акции с короткой историей не попадали чаще: вес по длине
    if rng.random()>(len(c)-y)/2520 or c[q-1]<5 or not dv[q-1]>=1e7 or not at[q-1]>=.01*c[q-1]: continue
    if t not in SM: SM[t]=pd.Series(c).rolling(20).mean().to_numpy()
    sm=SM[t]; e=o[q]; k=2*at[q-1]; x=None                # выход как у Episodic Pivot: стоп 2 ATR, закрытие под SMA20
    for j in range(q,min(len(c)-1,q+120)):
        if l[j]<=e-k: x=min(e-k,o[j]) if j>q else e-k; break
        if c[j]<sm[j]: x=o[j+1]; break
    if x is None: x=c[min(len(c)-1,q+119)]
    print('%%',IX[t][q].date(),*(round(sim(o,h,l,c,q,e,s*at[q-1],False)[1],3) for s in ST),round(c[q+59]/e-1,4),round(x*.999/(e*1.001)-1,4)); n+=1
