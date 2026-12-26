import json,sys
import numpy as np,pandas as pd
import seasonal
HOR=120; COST=.0005
def sim(o,h,l,c,e20,i,e,stop,tg,mode,same=False):
    """R после издержек, флаг «ещё открыта». t — одна цель; p — трети + безубыток + EMA20; e — выход под EMA20"""
    risk=e-stop; n=min(len(c),i+HOR); left=1.; got=0.; st=stop; k=0
    fee=lambda x:COST*(e+x)
    for j in range(i,n):
        if l[j]<=st:
            x=min(st,o[j]) if j>i else st
            return (got+left*(x-e-fee(x)))/risk,0
        if not(same and j==i):
            if mode=='t' and h[j]>=tg:
                x=max(tg,o[j]) if j>i else tg; return (x-e-fee(x))/risk,0
            if mode=='p':
                while k<3 and h[j]>=tg[k]:
                    x=max(tg[k],o[j]) if j>i else tg[k]; got+=(x-e-fee(x))/3; left-=1/3; k+=1; st=max(st,e)
                    if k==3: return got/risk,0
        if (mode=='e' or (mode=='p' and k>=2)) and j>i and c[j]<e20[j] and j+1<len(o):
            x=o[j+1]; return (got+left*(x-e-fee(x)))/risk,0
    x=c[n-1]; return (got+left*(x-e-fee(x)))/risk,int(n<i+HOR)
