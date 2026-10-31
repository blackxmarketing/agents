"""Shadow (paper) mode bookkeeping. Free stand-in for an Alpaca paper account: real
Robinhood quotes, simulated fills, separate paper state under data/shadow/.

Usage (shadow mode only):
  python tools/shadow.py snapshot --prices "MSFT=412.30,SPY=601.10"
      Paper equity = paper_start_equity + realized P&L + open positions marked at these
      prices. Every open paper position needs a price. Then runs the normal state snapshot
      (breakers, peak, ladder, kill switch) on that paper equity.
  python tools/shadow.py check --bars "MSFT=405.10:414.00,SPY=598.20:603.00"
      LOW:HIGH of the hourly candles since the last run for each open paper position.
      Any position whose low reached its stop is closed at the stop minus slippage.
      Gaps through a stop are not modeled, so paper results are slightly optimistic.
"""
import argparse
import json
import sys

from common import MODE, config, journal, journal_close, state
from state import snapshot, status_dict


def parse_map(text, n_vals):
    out = {}
    for part in filter(None, (x.strip() for x in (text or "").split(","))):
        sym, _, val = part.partition("=")
        vals = [float(v) for v in val.split(":")]
        if len(vals) != n_vals:
            raise ValueError(f"bad value for {sym!r}: {val!r}")
        out[sym.strip().upper()] = vals if n_vals > 1 else vals[0]
    return out


def paper_equity(cfg, j, prices):
    start = cfg["shadow"]["paper_start_equity"]
    realized = sum(t["pnl"] for t in j["closed"])
    missing = [p["symbol"] for p in j["open"] if p["symbol"] not in prices]
    if missing:
        raise ValueError(f"no price given for open paper positions: {', '.join(missing)} "
                         f"(never invent a price - fetch quotes and retry)")
    cost = sum(p["entry"] * p["qty"] for p in j["open"])
    partials = sum(p["realized"] for p in j["open"])
    market = sum(prices[p["symbol"]] * p["qty"] for p in j["open"])
    cash = start + realized + partials - cost
    return round(cash + market, 2), round(cash, 2)


def check_stops(cfg, bars):
    slip = cfg["shadow"].get("slippage_pct", 0.05) / 100
    j = journal()
    closed = []
    for p in list(j["open"]):
        if p["symbol"] not in bars:
            raise ValueError(f"no LOW:HIGH bar given for open paper position {p['symbol']}")
        low, _high = bars[p["symbol"]]
        if low <= p["stop"]:
            fill = round(p["stop"] * (1 - slip), 4)
            rec, _ = journal_close(j, p["symbol"], fill, "Y", "shadow stop hit")
            closed.append({"symbol": rec["symbol"], "exit": fill, "pnl": rec["pnl"], "R": rec["r"]})
            j = journal()
    return {"stopped_out": closed, "still_open": [p["symbol"] for p in j["open"]]}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--prices", default="")
    c = sub.add_parser("check")
    c.add_argument("--bars", default="")
    a = ap.parse_args()

    if MODE == "auto":
        sys.exit("shadow.py is for shadow mode only; config.json mode is 'auto'")
    cfg = config()
    try:
        if a.cmd == "snapshot":
            eq, cash = paper_equity(cfg, journal(), parse_map(a.prices, 1))
            st, dd, msgs = snapshot(eq, cash)
            out = status_dict(st, dd)
            out["messages"] = msgs
            out["paper"] = True
            print(json.dumps(out, indent=2))
        else:
            print(json.dumps(check_stops(cfg, parse_map(a.bars, 2)), indent=2))
    except ValueError as e:
        sys.exit(f"SHADOW ERROR: {e}")


if __name__ == "__main__":
    main()
