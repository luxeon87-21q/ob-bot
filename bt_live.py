import json,math,subprocess,sys,time
import numpy as np,pandas as pd
import hammer as H, seasonal
K=1.28; H_MODE=False; RISK=500; FR=H.FRICTION; OUT={}
g=lambda *a:subprocess.run(['git',*a],capture_output=True,text=True).stdout
def bs(S,K,t,s): return float(H.bs_call(S,K,max(t,1e-6),s))
def adv(S,flies,slip=0.0):
    """flies: (exp, kl,km,kh, prices L M H) -> лучшая бабочка для входа"""
    best=None
    for f in flies:
        L,M,Hh=f['p']; mid=(L+Hh-2*M)*(K if H_MODE else 1); w=f['km']-f['kl']; cap=w/4
        if mid<=0.01 or 2*M/(L+Hh)<.5 or math.floor(mid*100+1e-6)/100>cap+1e-9: continue
        rr=(w-mid)/mid
        k=(rr<=15,rr)
        if best is None or k>best[0]: best=(k,dict(f,mid=mid,cap=cap,w=w,fill=max(mid,min(cap,mid*(1+slip))),upto=max(mid,min(cap,mid*1.1))))
    return best and best[1]
def iv_of(px,S,K,t):
    lo,hi=.03,4.
    if px<=bs(S,K,t,lo): return None
    for _ in range(60):
        m=(lo+hi)/2
        if bs(S,K,t,m)<px: lo=m
        else: hi=m
    return (lo+hi)/2
