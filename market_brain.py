"""Market Brain V1: offline candle research only, no exchange or order API.
All candidates use closed bars, next-bar open and a common non-overlap window.
Results are hypothetical, exclude funding and are not executed PAPER fills.
"""
import math
from statistics import median
from paper_ops import load_history, save_history, self_test as ops_self_test

MODELS = ('breakout', 'sweep', 'trend_pullback')
EXITS = {'single_2R': ((2.0, 1.0),),
         'partial_1_2_3R': ((1.0, .33), (2.0, .33), (3.0, .34))}
_last_report = {}
RESEARCH_MAX_BARS = 4096
_research_history = {}

def merge_research_bars(previous, fresh, period_ms, limit=RESEARCH_MAX_BARS):
    """Keep only a bounded contiguous closed-bar history; reset on revisions/gaps."""
    if not previous:
        return fresh[-limit:], 'initial'
    old = {b[0]: b for b in previous}
    if any(b[0] in old and old[b[0]] != b for b in fresh):
        return fresh[-limit:], 'revision_reset'
    if fresh[0][0] > previous[-1][0] + period_ms or fresh[-1][0] < previous[-1][0]:
        return fresh[-limit:], 'gap_or_backward_reset'
    old.update((b[0], b) for b in fresh)
    merged = [old[t] for t in sorted(old)][-limit:]
    if any(b[0]-a[0] != period_ms for a,b in zip(merged,merged[1:])):
        return fresh[-limit:], 'gap_reset'
    return merged, 'extended' if merged[-1][0] > previous[-1][0] else 'unchanged'

def test_research_cache():
    bars = [(i*60_000,100,101,99,100) for i in range(120)]
    assert merge_research_bars([],bars[:60],60_000)[1]=='initial'
    assert merge_research_bars(bars[:60],bars[30:90],60_000)==(bars[:90],'extended')
    assert merge_research_bars(bars[:60],bars[60:90],60_000)==(bars[:90],'extended')
    assert merge_research_bars(bars[:60],bars[30:60],60_000)==(bars[:60],'unchanged')
    assert merge_research_bars(bars[:60],bars[61:90],60_000)==(bars[61:90],'gap_or_backward_reset')
    revised = [(bars[59][0],100,102,99,100)]+bars[60:90]
    assert merge_research_bars(bars[:60],revised,60_000)==(revised,'revision_reset')
    assert merge_research_bars(bars[:60],bars[30:90],60_000,limit=40)==(bars[50:90],'extended')
    assert merge_research_bars(bars[:90],bars[:60],60_000)==(bars[:60],'gap_or_backward_reset')


def bars_from(rows, period_ms, now_ms):
    """Accept existing bot OHLCV dicts or (timestamp, O,H,L,C) tuples."""
    bars = []
    for row in rows:
        if isinstance(row, dict):
            row = [row[k] for k in ('t','o','h','l','c')]
        t = int(row[0])
        o,h,l,c = map(float, row[1:5])
        if not all(math.isfinite(x) and x > 0 for x in (o,h,l,c)) or not (l <= min(o,c) <= max(o,c) <= h):
            raise ValueError('invalid OHLC')
        if t + period_ms <= now_ms:
            bars.append((t,o,h,l,c))
    if any(bars[i][0]-bars[i-1][0] != period_ms for i in range(1,len(bars))):
        raise ValueError('non-contiguous candles')
    if not bars or not 0 <= now_ms-bars[-1][0]-period_ms <= 2*period_ms:
        raise ValueError('stale candles')
    return bars

def candidates(history):
    """Independent observable rules; no future bars or external signal claims."""
    if len(history) < 21:
        return {}, 0.0
    prev = history[-21:-1]
    _,o,h,l,c = history[-1]
    upper = max(b[2] for b in prev[-12:])
    lower = min(b[3] for b in prev[-12:])
    closes = [b[4] for b in prev]
    fast = sum(closes[-5:])/5
    slow = sum(closes)/len(closes)
    vol = median(max(b[2]-b[3], abs(b[2]-a[4]), abs(b[3]-a[4]))
                 for a,b in zip(history[-21:-1],history[-20:]))
    found = {}
    if c > upper and fast > slow: found['breakout'] = 1
    elif c < lower and fast < slow: found['breakout'] = -1
    if l < lower < c and c > o and not h > upper: found['sweep'] = 1
    elif h > upper > c and c < o and not l < lower: found['sweep'] = -1
    if fast > slow and l <= fast < c and c > o: found['trend_pullback'] = 1
    elif fast < slow and h >= fast > c and c < o: found['trend_pullback'] = -1
    return found, vol

