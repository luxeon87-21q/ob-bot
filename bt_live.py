import json,sys
import numpy as np,pandas as pd,yfinance as yf
import data
import hammer as H
N=3; COST=.0005
def boll(x): return bool(x)
def prep(h1):
    h1=h1.dropna(subset=['open','high','low','close']); d=data.to_4h(h1); d=d[d['volume']>0]
    return h1,d
def scan(t,h1,d,loose=False,log=None):
    o,h,l,c,v=(d[k].to_numpy(float) for k in('open','high','low','close','volume')); n=len(c); ix=d.index
    pc=np.r_[c[0],c[:-1]]; tr=np.maximum(h,pc)-np.minimum(l,pc); atr=pd.Series(tr).rolling(14).mean().to_numpy(); av=pd.Series(v).rolling(20).median().shift(1).to_numpy(); dv=(pd.Series(c*v).rolling(40).median()*2).to_numpy()
    SH=[];SL=[];arm=None;ch=None;out=[];F={}
    f=lambda k:F.__setitem__(k,F.get(k,0)+1)
    i=25
    while i<n-3:
        p=i-N                                              # экстремум виден только через N баров
        if p>=N:
            if h[p]>max(h[p-N:p].max(),h[p+1:p+N+1].max()): SH.append(p)
            if l[p]<min(l[p-N:p].min(),l[p+1:p+N+1].min()): SL.append(p)
        if arm is None and len(SH)>1 and len(SL)>1:
            a,b=SL[-2:]; x,y=SH[-2:]
            if l[b]<l[a] and h[y]<h[x] and (c[a+1:i+1]<l[a]).any() and i-x<=120:
                lo=min(x,a)+int(np.argmin(l[min(x,a):i+1])); q=[s for s in SH if s<lo]
                if q: arm=dict(wl=lo,lh=q[-1]); f('1 тренд'); ch=None
        if arm:
            if l[i]<l[arm['wl']]:
                q=[s for s in SH if s<i]; arm=dict(wl=i,lh=q[-1] if q else arm['lh']); ch=None
            elif ch is None and c[i]>h[arm['lh']]: ch=i; f('2 CHoCH')
            elif ch is None and i-arm['wl']>120: arm=None
            if arm and ch is not None:
                if i-max(ch,arm.get('pk',0))>60: arm=None; f('нет пробойного бара')
                else:
                    pk=arm.get('pk'); ps=[s for s in SH if s>arm['wl']]; L=max([h[arm['lh']]]+[h[s] for s in ps[-1:]]); ok=pk is None or (ps and ps[-1]>=pk)
                    rg=h[i]-l[i]
                    if ok and c[i]>L and rg>0:
                        t1=(c[i]-L)>=.3*tr[i]; t2=tr[i]>=1.2*atr[i-1] and c[i]-o[i]>=.6*rg and h[i]-c[i]<=.2*rg; t3=c[i]>=5 and dv[i]>=1e7
                        if log is not None: log.append((str(ix[i]),round(L,2),[round(float(z[i]),2) for z in(o,h,l,c)],round(v[i]/av[i],2),round(tr[i]/atr[i-1],2),boll(t1),boll(t2),boll(t3)))
                        if t1 and t2 and t3:
                            f('3 пробойный бар')
                            if c[i+1]>=L and c[i+2]>=L and l[i+1]>=l[i] and l[i+2]>=l[i]:
                                f('3 удержан'); wl=arm['wl']; e0=ix[i]; m=h1[(h1.index>=ix[i])&(h1.index<(ix[i+1]))]
                                poc=float(((m['high']+m['low']+m['close'])/3).iloc[int(np.argmax(m['volume'].to_numpy()))]) if len(m) else L
                                top=max(L,poc)+.15*atr[i]; bot=min(L,poc)-.15*atr[i]; st=l[i]-.02*atr[i]
                                k=i; mx=k; away=False; tests=0; fin=False; jj=k+1; ih0=None; j=k+1
                                while j<min(n-1,k+81):
                                    if j>k+2 and away and l[j]<=top:
                                        tests+=1; ih=mx; r=v[ih+1:j] ; vol=(r.mean()<.8*v[k]) if len(r) else True
                                        g='B' if tests==1 else 'A'; e=min(o[j],top); WH=h[ih]-l[wl]
                                        if e>st: out.append(dict(t=t,ty='F' if pk is None else 'C',vr=round(float(v[k]/av[k]),2),g=g,k=k,j=j,d=str(ix[j]),kd=str(ix[k]),wd=str(ix[wl]),L=round(L,3),poc=round(poc,3),top=round(top,3),bot=round(bot,3),e=e,st=st,ih=float(h[ih]),wl=float(l[wl]),WH=float(WH),bars=int(ih-wl),days=(ix[ih]-ix[wl]).days,vol=boll(vol),atr=float(atr[j-1])))
                                        away=False; base=h[ih]
                                        if tests>=2: break
                                    if c[j]<l[k]: break
                                    if h[j]>h[mx]: mx=j; 
                                    if not away and j>=k+1 and ((tests==0 and h[k+1:j+1].max()>top+.25*atr[k]) or (tests==1 and h[j]>base)): away=True
                                    j+=1
                                arm['pk']=k; i=k; f('пробой '+('F' if pk is None else 'C'))
                            else: f('3 ложный'); arm['pk']=i if pk is not None else None; arm=arm if pk is not None else None
        i+=1
    return out,F,(o,h,l,c,atr,ix)
