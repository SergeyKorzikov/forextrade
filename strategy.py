"""H1 EMA20/50 return, Wilder ATR14. Prices remain in native broker units."""
from dataclasses import dataclass
from math import fsum, isfinite, sqrt

@dataclass(frozen=True)
class Signal:
    side: int
    bar: int
    close: float
    atr: float
    ema20: float
    ema50: float
    reason: str

def evaluate(raw, server_time, use_bb=False):
    if not isinstance(raw, list) or len(raw) < 500:
        raise ValueError("500 closed H1 bars are required")
    bars = raw[-500:]
    previous_time = -1
    for row in bars:
        if len(row) != 5:
            raise ValueError("Invalid H1 bar format")
        t, o, h, l, c = row
        if not all(isinstance(v, (int, float)) and isfinite(v) for v in row):
            raise ValueError("Invalid H1 price")
        if t != int(t) or t % 3600 or t <= previous_time or t + 3600 > server_time:
            raise ValueError("Invalid timestamp for closed H1 bars")
        if not 0 < l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid OHLC prices")
        previous_time = t
    closes = []
    true_ranges = []
    ema = {}
    states = []
    atr = None
    for t, o, h, l, c in bars:
        tr = max(h-l, abs(h-closes[-1]), abs(l-closes[-1])) if closes else h-l
        true_ranges.append(tr)
        closes.append(c)
        n = len(closes)
        if n == 14:
            atr = fsum(true_ranges) / 14
        elif n > 14:
            atr = (13 * atr + tr) / 14
        for period in (20, 50):
            if n == period:
                ema[period] = fsum(closes) / period
            elif n > period:
                ema[period] += 2 / (period + 1) * (c - ema[period])
        states.append((ema.get(20), ema.get(50), atr))
    fast, slow, atr = states[-1]
    previous_fast = states[-2][0]
    side = 0
    if fast > slow and closes[-2] <= previous_fast and closes[-1] > fast:
        side = 1
    elif fast < slow and closes[-2] >= previous_fast and closes[-1] < fast:
        side = -1
    reason = "Signal" if side else "No EMA return"
    if side and use_bb:
        touched = False
        # Prior 24 completed bars, excluding the signal candle, BB20 ± 2σ.
        for k in range(len(bars)-25, len(bars)-1):
            sample = closes[k-19:k+1]
            middle = fsum(sample) / 20
            sd = sqrt(fsum((x-middle)**2 for x in sample) / 20)
            touched |= bars[k][2] >= middle + 2*sd if side > 0 else bars[k][3] <= middle - 2*sd
        if not touched:
            side = 0
            reason = "No prior Bollinger Band touch"
    if atr is None or atr <= 0:
        raise ValueError("ATR is unavailable")
    return Signal(side, int(bars[-1][0]+3600), closes[-1], atr, fast, slow, reason)