# ============ A. реальные сигналы
def real():
    import yfinance as yf
    sig={}
    for s in g('log','--reverse','--format=%H','--','cache/hammer.json').split():
        d=json.loads(g('show',s+':cache/hammer.json'))
        for r in d['rows']: sig[(d['week'],r['ticker'])]=(d['made'],r)
    out=[]
    for (wk,t),(made,r) in sorted(sig.items()):
        try:
            h=yf.Ticker(t).history(start=(pd.Timestamp(wk)-pd.Timedelta(days=5)).strftime('%Y-%m-%d'),interval='1h',auto_adjust=False,prepost=False)
            h.index=h.index.tz_convert('America/New_York')
            d=yf.Ticker(t).history(start=(pd.Timestamp(wk)-pd.Timedelta(days=60)).strftime('%Y-%m-%d'),interval='1d',auto_adjust=False)
            d.index=d.index.tz_localize(None).normalize()
            m=pd.Timestamp(made).tz_convert('America/New_York')
            # цена акции на момент котировок
            before=h[h.index<=m]; S0=float(before['Close'].iloc[-1]) if m.weekday()>=5 else float(before['Open'].iloc[-1]+ (before['Close'].iloc[-1]-before['Open'].iloc[-1])*min(1,(m-before.index[-1]).seconds/3600))
            t0=m if m.weekday()<5 else before.index[-1]+pd.Timedelta(minutes=30)
            fl=[]
            for f in r['flies']:
                e=pd.Timestamp(f['exp']+' 16:00',tz='America/New_York'); T=lambda ts,e=e:(e-ts).total_seconds()/86400/365
                ivs=[]
                for x in f['legs']:
                    px=((x['bid'] or 0)+x['ask'])/2 if x['ask'] else x['last']
                    ivs.append(iv_of(px,S0,x['k'],T(t0)) or (x['iv'] or 30)/100)
                fl.append(dict(exp=f['exp'],kl=f['kl'],km=f['km'],kh=f['kh'],iv=ivs,T=T,okq=f['ok']))
            def at(S,ts): return [dict(f,p=[bs(S,k,f['T'](ts),v) for k,v in zip((f['kl'],f['km'],f['kh']),f['iv'])]) for f in fl]
            fri=h[h.index.normalize()<=pd.Timestamp(wk,tz='America/New_York')]
            pts=[('pre',fri.index[-1],float(fri['Close'].iloc[-1]),float(fri['Low'].iloc[-1]))]
            days=sorted({x.date() for x in h.index if x.date()>pd.Timestamp(wk).date()})
            nxt=[x for x in days if (x-pd.Timestamp(wk).date()).days<=6][: ]
            allw=[x for x in days if (x-pd.Timestamp(wk).date()).days<=7]
            last=max(allw) if allw else None
            for dd in nxt:
                if dd==last and len(allw)>1 and dd.weekday()>=3 and (dd.weekday()==4): continue
                hh=h[[x.date()==dd for x in h.index]]
                for ts,b in hh.iterrows():
                    if ts.hour==9: ts2=ts+pd.Timedelta(minutes=50); S=float(b['Close'])
                    else: ts2=ts+pd.Timedelta(minutes=50); S=float(b['Close'])
                    pts.append(('live',ts2,S,float(b['Low'])))
            res=dict(week=wk,t=t,S0=S0)
            def settle(f,S,ts,n=None):
                e=pd.Timestamp(f['exp']); done=d.index[-1]>=e
                se=float(d['Close'][d.index<=e].iloc[-1])
                q=dict(at=str(ts)[:16],S=round(S,2),exp=f['exp'],k=[f['kl'],f['km'],f['kh']],mid=round(f['mid'],3),cap=f['cap'],Se=round(se,2),done=bool(done))
                if done: pay=H.payoff(se,f['kl'],f['km'],f['kh'])
                else:
                    ch=yf.Ticker(t).option_chain(f['exp']).calls; L=[]
                    for k in q['k']:
                        z=ch[(ch['strike']-k).abs()<1e-6].iloc[0]; L.append(((z['bid'] or 0),z['ask']))
                    pay=sum((a+b)/2*m for (a,b),m in zip(L,(1,-2,1))); q['quotes']=[(float(a),float(b)) for a,b in L]
                q['pay']=round(pay,3)
                for nm,fill in (('mid',f['mid']),('up',min(max(f['cap'],f['mid']),f['mid']*1.1))):
                    fee=FR+(FR if pay>0 and done else 0); nq=int(RISK/(100*min(max(f['cap'],f['mid']),f['mid']*1.1))+1e-6)
                    q[nm]=dict(fill=round(fill,3),pct=round((pay-fee-fill)/fill*100,1),n=nq,usd=round((pay-fee-fill)*100*nq))
                return q
            # вход 1: пятница до закрытия, иначе неделя; вход 2: только со следующей недели
            for name,use in (('fri',pts),('mon',pts[1:])):
                got=None; why='дорого'
                for kind,ts,S,lo in use:
                    if kind=='live' and (lo<r['low'] or S<r['low']): why='сломан'; break
                    if S>=r['target']: continue
                    f=adv(S,at(S,ts))
                    if f: got=settle(f,S,ts); break
                res[name]=got or why
            # старая схема: первая ok-бабочка по пятнице без потолка
            of=[x for x,y in zip(at(pts[0][2],pts[0][1]),fl) if y['okq']][0]; of['mid']=of['p'][0]+of['p'][2]-2*of['p'][1]; of['cap']=of['mid']*1.1
            res['old']=settle(of,pts[0][2],pts[0][1])
            # проверка модели: HV×1.1 против рынка
            c=d['Close'][d.index<=pd.Timestamp(wk)].to_numpy(); hv=np.std(np.diff(np.log(c[-21:])),ddof=1)*252**.5
            res['hv11']=round(max(hv*1.1,.15),3); res['iv']=[round(x,3) for x in fl[0]['iv']]
            mm=[bs(pts[0][2],k,fl[0]['T'](pts[0][1]),res['hv11']) for k in (fl[0]['kl'],fl[0]['km'],fl[0]['kh'])]
            res['model_vs_mkt']=[round(mm[0]+mm[2]-2*mm[1],3),round(at(pts[0][2],pts[0][1])[0]['p'][0]+at(pts[0][2],pts[0][1])[0]['p'][2]-2*at(pts[0][2],pts[0][1])[0]['p'][1],3)]
            out.append(res)
        except Exception as e:
            import traceback; traceback.print_exc(); out.append(dict(week=wk,t=t,err=str(e)))
    return out