def sim(q,j,e,st,tg,days):
    o,h,l,c,_,ix=q; end=ix[j]+pd.Timedelta(days=days); r=e-st; fee=lambda x:COST*(e+x)
    for i in range(j,len(c)):
        if ix[i]>end: x=o[i]; return (x-e-fee(x))/r,'время'
        if l[i]<=st: x=min(st,o[i]) if i>j else st; return (x-e-fee(x))/r,'стоп'
        if i>j and h[i]>=tg: x=max(tg,o[i]); return (x-e-fee(x))/r,'цель'
    x=c[-1]; return (x-e-fee(x))/r,'открыта'
def part(q,j,e,st,t1,t2,days,be=True):
    o,h,l,c,_,ix=q; end=ix[j]+pd.Timedelta(days=days); r=e-st; fee=lambda x:COST*(e+x); g=0.; left=1.; s=st; hit=False
    for i in range(j,len(c)):
        if ix[i]>end: x=o[i]; return (g+left*(x-e-fee(x)))/r,'T1+время' if hit else 'время'
        if l[i]<=s: x=min(s,o[i]) if i>j else s; return (g+left*(x-e-fee(x)))/r,'T1+стоп' if hit else 'стоп'
        if i>j:
            if not hit and h[i]>=t1:
                x=max(t1,o[i]); g=.5*(x-e-fee(x)); left=.5; hit=True
                if h[i]>=t2: y=max(t2,o[i]); return (g+left*(y-e-fee(y)))/r,'T2'
                if be: s=e
                continue
            if hit and h[i]>=t2: x=max(t2,o[i]); return (g+left*(x-e-fee(x)))/r,'T2'
    x=c[-1]; return (g+left*(x-e-fee(x)))/r,'открыта'
