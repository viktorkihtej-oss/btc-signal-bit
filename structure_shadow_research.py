"""Independent closed-candle structure research; PAPER shadow only.

No Finora network access, Telegram automation, orders, or changes to entry gates.
Input candles are exchange-native, explicitly closed, chronological OHLC.
This is a public-method-inspired hypothesis, not Finora's proprietary indicator.
"""
from dataclasses import dataclass
from math import isfinite
from typing import Optional


@dataclass(frozen=True)
class Candle:
    close_ts: int  # UTC epoch seconds, actual candle close
    high: float
    low: float
    close: float
    closed: bool


@dataclass(frozen=True)
class Structure:
    trend: str
    swing_high: Optional[float]
    swing_low: Optional[float]
    flip: Optional[float]
    asof: int


def structure(candles, now, interval, window=5):
    """Strict pivots confirmed only after window right-hand closed candles.
    No lookahead; reject missing, stale, malformed or open candles.
    Equal highs/lows are deliberately not pivots; initial bias is unknown.
    """
    if interval <= 0 or window < 1:
        raise ValueError("invalid interval/window")
    bars = list(candles)
    if len(bars) < 2 * window + 2:
        raise ValueError("insufficient history")
    if not 0 <= now - bars[-1].close_ts < 2 * interval:
        raise ValueError("stale/future candles")
    high = low = None
    trend = "unknown"
    for i, bar in enumerate(bars):
        if (not bar.closed or bar.close_ts > now
                or not all(isfinite(x) and x > 0 for x in
                           (bar.high, bar.low, bar.close))
                or not bar.low <= bar.close <= bar.high
                or (i and bar.close_ts - bars[i-1].close_ts != interval)):
            raise ValueError("invalid/open/gapped candle")
        if high is not None and bar.close > high:
            trend = "bullish"
        elif low is not None and bar.close < low:
            trend = "bearish"
        if i >= 2 * window:
            j = i - window
            pivot = bars[j]
            peers = bars[j-window:j] + bars[j+1:i+1]
            if all(pivot.high > other.high for other in peers):
                high = pivot.high
            if all(pivot.low < other.low for other in peers):
                low = pivot.low
    flip = low if trend == "bullish" else high if trend == "bearish" else None
    return Structure(trend, high, low, flip, bars[-1].close_ts)


@dataclass(frozen=True)
class ManualReference:
    symbol: str
    interval: int
    trend: str
    flip: float
    observed_at: int  # when the reference was published, UTC epoch seconds
    received_at: int  # when the operator actually received it
    source: str = "manual_finora_binance_perpetual"


def shadow_compare(symbol, interval, side, local, reference, now, max_age=900):
    """Observation only. Never use return values to execute or block orders.
    Call at candidate time; store output with the unchanged baseline trade ID.
    Compare references only if received before decision; do not backfill.
    """
    direction = {"LONG": "bullish", "SHORT": "bearish"}.get(side)
    if direction is None:
        raise ValueError("invalid side")
    if interval <= 0 or max_age <= 0:
        raise ValueError("invalid interval/age")
    if local.trend not in ("bullish", "bearish", "unknown"):
        raise ValueError("invalid local trend")
    local_fresh = 0 <= now - local.asof < 2 * interval
    local_bias = local.trend if local_fresh else "unknown"
    valid = (reference is not None and reference.symbol == symbol
             and reference.interval == interval
             and reference.source == "manual_finora_binance_perpetual"
             and reference.trend in ("bullish", "bearish")
             and isfinite(reference.flip) and reference.flip > 0
             and 0 <= now - reference.observed_at <= max_age
             and reference.observed_at <= reference.received_at <= now)
    external = reference.trend if valid else "unknown"
    return {
        "mode": "SHADOW_ONLY",
        "symbol": symbol, "interval": interval, "side": side, "decision_at": now,
        "local_asof": local.asof, "local_trend": local_bias,
        "local_flip": local.flip if local_fresh else None,
        "reference_trend": external,
        "reference_flip": reference.flip if valid else None,
        "reference_observed_at": reference.observed_at if valid else None,
        "reference_received_at": reference.received_at if valid else None,
        "reference_status": "valid" if valid else "missing_or_invalid",
        "local_aligned": None if local_bias == "unknown" else local_bias == direction,
        "reference_aligned": None if external == "unknown" else external == direction,
        "trend_agreement": None if "unknown" in (external, local_bias) else external == local_bias,
    }


def _self_test():
    # One-bar pivots for a compact deterministic fixture; production default is 5.
    prices = [10, 14, 11, 8, 10, 16, 15, 7, 9]
    bars = [Candle((i+1)*60, p+0.1, p-0.1, p, True)
            for i, p in enumerate(prices)]
    assert structure(bars[:5], 300, 60, 1).trend == "unknown"
    bullish = structure(bars[:6], 360, 60, 1)
    assert bullish.trend == "bullish" and bullish.flip == 7.9
    bearish = structure(bars[:8], 480, 60, 1)
    assert bearish.trend == "bearish" and bearish.flip == 16.1
    ref = ManualReference("BTCUSDT", 60, "bearish", 16.1, 470, 475)
    assert shadow_compare("BTCUSDT", 60, "SHORT", bearish, ref, 480)["trend_agreement"]
    assert shadow_compare("SOLUSDT", 60, "SHORT", bearish, ref, 480)["reference_aligned"] is None
    assert shadow_compare("BTCUSDT", 60, "SHORT", bearish, ref, 474)["reference_aligned"] is None
    assert shadow_compare("BTCUSDT", 60, "SHORT", bearish, ref, 1500)["reference_aligned"] is None
    for invalid in (bars[:5]+bars[6:], bars[:-1]+[Candle(540, 10, 8, 9, False)]):
        try:
            structure(invalid, 540, 60, 1)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid input accepted")
    print("structure shadow self-test passed")


if __name__ == "__main__":
    _self_test()