def main():
    tk=seasonal.prefilter(seasonal.all_us_stocks(),seasonal.Params())
    hs=seasonal.download(sorted(set(tk)|{'APP'}),3); print('тикеров',len(hs),flush=True)
    end=max(d.index[-1] for d in hs.values()); Y=end-pd.Timedelta(days=365); print('##',Y.date(),end.date())
    D={}; fun={}; T=[]; now=[]
    for t,df in hs.items():
        df=df.dropna(subset=['open','high','low','close','volume']); df=df[(df['open']>0)&(df['low']>0)]
        if len(df)<120: continue
        o,h,l,c,v=(df[k].to_numpy(float) for k in('open','high','low','close','volume')); ix=df.index
        pc=np.r_[c[0],c[:-1]]; tr=np.maximum(h,pc)-np.minimum(l,pc)
        atr=pd.Series(tr).rolling(14).mean().to_numpy(); S=pd.Series(c)
        e10,e20,e50,e200=(S.ewm(span=s,adjust=False).mean().to_numpy() for s in(10,20,50,200))
        dv=pd.Series(c*v).rolling(20).median().to_numpy(); hi252=pd.Series(h).rolling(252,min_periods=60).max().to_numpy()
        D[t]=(o,h,l,c,atr,e20,dv,int(np.searchsorted(ix,Y)))
        code=pd.factorize(ix.to_period('W-FRI'))[0]; a=np.r_[0,np.nonzero(np.diff(code))[0]+1]; b=np.r_[a[1:],len(c)]
        w=np.array([(o[x],h[x:y].max(),l[x:y].min(),c[y-1],v[x:y].sum()) for x,y in zip(a,b)])
        wpc=np.r_[w[0,3],w[:-1,3]]; wtr=np.maximum(w[:,1],wpc)-np.minimum(w[:,2],wpc)
        wa=pd.Series(wtr).rolling(10).mean().shift(1).to_numpy(); wv=pd.Series(w[:,4]).rolling(10).mean().shift(1).to_numpy()
        Rg=w[:,1]-w[:,2]; bd=(w[:,3]-w[:,0])/np.maximum(Rg,1e-9); top=(w[:,3]-w[:,2])/np.maximum(Rg,1e-9)
        with np.errstate(all='ignore'):
            ra,rv=Rg/wa,w[:,4]/wv; soft=(ra>=2)&(bd>=.6)&(top>=.7)&(rv>=1.5); strict=(ra>=2.5)&(bd>=.7)&(top>=.75)&(rv>=2)
        if t=='APP':
            for j in range(len(w)-9,len(w)): print('##APP',ix[a[j]].date(),[round(float(x),2) for x in w[j,:4]],'ATR×',round(float(ra[j]),2),'тело',round(float(bd[j]),2),'верх',round(float(top[j]),2),'объём×',round(float(rv[j]),2))
            print('##APP день',round(c[-1],2),'EMA10/20/50/200',[round(float(x[-1]),2) for x in(e10,e20,e50,e200)],'ATR',round(atr[-1],2))
        for j in np.nonzero(soft)[0]:
            p0=b[j]-1; s0=a[j]; sx=bool(strict[j])
            if s0<60 or c[p0]<3 or not dv[p0]>=1e7 or ix[p0]<Y-pd.Timedelta(days=60): continue
            def F(k):
                for q in(['soft','strict'] if sx else ['soft']): fun.setdefault(q,{}); fun[q][k]=fun[q].get(k,0)+1
            F('1 импульс'); mid=(w[j,0]+w[j,3])/2; lo=w[j,2]; hh=w[j,1]; am=p0; d=None; st='ждём пробой'
            for q in range(p0+1,min(len(c),p0+41)):
                if l[q]<mid: st='сломан'; break
                if c[q]>hh:
                    if q-p0>=10 and q-am>=5: d=q; break
                    hh=h[p0:q+1].max(); am=q
            else:
                if len(c)>p0+41: st='нет пробоя'
            if atr[d if d else len(c)-1]<.01*c[d if d else len(c)-1]: F('2 застыла (поглощение)'); continue
            gap=bool(((o[s0:p0+1]/pc[s0:p0+1]-1)>=.08).any()); dd=c[s0-1]/hi252[s0-1]-1; pct=w[j,3]/lo-1
            info=dict(t=t,w=str(ix[p0].date()),sx=int(sx),pct=round(pct,3),gap=int(gap),dd=round(float(dd),3),up=int(c[p0]>e200[p0]))
            if ix[-1]-ix[p0]<=pd.Timedelta(days=130) and st not in('сломан','нет пробоя'):
                z=dict(info,stage='пробой' if d else st,px=round(c[-1],2),lvl=round(hh,2),e10=round(e10[-1],2),e20=round(e20[-1],2),e50=round(e50[-1],2),lo=round(lo,2),wc=round(w[j,3],2),mid=round(mid,2),atr=round(atr[-1],2),dv=round(dv[-1]/1e6),bd=str(ix[d].date()) if d else None)
                if d: z['mx']=round(h[d:].max(),2); z['fail']=int((c[d:]<l[p0+1:d].min()).any())
                now.append(z)
            if d is None: F('2 '+st); continue
            F('2 пробой'); L=hh; CL=l[p0+1:d].min()
            def add(name,i,e,stop,same=False):
                if ix[i]<Y or i>len(c)-6: return
                risk=e-stop
                if risk<=.005*e: return
                mA=e+(w[j,3]-lo); mB=e+(L-lo); mC=e*(1+pct); tg=sorted((mA,mB,mC))
                r=dict(info,n=name,d=str(ix[i].date()),e=round(e,3),rk=round(risk/e,4),ra=round(risk/atr[i-1],3))
                for k,x in(('A',mA),('B',mB),('C',mC)):
                    q,op=sim(o,h,l,c,e20,i,e,stop,x,'t',same); r[k]=round(q,3); r['o'+k]=op; r['m'+k]=round((x-e)/risk,2); r['h'+k]=int((h[i+same:i+HOR]>=x).any())
                for k,x,m in(('P',tg,'p'),('E',0,'e'),('2',e+2*risk,'t')): q,op=sim(o,h,l,c,e20,i,e,stop,x,m,same); r[k]=round(q,3); r['o'+k]=op
                T.append(r); F('4 вход '+name)
            if d+1<len(c): add('1 пробой',d+1,o[d+1],L-1.5*atr[d])
            for name in('2 EMA','3 полка'):
                tc=None
                for q in range(d+1,min(len(c)-1,d+61)):
                    if c[q]<(e50[q] if name=='2 EMA' else CL): break
                    if tc is None and q<=d+40 and ((l[q]<=e10[q] and e20[q]>e20[q-3]) if name=='2 EMA' else l[q]<=L+.25*atr[q]): tc=q
                    if tc is not None:
                        if q-tc>10: break
                        if c[q]>h[q-1] and (name=='2 EMA' or c[q]>L):
                            m=l[tc:q+1].min(); stop=m-.25*atr[q] if name=='2 EMA' else min(m,L-.75*atr[q])-.25*atr[q]
                            if o[q+1]>stop: add(name,q+1,o[q+1],stop)
                            break
            for q in range(d+1,min(len(c)-1,d+41)):
                if l[q]<=L: e=min(L,o[q]); add('4 лимит',q,e,e-1.25*atr[q-1],True); break
    print('##'+json.dumps(fun,ensure_ascii=False))
    rng=np.random.default_rng(1); names=[t for t in D if len(D[t][3])-D[t][7]>30]
    for r in T:                      # контроль: случайная акция, случайный день того же года, те же стоп (ATR) и цели (R)
        z=[];tries=0
        while len(z)<10 and tries<300:
            tries+=1; o,h,l,c,at,e2,dv,y=D[names[rng.integers(len(names))]]; y=max(y,30); 
            if y>=len(c)-6: continue
            i=int(rng.integers(y,len(c)-6))
            if c[i-1]<3 or not dv[i-1]>=1e7: continue
            e=o[i]; k=r['ra']*at[i-1]
            if not .005*e<k<e: continue
            f=lambda m,md:sim(o,h,l,c,e2,i,e,e-k,m,md)[0]; g=[e+r['m'+q]*k for q in 'ABC']
            z.append([f(g[0],'t'),f(g[1],'t'),f(g[2],'t'),f(sorted(g),'p'),f(0,'e'),f(e+2*k,'t')])
        r['ctl']=[round(float(x),3) for x in np.mean(z,0)] if z else None
        print('@@'+json.dumps(r,ensure_ascii=False,separators=(',',':')))
    for z in now: print('%%'+json.dumps(z,ensure_ascii=False,separators=(',',':')))
main()
