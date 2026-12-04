import sys
src=open('scripts/research/harvest_signal_backtest.py').read().split('rows=[]')[0]; exec(src)
def bt2(px,sig,dd,T,wrong=None):
    px=px.dropna(); sig=sig.reindex(px.index).fillna(False); C=px.Close.values; n=len(C)
    i=0; out=[]
    while i<n:
        if sig.iloc[i] and i+1<n:
            sp=C[i]; peak=sp; j=i+1; bp=None
            while j<n and j<=i+T:
                peak=max(peak,C[j])
                if C[j]<=peak*(1-dd): bp=C[j]; why='dd'; break
                if wrong and C[j]>sp*(1+wrong): bp=C[j]; why='wrong'; break
                j+=1
            if bp is None: j=min(j,n-1); bp=C[j]; why='to'
            out.append((sp/bp-1-0.0045,why)); i=j+1
        else: i+=1
    return out
rows=[]
for etf in ['0050.TW','0056.TW','00891.TW']:
    px=get(etf); S=signals(tw); c=tw.Close; d200=c/c.rolling(200).mean()-1
    for fname,f in [('none',d200>-9),('d200>=15%',d200>=.15),('d200>=25%',d200>=.25)]:
        for sname in ['S2_dist20>=4%','S5_S2&z>=1.5']:
            for dd,T,w in [(.05,60,None),(.08,120,None),(.10,250,None),(.08,120,.05)]:
                e=bt2(px,S[sname]&f,dd,T,w)
                if len(e)<3: continue
                g=np.array([x[0] for x in e])
                rows.append(dict(etf=etf,filt=fname,sig=sname,dd=dd,T=T,wrong=w,n=len(e),win=round((g>0).mean(),2),mult=round(np.prod(1+g),2)))
r=pd.DataFrame(rows); pd.set_option('display.width',200)
print(r.sort_values('mult',ascending=False).head(15).to_string(index=False))
print('\nshare of configs >1.0:', round((r.mult>1).mean(),2), 'of', len(r))
print(r.groupby(['etf','filt']).mult.median().unstack())
for s in ['S5_S2&z>=1.5']:
    ss=S[s]&(d200>=.25); print('\nd200>=25% S5 dates:',[x.date().isoformat() for x in ss[ss].index][-12:])