def main():
    ot=json.load(open('cache/options.json')); u=json.load(open('cache/opt_universe.json'))['tickers']
    tk=sorted({t for t,z in ot.items() if (z or {}).get('oi',0)>=5000}|set(u)|set(H.ETFS)|{'APPX','APP','SBUX'}); Q={};S=[];FF={}
    for a in range(0,len(tk),60):
        b=tk[a:a+60]; raw=yf.download([x.replace('.','-') for x in b],period='729d',interval='1h',group_by='ticker',auto_adjust=False,progress=False,threads=True,prepost=False)
        for t in b:
            try:
                z=raw[t.replace('.','-')].copy(); z.columns=[x.lower() for x in z.columns]
                z=z.dropna(subset=['open','high','low','close']); z.index=z.index.tz_convert('America/New_York')
                if len(z)<700: 
                    if t not in('APPX',): continue
                h1,d=prep(z); lg=[] if t in('SBUX','APPX','APP') else None
                s,F,q=scan(t,h1,d,log=lg); Q[t]=q; S+=s
                for k,x in F.items(): FF[k]=FF.get(k,0)+x
                if lg is not None:
                    for x in lg: print('LOG',t,x)
                    for x in s: print('SIG',t,json.dumps(x,default=str))
                if t=='SBUX':
                    for ts,r in z.loc['2026-10-19':'2026-10-26'].iterrows(): print('H1',ts,*(round(float(r[k]),2) for k in('open','high','low','close')),int(r['volume']))
                    for ts,r in d.loc['2026-09-20':'2026-12-26'].iterrows(): print('H4',ts,*(round(float(r[k]),2) for k in('open','high','low','close')),int(r['volume']))
            except Exception as ex: print('ERR',t,type(ex).__name__,str(ex)[:80])
    print('## тикеров',len(Q),json.dumps(FF,ensure_ascii=False),min(q[5][0] for q in Q.values()),max(q[5][-1] for q in Q.values()))
    rng=np.random.default_rng(2); nm=list(Q)
    for x in S:
        q=Q[x['t']]; e,st=x['e'],x['st']; r=e-st; hz=max(35,int(1.5*x['days'])); tg=dict(E=e+x['WH'],I=x['ih']+x['WH'],H=max(x['ih'],e+.01*e),R2=e+2*r,R3=e+3*r)
        x['r']={k:[round(z[0],3),z[1]] for k,v in tg.items() for z in[sim(q,x['j'],e,st,v,hz)]}; x['r']['P']=[round(y,3) if k==0 else y for k,y in enumerate(part(q,x['j'],e,st,tg['H'],max(tg['E'],tg['H']),hz))]; x['r']['N']=[round(y,3) if k==0 else y for k,y in enumerate(part(q,x['j'],e,st,tg['H'],max(tg['E'],tg['H']),hz,False))]; x['mH']=round((tg['H']-e)/r,2); x['mE']=round(x['WH']/r,2); x['mI']=round((tg['I']-e)/r,2); x['rk']=round(r/e,4); x['hz']=hz
        # срок: достигнута ли цель E за длительность волны / за hz (без учёта стопа)
        o,h,l,c,at,ix=q; a=x['j']+1
        for lab,D in(('t1',x['days']),('t2',hz)): m=ix[a:]<=ix[x['j']]+pd.Timedelta(days=D); x[lab]=bool(m.any() and h[a:][m].max()>=tg['E']); x[lab+'ok']=bool(ix[-1]>=ix[x['j']]+pd.Timedelta(days=D))
        z=[]
        for _ in range(200):
            if len(z)>=4: break
            w=Q[nm[rng.integers(len(nm))]]; O,HH,LL,C,A,I=w; m=len(C)
            if m<200: continue
            i=int(rng.integers(30,m-2)); kk=r/x['atr']*A[i-1]; E0=O[i]
            if I[i]+pd.Timedelta(days=hz)>I[-1] or not(0<kk<E0): continue
            z.append([sim(w,i,E0,E0-kk,E0+(v-e)/r*kk,hz)[0] for v in tg.values()]+[part(w,i,E0,E0-kk,E0+(tg['H']-e)/r*kk,E0+(max(tg['E'],tg['H'])-e)/r*kk,hz,b)[0] for b in(True,False)])
        x['c']=[round(float(y),3) for y in np.mean(z,0)] if z else None; print('@@'+json.dumps(x,default=str,ensure_ascii=False))
main()