def simulate(future, side, distance, exits, fee, slippage_bps):
    """Entry next open, fixed stop, no stop moves, adverse gap/stop priority.
    Fees and adverse execution slippage applied to each filled fraction.
    Net R denominator includes estimated ordinary stop execution costs.
    """
    slip = slippage_bps/10000
    entry = future[0][1]*(1+side*slip)
    stop = entry-side*distance
    if stop <= 0 or entry-side*distance*3 <= 0 and side == -1:
        raise ValueError('invalid stop')
    def net(raw_exit, fraction):
        executed = raw_exit*(1-side*slip)
        return fraction*(side*(executed-entry)-fee*(entry+executed))
    risk = -net(stop, 1)
    if risk <= 0: raise ValueError('invalid risk')
    remaining = 1.0
    pnl = 0.0
    next_target = 0
    for _,o,h,l,c in future:
        if (l <= stop if side == 1 else h >= stop):
            raw = min(o,stop) if side == 1 else max(o,stop)
            return (pnl+net(raw,remaining))/risk
        while next_target < len(exits):
            multiple, fraction = exits[next_target]
            target = entry+side*distance*multiple
            if target <= 0: raise ValueError('invalid target')
            if not (h >= target if side == 1 else l <= target): break
            pnl += net(target,fraction)
            remaining -= fraction
            next_target += 1
        if next_target == len(exits): return pnl/risk
    return (pnl+net(future[-1][4],remaining))/risk

def summary(rs):
    gain = sum(r for r in rs if r>0)
    loss = -sum(r for r in rs if r<0)
    equity = peak = dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak,equity)
        dd = max(dd,peak-equity)
    n = len(rs)
    return dict(n=n, net_r=round(equity,4), avg_r=round(equity/n,4) if n else None,
                pf=round(gain/loss,4) if loss else None,
                winrate=round(100*sum(r>0 for r in rs)/n,2) if n else None,
                drawdown_r=round(dd,4), sample='small' if n<50 else 'exploratory')

def replay(bars, fee=.0006, slippage_bps=3, hold=12, min_stop_bps=50):
    """Same entries and fixed evaluation horizon for paired exit comparisons.
    Independent strategy/side cohorts, not a combined portfolio.
    No open-ended trades, repeated overlapping windows or synthetic fills.
    """
    if not (0 <= fee < .01 and 0 <= slippage_bps < 100 and hold >= 1 and 0 < min_stop_bps < 1000):
        raise ValueError('invalid assumptions')
    results = {(m,s,e):[] for m in MODELS for s in (1,-1) for e in EXITS}
    allowed = {(m,s):0 for m in MODELS for s in (1,-1)}
    for i in range(20,len(bars)-hold):
        setups, vol = candidates(bars[:i+1])
        future = bars[i+1:i+1+hold]
        for model,side in setups.items():
            if i < allowed[model,side]: continue
            distance = max(vol*1.5, future[0][1]*min_stop_bps/10000)
            if distance > future[0][1]*.1: continue
            for key, exits in EXITS.items():
                results[model,side,key].append(simulate(future,side,distance,exits,fee,slippage_bps))
            allowed[model,side] = i+hold+1
    return {f'{m}:{"LONG" if s==1 else "SHORT"}:{e}':summary(rs)
            for (m,s,e),rs in results.items()}

