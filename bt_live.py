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
tk=seasonal.prefilter(seasonal.all_us_stocks(),seasonal.Params()); hs=seasonal.download(sorted(set(tk)|{'SPY'}),14)
end=max(d.index[-1] for d in hs.values()); Y=end-pd.DateOffset(years=5); print('##',len(hs),Y.date(),end.date(),flush=True)
D={};EV=[]
for t,df in hs.items():
    df=df.dropna(subset=['open','high','low','close','volume']); df=df[(df['open']>0)&(df['low']>0)]
    if len(df)<500: continue
    o,h,l,c,v=(df[k].to_numpy(float) for k in('open','high','low','close','volume')); ix=df.index
    pc=np.r_[c[0],c[:-1]]; tr=np.maximum(h,pc)-np.minimum(l,pc); atr=pd.Series(tr).rolling(14).mean().to_numpy(); dv=pd.Series(c*v).rolling(20).median().to_numpy()
    y=max(260,int(np.searchsorted(ix,Y))); D[t]=(o,h,l,c,atr,dv,y)
    for typ in('SMA','EMA'):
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
                if e>m-a: EV.append((t,typ,i,str(ix[i].date()),nb,len(past),float(ma[i-1]>ma[i-21]),e,a,res))
            if res is not None: hist.append((res,dn))
print('## касаний',len(EV),flush=True)
names=[t for t in D if t!='SPY']; rng=np.random.default_rng(5); out=[]
for t,typ,i,d,nb,nt,up,e,a,res in EV:
    o,h,l,c,at,dv,y=D[t]; r=dict(t=t,m=typ,d=d,nb=nb,nt=nt,up=int(up),res=res,op=int(i+60>len(c)))
    r['r']=[[round(x,3) for x in sim(o,h,l,c,i,e,s*a,True)] for s in ST]
    # подтверждение: закрытие дня касания выше средней и зелёная свеча → вход на следующем открытии
    j=i+1; r['f']=int(c[i]>e and c[i]>o[i])
    r['q']=[[round(x,3) for x in sim(o,h,l,c,j,o[j],max(o[j]-l[i],0)+s*a,False)] for s in(.1,.5)] if r['f'] else None
    r['p']=[round(c[i+k]/e-1,4) if i+k<len(c) else None for k in(20,60)]
    z=None
    for _ in range(60):
        w=D[names[rng.integers(len(names))]]; O,H,L,C,A,V,yy=w; n=len(C)
        if n-yy<80: continue
        q=int(rng.integers(yy,n-61))
        if C[q-1]<5 or not V[q-1]>=1e7 or not A[q-1]>=.01*C[q-1]: continue
        z=[[round(x,3) for x in sim(O,H,L,C,q,O[q],s*A[q-1],False)] for s in ST]; r['cp']=[round(C[q+k]/O[q]-1,4) for k in(20,60)]; break
    r['c']=z; print('@@'+json.dumps(r,separators=(',',':')))
