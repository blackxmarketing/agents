"""Trade journal. Open positions carry their stop so the gate can total open risk.

Usage:
  python tools/journal.py open  --symbol MSFT --qty 12 --entry 410.40 --stop 404.20 --setup A --grade A --sector tech
  python tools/journal.py stop  --symbol MSFT --stop 410.40          (after moving a stop, e.g. to breakeven)
  python tools/journal.py partial --symbol MSFT --qty 6 --exit 416.70 (scale-out, position stays open)
  python tools/journal.py close --symbol MSFT --exit 418.00 --rules-followed Y --note "target hit"
  python tools/journal.py summary [--last 50]
"""
import argparse
import json
import sys

from common import journal, save_journal, journal_open, journal_partial, journal_close


def find_open(j, sym):
    for p in j["open"]:
        if p["symbol"] == sym:
            return p
    sys.exit(f"no open position for {sym} in journal")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open")
    for k in ("symbol", "setup", "grade", "sector"):
        o.add_argument("--" + k, required=True)
    for k in ("qty", "entry", "stop"):
        o.add_argument("--" + k, type=float, required=True)
    o.add_argument("--target", type=float, default=None)
    s = sub.add_parser("stop")
    s.add_argument("--symbol", required=True)
    s.add_argument("--stop", type=float, required=True)
    pa = sub.add_parser("partial")
    pa.add_argument("--symbol", required=True)
    pa.add_argument("--qty", type=float, required=True)
    pa.add_argument("--exit", type=float, required=True)
    c = sub.add_parser("close")
    c.add_argument("--symbol", required=True)
    c.add_argument("--exit", type=float, required=True)
    c.add_argument("--rules-followed", choices=["Y", "N"], required=True)
    c.add_argument("--note", default="")
    sm = sub.add_parser("summary")
    sm.add_argument("--last", type=int, default=50)
    a = ap.parse_args()

    j = journal()

    try:
        if a.cmd == "open":
            journal_open(j, a.symbol, a.qty, a.entry, a.stop, a.setup, a.grade, a.sector, a.target)
            save_journal(j)
            print(f"opened {a.symbol.upper()}")
            return
        if a.cmd == "stop":
            p = find_open(j, a.symbol.upper())
            if a.stop < p["stop"]:
                sys.exit("REJECTED: stops are never widened")
            p["stop"] = a.stop
            save_journal(j)
            print(f"stop for {p['symbol']} now {a.stop}")
            return
        if a.cmd == "partial":
            p = journal_partial(j, a.symbol, a.qty, a.exit)
            save_journal(j)
            print(f"partial exit {a.qty} {p['symbol']}, {p['qty']} left")
            return
        if a.cmd == "close":
            rec, st = journal_close(j, a.symbol, a.exit, a.rules_followed, a.note)
            print(json.dumps({"closed": rec["symbol"], "pnl": rec["pnl"], "R": rec["r"],
                              "consecutive_losses": st["consecutive_losses"]}))
            return
    except ValueError as e:
        sys.exit(str(e))

    if a.cmd == "summary":
        t = j["closed"][-a.last:]
        n = len(t)
        if not n:
            print(json.dumps({"trades": 0, "open": j["open"]}, indent=2))
            return
        wins = [x for x in t if x["pnl"] > 0]
        losses = [x for x in t if x["pnl"] <= 0]
        gw = sum(x["pnl"] for x in wins)
        gl = -sum(x["pnl"] for x in losses)
        out = {
            "trades": n,
            "win_rate_pct": round(len(wins) / n * 100, 1),
            "expectancy_R": round(sum(x["r"] for x in t) / n, 3),
            "avg_win_R": round(sum(x["r"] for x in wins) / len(wins), 2) if wins else None,
            "avg_loss_R": round(sum(x["r"] for x in losses) / len(losses), 2) if losses else None,
            "profit_factor": round(gw / gl, 2) if gl > 0 else None,
            "rule_compliance_pct": round(sum(1 for x in t if x["rules_followed"] == "Y") / n * 100, 1),
            "net_pnl": round(sum(x["pnl"] for x in t), 2),
            "open_positions": j["open"],
        }
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
