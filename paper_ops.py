"""PAPER-only operational helpers. No exchange or order API."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

def telegram_parts(message):
    # 1800 code points <= 3600 UTF-16 units, plus a short part label.
    text = str(message)
    if len(text.encode('utf-16-le')) // 2 <= 3800:
        return [text]
    parts = [text[i:i+1800] for i in range(0, len(text), 1800)]
    return [f'[{i+1}/{len(parts)}] {part}' for i, part in enumerate(parts)]

def load_history(path, symbol, tf):
    if not path or path == ':memory:':
        return []
    # Use the existing PAPER ledger, not a new file or a guessed mount.
    if not Path(path).is_file():
        raise FileNotFoundError('Existing PAPER ledger required')
    with closing(sqlite3.connect(path, timeout=.5)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS research_history_v3 (symbol TEXT, tf TEXT, bars TEXT NOT NULL, PRIMARY KEY(symbol,tf))')
        row = db.execute('SELECT bars FROM research_history_v3 WHERE symbol=? AND tf=?',(symbol,tf)).fetchone()
        return [tuple(b) for b in json.loads(row[0])] if row else []

def save_history(path, symbol, tf, bars):
    if not path or path == ':memory:':
        return
    if not Path(path).is_file():
        raise FileNotFoundError('Existing PAPER ledger required')
    with closing(sqlite3.connect(path, timeout=.5)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS research_history_v3 (symbol TEXT, tf TEXT, bars TEXT NOT NULL, PRIMARY KEY(symbol,tf))')
        db.execute('INSERT OR REPLACE INTO research_history_v3 VALUES (?,?,?)',(symbol,tf,json.dumps(bars,separators=(',',':'))))

def self_test():
    import tempfile
    from pathlib import Path
    assert telegram_parts('short') == ['short']
    message = '🚀абв' * 3000
    parts = telegram_parts(message)
    assert ''.join(p.split('] ',1)[1] for p in parts) == message
    assert all(len(p.encode('utf-16-le'))//2 < 4096 for p in parts)
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp)/'paper.sqlite3')
        sqlite3.connect(path).close()
        assert load_history(path,'BTC','5m') == []
        bars = [(0,100.,101.,99.,100.)]
        save_history(path,'BTC','5m',bars)
        assert load_history(path,'BTC','5m') == bars
        assert load_history(path,'SOL','5m') == []

if __name__ == '__main__':
    self_test()
    print('paper_ops self-test passed')
