import yfinance as yf, pandas as pd, numpy as np, itertools
def get(t):
    d=yf.download(t,start='2004-01-01',progress=False,auto_adjust=True)
    d.columns=[c[0] for c in d.columns]; return d
tw=get('^TWII')
def signals(d):
    c=d.Close; hi20=d.High.rolling(20).max(); lo20=d.Low.rolling(20).min()
    pos20=(c-lo20)/(hi20-lo20); run5=c/c.shift(5)-1
    ema=c.ewm(span=20,adjust=False).mean(); dist=c/ema-1
    z=(dist-dist.shift(1).rolling(60).mean())/dist.shift(1).rolling(60).std()
    return {'S1_pos20+run5':(pos20>=.95)&(run5>=.03),'S2_dist20>=4%':dist>=.04,
            'S3_S1|S2':((pos20>=.95)&(run5>=.03))|(dist>=.04),'S4_biasz>=1.5':z>=1.5,
            'S5_S2&z>=1.5':(dist>=.04)&(z>=1.5)}
def bt(px,sig,k,T=40,wrong=0.02):
    px=px.dropna(); sig=sig.reindex(px.index).fillna(False)
    i=0; eps=[]; n=len(px); C,H,O=px.Close.values,px.High.values,px.Open.values; L=np.maximum(px.Low.values,0.88*px.Close.shift(1).bfill().values)
    while i<n:
        if sig.iloc[i] and i+1<n:
            sp=C[i]; sh=H[i]; lvl=sp*(1-k); j=i+1; bp=None
            while j<n and j<=i+T:
                if L[j]<=lvl: bp=max(min(O[j],lvl),0.9*C[j-1]); why='dip'; break
                if C[j]>sh*(1+wrong): bp=C[j]; why='wrong'; break
                j+=1
            if bp is None: j=min(j,n-1); bp=C[j]; why='timeout'
            eps.append((px.index[i].date(),sp,bp,sp/bp-1-0.0045,why)); i=j+1  # 0.1425%x2*? + 0.1% ETF tax approx
        else: i+=1
    return eps
rows=[]
for etf in ['0050.TW','0056.TW','00891.TW']:
    px=get(etf)
    for src,sd in [('TWII',tw),('self',px)]:
        S=signals(sd)
        for name,k in itertools.product(S,[.03,.05,.08]):
            e=bt(px,S[name],k)
            if not e: continue
            g=np.array([x[3] for x in e])
            why=pd.Series([x[4] for x in e]).value_counts().to_dict()
            yrs=(px.index[-1]-px.index[0]).days/365
            rows.append(dict(etf=etf,src=src,sig=name,k=k,n=len(e),per_yr=round(len(e)/yrs,1),
              win=round((g>0).mean(),2),mean_gain=round(g.mean()*100,2),
              swing_mult=round(np.prod(1+g),2),dip=why.get('dip',0),wrong=why.get('wrong',0),to=why.get('timeout',0)))
r=pd.DataFrame(rows); pd.set_option('display.width',250); pd.set_option('display.max_rows',300)
print(r.sort_values(['etf','swing_mult'],ascending=[True,False]).groupby('etf').head(8).to_string(index=False))
print('\n--- worst per etf'); print(r.sort_values('swing_mult').groupby('etf').head(3).to_string(index=False))
r.to_csv('/private/tmp/claude-501/-Users-lulala-Documents-coding-My-TW-Coverage/b62b692c-3c0a-471d-859c-3859afe8feb0/scratchpad/harvest_bt.csv',index=False)
# episodes near 2026-10
S=signals(tw); print('\nTWII signals 2026-09..10:'); 
for nm,s in S.items(): print(nm,[d.date().isoformat() for d in s[(s)&(s.index>='2026-09-01')&(s.index<='2026-10-31')].index])
