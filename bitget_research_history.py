"""Download public Bitget futures candles for Market Brain. No API key.
No paid storage, no authenticated calls, no trading. Existing output is preserved
if any gap, conflicting candle, or request failure is detected.
"""
import argparse
import csv
import json
import math
import os
import time
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlencode

PERIODS={'5m':300000,'15m':900000,'1H':3600000,'4H':14400000}
URL='https://api.bitget.com/api/v2/mix/market/history-candles'

def request(params):
    for attempt in range(3):
        try:
            with urlopen(URL+'?'+urlencode(params),timeout=20) as response:
                data=json.load(response)
            if data.get('code')!='00000' or not isinstance(data.get('data'),list):
                raise ValueError('Bitget rejected historical request')
            return data['data']
        except (OSError,ValueError):
            if attempt==2: raise
            time.sleep(2**attempt)

def collect(symbol,tf,days,now_ms=None,fetch=request):
    if symbol not in ('BTCUSDT','SOLUSDT') or not 1<=days<=365:
        raise ValueError('unsupported symbol or days')
    period=PERIODS[tf]
    now_ms=int(time.time()*1000) if now_ms is None else now_ms
    end=now_ms//period*period
    start=end-(days*86400000//period)*period
    result={}
    cursor=end
    while cursor>start:
        # Deliberately overlap by one interval to tolerate boundary conventions.
        lower=max(start-period,cursor-199*period)
        raw=fetch({'symbol':symbol,'productType':'USDT-FUTURES','granularity':tf,
                   'startTime':str(lower),'endTime':str(cursor),'limit':'200'})
        page={}
        for row in raw:
            t=int(row[0])
            if not start<=t<end or t>=cursor: continue
            o,h,l,c=map(float,row[1:5])
            if t%period or not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
                raise ValueError('invalid candle')
            candle=(t,o,h,l,c)
            if (t in page and page[t]!=candle) or (t in result and result[t]!=candle):
                raise ValueError('conflicting candle')
            page[t]=candle
        if not page: raise ValueError('history incomplete: empty page')
        result.update(page)
        cursor=min(page)
        if fetch is request: time.sleep(.25)
    expected=list(range(start,end,period))
    if sorted(result)!=expected: raise ValueError('history incomplete: gaps or unexpected range')
    return [result[t] for t in expected]

def save(rows,path):
    path=Path(path)
    tmp=path.with_suffix(path.suffix+'.tmp')
    try:
        with tmp.open('w',newline='',encoding='utf-8') as f:
            w=csv.writer(f)
            w.writerow(('t','o','h','l','c'))
            w.writerows(rows)
        os.replace(tmp,path)
    finally:
        if tmp.exists(): tmp.unlink()

def self_test():
    p=PERIODS['5m']
    now=1000*p
    def fake(params):
        lo,hi=int(params['startTime']),int(params['endTime'])
        return [[t,100,101,99,100] for t in range(lo,hi+p,p)]
    rows=collect('BTCUSDT','5m',1,now,fake)
    assert len(rows)==288 and rows[-1][0]==now-p
    def gapped(params):
        return [r for r in fake(params) if r[0]!=(1000-10)*p]
    try: collect('BTCUSDT','5m',1,now,gapped)
    except ValueError: pass
    else: raise AssertionError('gap accepted')
    print('historical loader self-test passed')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--symbol',choices=['BTCUSDT','SOLUSDT'],default='BTCUSDT')
    p.add_argument('--tf',choices=PERIODS,default='5m')
    p.add_argument('--days',type=int,default=90)
    p.add_argument('--output')
    p.add_argument('--self-test',action='store_true')
    a=p.parse_args()
    if a.self_test: self_test()
    else:
        rows=collect(a.symbol,a.tf,a.days)
        output=a.output or f'{a.symbol}_{a.tf}_{a.days}d.csv'
        save(rows,output)
        print(f'Validated {len(rows)} candles: {output}')