def log_research(log, symbol, tf, rows, period_ms, now_ms, fee, slippage_bps, hold=12, min_stop_bps=50, db_path=None):
    """Optional audit only. Logs a rolling sample, never sends a trade or blocks existing entries."""
    try:
        if not _last_report.get('self_test_passed'):
            self_test()
            ops_self_test()
            from market_brain_v2 import self_test as v2_self_test
            v2_self_test()
            _last_report['self_test_passed'] = True
            log.info('MARKET_BRAIN_SELF_TEST PASSED V1 V2')
        bars = bars_from(rows,period_ms,now_ms)
        key = (symbol,tf)
        previous = _research_history.get(key)
        storage = 'PROCESS_MEMORY'
        if previous is None and db_path and db_path != ':memory:':
            try:
                previous = load_history(db_path, symbol, tf)
                if previous:
                    # Check restored timestamps, OHLC and size before merging.
                    previous = bars_from(previous[-RESEARCH_MAX_BARS:], period_ms, previous[-1][0]+period_ms)
            except Exception as exc:
                previous = []
                log.warning('RESEARCH_HISTORY_LOAD_FAILED symbol=%s tf=%s error=%s', symbol, tf, type(exc).__name__)
        history, cache_state = merge_research_bars(previous or [], bars, period_ms)
        _research_history[key] = history
        if db_path and db_path != ':memory:' and (_last_report.get(key) != bars[-1][0] or cache_state != 'unchanged'):
            try:
                save_history(db_path, symbol, tf, history)
                storage = 'SQLITE_LEDGER_MOUNT_UNVERIFIED'
            except Exception as exc:
                log.warning('RESEARCH_HISTORY_SAVE_FAILED symbol=%s tf=%s error=%s', symbol, tf, type(exc).__name__)
        if _last_report.get(key) == bars[-1][0] and cache_state == 'unchanged': return
        log.info('MARKET_BRAIN_HISTORY symbol=%s tf=%s fresh_bars=%s history_bars=%s from_ms=%s to_ms=%s state=%s storage=%s', symbol, tf, len(bars), len(history), history[0][0], history[-1][0], cache_state, storage)
        setups,_ = candidates(bars)
        result = replay(bars,fee,slippage_bps,hold,min_stop_bps)
        log.info('MARKET_BRAIN_V1 PAPER_REPLAY_ONLY symbol=%s tf=%s from_ms=%s to_ms=%s bars=%s candidates=%s fee_side=%s slippage_bps_side=%s hold=%s min_stop_bps=%s funding=NOT_MODELED results=%s',
                 symbol,tf,bars[0][0],bars[-1][0],len(bars),setups,fee,slippage_bps,hold,min_stop_bps,result)
        # Lazy import preserves standalone V1 self-tests and avoids import cycle.
        from market_brain_v2 import evaluate
        v2 = evaluate(history, fee, slippage_bps, hold, min_stop_bps)
        log.info('MARKET_BRAIN_V2 HOLDOUT_ONLY symbol=%s tf=%s bars=%s split_ms=%s train_cohorts=%s test_cohorts=%s selected=%s validation=%s funding=NOT_MODELED status=NO_AUTO_ENABLE',
                 symbol, tf, v2['bars'], v2['split_ms'], v2['train_cohorts'], v2['test_cohorts'],
                 v2['selected_train_only'], v2['validation_candidates'])
        from market_brain_v2 import paired_horizon_study
        horizons = (3,6,9,12) if tf == '5m' else tuple(sorted(set((max(1,hold//2),hold,hold*2))))
        v3 = paired_horizon_study(history, fee, slippage_bps, horizons, min_stop_bps, period_ms)
        log.info('MARKET_BRAIN_V3 PAIRED_RESEARCH_ONLY symbol=%s tf=%s horizons_bars=%s bars=%s train_cohorts=%s test_cohorts=%s selected=%s validation=%s funding=NOT_MODELED status=NO_AUTO_ENABLE', symbol, tf, horizons, len(history), v3['train_cohorts'], v3['test_cohorts'], v3['selected'], v3['validated'])
        _last_report[key] = bars[-1][0]
    except Exception as exc:
        log.warning('MARKET_BRAIN_V1_SKIP symbol=%s tf=%s reason=%s',symbol,tf,type(exc).__name__)

def self_test():
    test_research_cache()
    assert abs(simulate([(0,100,104,99,103)],1,2,EXITS['single_2R'],0,0)-2)<1e-9
    assert simulate([(0,100,105,97,104)],1,2,EXITS['single_2R'],0,0)==-1
    assert simulate([(0,100,101,99,100),(1,95,96,94,95)],1,2,EXITS['single_2R'],0,0)==-2.5
    assert abs(simulate([(0,100,107,99,106)],1,2,EXITS['partial_1_2_3R'],0,0)-2.01)<1e-9
    assert simulate([(0,100,104,99,103)],1,2,EXITS['single_2R'],.0006,3)<2
    assert simulate([(0,100,101,95,96)],-1,2,EXITS['single_2R'],0,0)==2
    assert summary([])['avg_r'] is None
    assert len(bars_from([(0,100,102,99,101),(60_000,101,102,99,100)],60_000,90_000))==1
    try: bars_from([(0,100,102,99,101),(120_000,100,102,99,101)],60_000,180_000)
    except ValueError: pass
    else: raise AssertionError('gap accepted')
    bars=[(i*60_000,100+i,102+i,99+i,101+i) for i in range(70)]
    results=replay(bars,hold=4)
    for m in MODELS:
        for s in ('LONG','SHORT'):
            assert results[f'{m}:{s}:single_2R']['n']==results[f'{m}:{s}:partial_1_2_3R']['n']
    print('Market Brain self-test passed')

if __name__=='__main__':
    self_test()
