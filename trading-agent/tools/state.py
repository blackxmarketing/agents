"""Account state: equity snapshots, peak/drawdown, Fibonacci size ladder, kill switch.

Usage:
  python tools/state.py snapshot --equity 25000 --cash 9000
  python tools/state.py status
  python tools/state.py reset-kill --confirm
"""
import argparse
import json
import sys

from common import (MODE, config, state, save_state, today_str, week_id, now,
                    pct_change, breaker_status, risk_pct_for)


def snapshot(equity, cash):
    cfg, st = config(), state()
    b, lad = cfg["breakers"], cfg["ladder"]
    msgs = []

    if st["start_equity"] is None:
        st["start_equity"] = equity
        st["peak_equity"] = equity
        st["last_stepup_equity"] = equity
        msgs.append("first snapshot: starting equity recorded")

    if st["day"] != today_str():
        st["day"] = today_str()
        st["day_start_equity"] = equity
        st["day_peak_equity"] = equity
        st["entries_today"] = 0
        msgs.append("new trading day")
    if st["week"] != week_id():
        st["week"] = week_id()
        st["week_start_equity"] = equity
        msgs.append("new trading week")

    st["last_equity"] = equity
    st["last_cash"] = cash
    st["last_snapshot"] = now().isoformat(timespec="seconds")

    if equity > st["peak_equity"]:
        st["peak_equity"] = equity
    if equity > (st.get("day_peak_equity") or 0):
        st["day_peak_equity"] = equity

    dd = -pct_change(st["peak_equity"], equity)  # positive number = drawdown %

    # Kill switch
    if dd >= b["kill_drawdown_pct"] and not st["killed"]:
        st["killed"] = True
        st["kill_reason"] = f"drawdown {dd:.2f}% from peak {st['peak_equity']:.2f}"
        msgs.append("KILL SWITCH TRIPPED - agent is exits-only until reset-kill")

    # Ladder drop: two steps after a 4% drawdown (once per peak)
    if dd >= b["ladder_drop_drawdown_pct"] and st["ladder_dropped_at_peak"] != st["peak_equity"]:
        old = st["ladder_step"]
        st["ladder_step"] = max(1, old - 2)
        st["ladder_dropped_at_peak"] = st["peak_equity"]
        st["trades_at_step"] = 0
        st["last_stepup_equity"] = equity
        msgs.append(f"ladder dropped {old} -> {st['ladder_step']} (drawdown {dd:.2f}%)")

    # Ladder step up: new high >= 5% above last step-up AND enough trades at this step
    max_step = len(cfg["risk"]["ladder_units"])
    if (st["ladder_step"] < max_step
            and equity >= st["peak_equity"]
            and pct_change(st["last_stepup_equity"], equity) >= lad["step_up_gain_pct"]
            and st["trades_at_step"] >= lad["min_trades_per_step"]):
        st["ladder_step"] += 1
        st["last_stepup_equity"] = equity
        st["trades_at_step"] = 0
        msgs.append(f"ladder stepped up to {st['ladder_step']}")

    save_state(st)
    return st, dd, msgs


def status_dict(st, dd=None):
    cfg = config()
    if dd is None and st["peak_equity"]:
        dd = -pct_change(st["peak_equity"], st["last_equity"])
    return {
        "mode": cfg["mode"],
        "equity": st["last_equity"],
        "cash": st["last_cash"],
        "peak": st["peak_equity"],
        "drawdown_pct": round(dd or 0, 2),
        "day_pnl_pct": round(pct_change(st["day_start_equity"], st["last_equity"] or 0), 2),
        "week_pnl_pct": round(pct_change(st["week_start_equity"], st["last_equity"] or 0), 2),
        "ladder_step": st["ladder_step"],
        "risk_pct_A_full_gate": round(risk_pct_for(cfg, st, "A", 1.0), 3),
        "entries_today": st["entries_today"],
        "consecutive_losses": st["consecutive_losses"],
        "breakers_tripped": breaker_status(cfg, st),
        "last_snapshot": st["last_snapshot"],
    }


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--equity", type=float, required=True)
    s.add_argument("--cash", type=float, required=True)
    sub.add_parser("status")
    r = sub.add_parser("reset-kill")
    r.add_argument("--confirm", action="store_true")
    a = p.parse_args()

    if a.cmd == "snapshot":
        if MODE != "auto":
            sys.exit("shadow mode: use `python tools/shadow.py snapshot --prices ...` "
                     "(paper equity), not the real account balance")
        if a.equity <= 0:
            sys.exit("equity must be positive")
        st, dd, msgs = snapshot(a.equity, a.cash)
        out = status_dict(st, dd)
        out["messages"] = msgs
        print(json.dumps(out, indent=2))
    elif a.cmd == "status":
        print(json.dumps(status_dict(state()), indent=2))
    elif a.cmd == "reset-kill":
        if not a.confirm:
            sys.exit("Human only. Re-run with --confirm after reworking the rules.")
        st = state()
        st["killed"] = False
        st["kill_reason"] = None
        st["peak_equity"] = st["last_equity"]
        st["ladder_step"] = 1
        st["trades_at_step"] = 0
        st["last_stepup_equity"] = st["last_equity"]
        save_state(st)
        print("Kill switch reset. Ladder back to step 1, peak reset to current equity.")


if __name__ == "__main__":
    main()
