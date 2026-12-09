"""Market Brain V2: chronological research, never creates orders.
Use a CSV of contiguous CLOSED candles (t,o,h,l,c; t in UTC ms) for long tests.
No funding history is assumed. Stress fees/slippage are scenarios, not funding.
"""
import argparse
import csv
import json
import math
from statistics import median

from market_brain import candidates, simulate, summary, EXITS

MODELS = ('breakout','sweep','trend_pullback','fvg_retest')
REGIMES = ('trend_up','trend_down','range')
MIN_TRAIN = 30
MIN_TEST = 20

def regime(history):
    closes=[b[4] for b in history[-21:]]
    if len(closes)<21: return 'range'
    travel=sum(abs(b-a) for a,b in zip(closes,closes[1:]))
    move=closes[-1]-closes[0]
    if not travel or abs(move)/travel < .35: return 'range'
    return 'trend_up' if move>0 else 'trend_down'

def fvg_retest(history, vol):
    """Only gaps formed BEFORE the signal bar, untouched until this retest."""
    if len(history)<8 or vol<=0: return 0
    _,o,h,l,c=history[-1]
    found=set()
    for i in range(max(2,len(history)-9),len(history)-1):
        left,mid,right=history[i-2:i+1]
        later=history[i+1:-1]
        if abs(mid[4]-mid[1])<.8*vol: continue
        if right[3]>left[2] and mid[4]>mid[1]:
            lo,hi=left[2],right[3]
            if hi-lo>=.15*vol and all(b[3]>hi for b in later) and lo<=l<=hi and c>hi and c>o:
                found.add(1)
        if right[2]<left[3] and mid[4]<mid[1]:
            lo,hi=right[2],left[3]
            if hi-lo>=.15*vol and all(b[2]<lo for b in later) and lo<=h<=hi and c<lo and c<o:
                found.add(-1)
    return next(iter(found)) if len(found)==1 else 0

def observations(bars, start, end, hold, min_stop_bps):
    """Each cohort uses disjoint evaluation windows; no cross-boundary exits."""
    allowed={}
    for i in range(max(20,start),end-hold):
        hist=bars[max(0,i-20):i+1]
        setups,vol=candidates(hist)
        fvg=fvg_retest(hist,vol)
        if fvg: setups['fvg_retest']=fvg
        reg=regime(hist)
        future=bars[i+1:i+1+hold]
        distance=max(vol*1.5,bars[i][4]*min_stop_bps/10000)
        if not 0<distance<=future[0][1]*.1: continue
        for model,side in setups.items():
            key=(model,side,reg)
            if i<allowed.get(key,0): continue
            allowed[key]=i+hold+1
            yield key,future,distance

def score(bars,start,end,hold,min_stop_bps,fee,slip):
    normal={}
    stress={}
    for (model,side,reg),future,dist in observations(bars,start,end,hold,min_stop_bps):
        for exit_name,exits in EXITS.items():
            key=f'{model}:{"LONG" if side==1 else "SHORT"}:{reg}:{exit_name}'
            normal.setdefault(key,[]).append(simulate(future,side,dist,exits,fee,slip))
            stress.setdefault(key,[]).append(simulate(future,side,dist,exits,fee*1.5,slip*2+2))
    return {key:{'normal':summary(rs),'stress':summary(stress[key])} for key,rs in normal.items()}

def eligible(row, minimum):
    if not row: return False
    return all(s['n']>=minimum and s['net_r']>0 and
               (s['pf'] is None or s['pf']>=1.2) for s in row.values())

def evaluate(bars,fee=.0006,slip=3,hold=12,min_stop_bps=50):
    if not (0<=fee<.005 and 0<=slip<40 and hold>=1 and 0<min_stop_bps<1000):
        raise ValueError('invalid assumptions')
    cut=int(len(bars)*.7)
    train=score(bars,20,cut,hold,min_stop_bps,fee,slip)
    # Training-only selection. Never pick a winner using the test partition.
    selected=sorted((k for k,v in train.items() if eligible(v,MIN_TRAIN)),
                    key=lambda k:(-train[k]['stress']['avg_r'],k))[:3]
    test=score(bars,cut,len(bars),hold,min_stop_bps,fee,slip)
    return {'bars':len(bars),'split_ms':bars[cut][0] if bars else None,
            'train_cohorts':len(train),'test_cohorts':len(test),
            'train':train,'test':test,'selected_train_only':selected,
            'validation_candidates':[k for k in selected if eligible(test.get(k),MIN_TEST)],
            'status':'RESEARCH_ONLY_NO_AUTO_ENABLE','funding':'NOT_MODELED',
            'stress_fee_side':fee*1.5,'stress_slippage_bps_side':slip*2+2}

def read_csv(path,period_ms):
    if period_ms<=0: raise ValueError('period must be positive')
    bars=[]
    with open(path,newline='',encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            t=int(row['t']); o,h,l,c=(float(row[k]) for k in ('o','h','l','c'))
            if not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
                raise ValueError('bad OHLC')
            if bars and t-bars[-1][0]!=period_ms: raise ValueError('gap or duplicate')
            bars.append((t,o,h,l,c))
    if len(bars)<21: raise ValueError('insufficient bars')
    return bars

def self_test():
    assert regime([(i,100+i,101+i,99+i,100+i) for i in range(21)])=='trend_up'
    assert regime([(i,100+i%2,102,99,100+i%2) for i in range(21)])=='range'
    h=[(0,100,101,99,100)]*5+[(5,100,101,99,100),(6,101,106,101,105),(7,104,106,103,105),(8,105,107,102,106)]
    assert fvg_retest(h,2)==1
    assert fvg_retest(h[:-1]+[(8,105,107,100,106)],2)==0
    assert not eligible({'normal':summary([1]*29),'stress':summary([1]*29)},30)
    bars=[(i*300000,100+i*.1,100.3+i*.1,99.9+i*.1,100.2+i*.1) for i in range(200)]
    for _,future,_ in observations(bars,20,100,6,50):
        assert future[-1][0]<bars[100][0]
    for _,future,_ in observations(bars,100,200,6,50):
        assert future[0][0]>bars[100][0]
    report=evaluate(bars,hold=6)
    assert set(report['validation_candidates'])<=set(report['selected_train_only'])
    print('Market Brain V2 self-test passed')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--csv')
    p.add_argument('--period-ms',type=int,default=300000)
    p.add_argument('--hold',type=int,default=12)
    p.add_argument('--fee',type=float,default=.0006)
    p.add_argument('--slip',type=float,default=3)
    p.add_argument('--min-stop-bps',type=float,default=50)
    args=p.parse_args()
    if args.csv:
        print(json.dumps(evaluate(read_csv(args.csv,args.period_ms),args.fee,args.slip,args.hold,args.min_stop_bps),indent=2))
    else:
        self_test()
