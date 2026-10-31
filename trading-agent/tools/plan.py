"""Register a trade plan BEFORE any buy. The risk gate only lets a buy through if it
matches a plan registered today, and caps the share count at what this script computes.

Usage:
  python tools/plan.py add --symbol MSFT --setup A --grade A --entry 410.50 --stop 404.20 \
      --target 423.10 --sector tech --gate 1.0 --reason "hourly BB close below, 61.8% fib, confirm candle"
  python tools/plan.py list
"""
import argparse
import json
import sys

from common import (config, state, plans, save_plans, risk_pct_for, floor_shares,
                    breaker_status, now)


def add(a):
    cfg, st = config(), state()
    r = cfg["risk"]
    errs = []

    if st["last_equity"] is None:
        errs.append("no equity snapshot: run tools/state.py snapshot first")
    if a.setup not in ("A", "B"):
        errs.append("setup must be A or B")
    if a.grade not in r["grade_mult"]:
        errs.append("grade must be A+, A or B")
    if a.gate not in (0.5, 1.0):
        errs.append("gate must be 1.0 (normal) or 0.5 (half size); a red day means no plans")
    if a.gate == 0.5 and a.grade == "B":
        errs.append("half-size gate day: only grade A or A+ setups allowed")
    if not (a.stop < a.entry < a.target):
        errs.append("long only: need stop < entry < target")
    if a.entry < cfg["universe"]["min_price"]:
        errs.append(f"price below universe minimum ${cfg['universe']['min_price']}")
    if a.symbol.upper() in [s.upper() for s in cfg["universe"]["blocked_symbols"]]:
        errs.append("symbol is blocked in config")
    if errs:
        sys.exit("PLAN REJECTED:\n- " + "\n- ".join(errs))

    risk_ps = a.entry - a.stop
    rr = (a.target - a.entry) / risk_ps
    min_rr = r["min_rr"][a.setup]
    if rr < min_rr - 1e-9:
        sys.exit(f"PLAN REJECTED: reward:risk {rr:.2f} < {min_rr} for setup {a.setup}")

    tripped = breaker_status(cfg, st)
    if tripped:
        sys.exit("PLAN REJECTED: breakers tripped: " + "; ".join(tripped))

    equity = st["last_equity"]
    risk_pct = risk_pct_for(cfg, st, a.grade, a.gate)
    qty_risk = floor_shares(equity * risk_pct / 100.0 / risk_ps)
    qty_pos = floor_shares(equity * r["max_position_pct"] / 100.0 / a.entry)
    qty = min(qty_risk, qty_pos)
    if qty < 1:
        budget = equity * risk_pct / 100.0
        sys.exit(f"PLAN REJECTED: allowed size is under 1 share at this stop distance "
                 f"(risk budget ${budget:,.2f} / ${risk_ps:,.2f} per share; position cap "
                 f"${equity * r['max_position_pct'] / 100.0:,.2f}). The account may be too "
                 f"small for whole-share sizing on this name.")

    p = plans()
    p = [x for x in p if not (x["symbol"] == a.symbol.upper() and not x["used"])]
    plan = {
        "symbol": a.symbol.upper(),
        "setup": a.setup,
        "grade": a.grade,
        "gate": a.gate,
        "entry": a.entry,
        "stop": a.stop,
        "target": a.target,
        "rr": round(rr, 2),
        "risk_pct": round(risk_pct, 3),
        "max_qty": qty,
        "risk_dollars": round(qty * risk_ps, 2),
        "sector": a.sector,
        "reason": a.reason,
        "created": now().isoformat(timespec="seconds"),
        "used": False,
    }
    p.append(plan)
    save_plans(p)
    print(json.dumps({"PLAN_ACCEPTED": plan}, indent=2))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add")
    s.add_argument("--symbol", required=True)
    s.add_argument("--setup", required=True)
    s.add_argument("--grade", required=True)
    s.add_argument("--entry", type=float, required=True)
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--target", type=float, required=True)
    s.add_argument("--sector", required=True)
    s.add_argument("--gate", type=float, default=1.0)
    s.add_argument("--reason", required=True)
    sub.add_parser("list")
    a = ap.parse_args()
    if a.cmd == "add":
        add(a)
    else:
        print(json.dumps(plans(), indent=2))


if __name__ == "__main__":
    main()