# ============ B. история
def hist():
    global H_MODE; H_MODE=True
    oi=json.load(open('cache/options.json')); tk=sorted({t for t,v in oi.items() if (v or {}).get('oi',0)>=50000}|set(H.ETFS))
    hs=seasonal.download(tk,21); print('тикеров',len(hs)); rows=[]
    for t,df in hs.items():
        df=df.dropna(subset=['open','high','low','close']); df=df[(df['open']>0)&(df['low']>0)]
        if len(df)<300: continue
        w=H.weekly(df); F=H.flags(w)['signal']
        O,Hi,Lo,C=(df[k].to_numpy(float) for k in('open','high','low','close')); ix=df.index
        for j in np.nonzero(F)[0]:
            if j+5>=len(w): continue
            Hh,L,Cc=(float(w[k].iloc[j]) for k in('high','low','close')); T=2*Hh-L; d0=w['day'].iloc[j]; p0=ix.get_loc(d0)
            lr=np.diff(np.log(C[max(0,p0-20):p0+1]))
            if len(lr)<15: continue
            hv=float(np.std(lr,ddof=1)*252**.5); rec=dict(t=t,d=str(d0.date()))
            exps=[(w['day'].iloc[j+n]) for n in (4,5)]
            for im in (1.0,1.1,1.3):
                sg=max(hv*im,.15); base=[H.fly(Cc,T,(e-d0).days/365,sg) for e in exps]
                if any(b is None for b in base): continue
                def at(S,day,frac):
                    o=[]
                    for e,b in zip(exps,base):
                        tt=((e-day).days+frac)/365; o.append(dict(e=e,kl=b['kl'],km=b['km'],kh=b['kh'],p=[bs(S,k,tt,sg) for k in(b['kl'],b['km'],b['kh'])]))
                    return o
                pts=[(Cc,d0,0,False)]; p=p0+1
                nx=[q for q in range(p0+1,min(len(ix),p0+6)) if (ix[q]-w.index[j]).days<=6]
                nx=nx[:-1] if False else nx
                br=False
                for q in nx:
                    pts.append((O[q],ix[q],.25,br or O[q]<L)); br=br or Lo[q]<L; pts.append((C[q],ix[q],0.,br))
                def pnl(f,slip):
                    pe=ix.get_loc(f['e']); pay=H.payoff(C[pe],f['kl'],f['km'],f['kh']); fill=min(max(f['cap'],f['mid']),f['mid']*(1+slip))
                    n=int(RISK/(100*min(max(f['cap'],f['mid']),f['mid']*1.1))+1e-6); net=pay-(FR if pay>0 else 0)-FR-fill
                    return [round(net/(fill+FR)*100,1),n,round(net*100*n,1),str(f['e'].date()),round(fill,3)]
                for nm,use in (('fri',pts),('mon',pts[1:])):
                    for S,day,fr,bk in use:
                        if bk: rec[f'{nm}{im}']='broken'; break
                        if S>=T: continue
                        f=adv(S,at(S,day,fr))
                        if f: rec[f'{nm}{im}']=dict(m=pnl(f,0),u=pnl(f,.1),wait=(day-d0).days); break
                    else: rec[f'{nm}{im}']='dear'
                o=[x for x in at(Cc,d0,0) if 2*x['p'][1]/(x['p'][0]+x['p'][2])>=.5]
                if o:
                    o=o[0]; o['mid']=(o['p'][0]+o['p'][2]-2*o['p'][1])*K; o['cap']=o['mid']*1.1
                    if o['mid']>.01: rec[f'old{im}']=dict(m=pnl(o,0),u=pnl(o,.1))
            rows.append(rec)
    return rows
mode=sys.argv[1]
for r in (real() if mode=='real' else hist()): print('@@'+json.dumps(r,default=str,ensure_ascii=False,separators=(',',':')))
