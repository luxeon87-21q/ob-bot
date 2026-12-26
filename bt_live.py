import yfinance as yf
for t in('APPX','APP'):
    k=yf.Ticker(t); print('@@',t,k.options)
    for e in k.options[:7]:
        ch=k.option_chain(e); u=ch.underlying or {}; S=u.get('regularMarketPrice')
        print('@@ E',t,e,S)
        if t=='APP' and not('2027-01-15'<=e<='2027-02-20'): continue
        for r in ch.calls.itertuples():
            if S and .9*S<=r.strike<=(2.6 if t=='APPX' else 1.5)*S: print('@@ C',t,e,r.strike,r.bid,r.ask,r.lastPrice,str(r.lastTradeDate)[:10],r.volume,r.openInterest,round(r.impliedVolatility,3))
