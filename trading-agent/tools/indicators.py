"""Deterministic math so the agent never eyeballs a level.

Usage:
  python tools/indicators.py fib --low 380.00 --high 420.00
  python tools/indicators.py series --closes "401.2,402.8,..." [--highs "..." --lows "..."]
      (oldest first; prints SMA20, SMA50, RSI14, Bollinger 20/2, ATR14 when highs/lows given)
"""
import argparse
import json
import math


def fib(low, high):
    rng = high - low
    lv = {f"{r * 100:.1f}%": round(high - rng * r, 4) for r in (0.236, 0.382, 0.5, 0.618, 0.786)}
    return {"swing_low": low, "swing_high": high, "retracements": lv,
            "setupA_entry_zone": [lv["61.8%"], lv["50.0%"]],
            "setupA_stop_below": lv["78.6%"],
            "extensions": {"127.2%": round(low + rng * 1.272, 4), "161.8%": round(low + rng * 1.618, 4)}}


def sma(x, n):
    return sum(x[-n:]) / n if len(x) >= n else None


def rsi(x, n=14):
    if len(x) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = x[i] - x[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(x)):
        d = x[i] - x[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def boll(x, n=20, k=2):
    if len(x) < n:
        return None
    w = x[-n:]
    m = sum(w) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in w) / n)
    return {"mid": round(m, 4), "upper": round(m + k * sd, 4), "lower": round(m - k * sd, 4)}


def atr(h, l, c, n=14):
    if len(c) <= n:
        return None
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a = sum(tr[:n]) / n
    for t in tr[n:]:
        a = (a * (n - 1) + t) / n
    return a


def nums(s):
    return [float(v) for v in s.split(",") if v.strip()] if s else []


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    fp = sub.add_parser("fib")
    fp.add_argument("--low", type=float, required=True)
    fp.add_argument("--high", type=float, required=True)
    sp = sub.add_parser("series")
    sp.add_argument("--closes", required=True)
    sp.add_argument("--highs")
    sp.add_argument("--lows")
    a = ap.parse_args()
    if a.cmd == "fib":
        print(json.dumps(fib(a.low, a.high), indent=2))
    else:
        c, h, l = nums(a.closes), nums(a.highs), nums(a.lows)
        out = {"last": c[-1] if c else None, "sma20": sma(c, 20), "sma50": sma(c, 50),
               "rsi14": rsi(c), "bollinger20_2": boll(c)}
        if h and l and len(h) == len(l) == len(c):
            out["atr14"] = atr(h, l, c)
        print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()}, indent=2))


if __name__ == "__main__":
    main()
