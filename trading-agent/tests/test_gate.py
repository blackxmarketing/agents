"""Dry-run test of the risk gate. Uses a temp copy of the kit, never touches real data.
Run:  python tests/test_gate.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = "2026-11-03T08:30:00"  # a Tuesday inside the entry window


def run(tmp, args, stdin=None):
    env = dict(os.environ, AGENT_FAKE_NOW=NOW)
    return subprocess.run([sys.executable] + args, cwd=tmp, input=stdin, env=env,
                          capture_output=True, text=True)


def gate(tmp, tool, ti):
    ev = json.dumps({"tool_name": f"mcp__robinhood-trading__{tool}", "tool_input": ti})
    r = run(tmp, ["tools/risk_gate.py"], ev)
    return r.returncode, r.stderr.strip()


def main():
    tmp = tempfile.mkdtemp()
    for item in ("tools", "config.json"):
        src = os.path.join(KIT, item)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, os.path.join(tmp, item))
    cfg = json.load(open(os.path.join(tmp, "config.json")))
    cfg["account_number"] = "TEST123"
    cfg["mode"] = "auto"
    json.dump(cfg, open(os.path.join(tmp, "config.json"), "w"))

    results = []

    def check(name, cond, detail=""):
        results.append(cond)
        print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))

    acct = {"account_number": "TEST123"}
    buy = dict(acct, symbol="MSFT", side="buy", type="limit", quantity="10", limit_price="410.50")

    code, err = gate(tmp, "place_equity_order", buy)
    check("buy blocked with no snapshot", code == 2, err)

    run(tmp, ["tools/state.py", "snapshot", "--equity", "25000", "--cash", "25000"])
    code, err = gate(tmp, "place_equity_order", buy)
    check("buy blocked with no plan", code == 2 and "no unused plan" in err, err)

    r = run(tmp, ["tools/plan.py", "add", "--symbol", "MSFT", "--setup", "A", "--grade", "A",
                  "--entry", "410.50", "--stop", "404.20", "--target", "423.10",
                  "--sector", "tech", "--reason", "test"])
    plan = json.loads(r.stdout)["PLAN_ACCEPTED"]
    # step 1, grade A, gate 1.0 -> 0.25% of 25000 = $62.50 / 6.30 = 9 shares
    check("plan sizes 9 shares at 0.25% risk", plan["max_qty"] == 9, plan)

    code, err = gate(tmp, "place_equity_order", buy)
    check("buy of 10 > plan max blocked", code == 2 and "plan max" in err, err)

    code, err = gate(tmp, "place_equity_order", dict(buy, quantity="9", limit_price="415"))
    check("limit chasing above entry blocked", code == 2 and "above planned entry" in err, err)

    code, err = gate(tmp, "place_equity_order", dict(buy, account_number="OTHER", quantity="9"))
    check("wrong account blocked", code == 2 and "wrong account" in err, err)

    code, err = gate(tmp, "place_option_order", acct)
    check("options blocked", code == 2, err)

    code, err = gate(tmp, "place_equity_order", dict(buy, quantity="9"))
    check("valid buy allowed", code == 0, err)

    code, err = gate(tmp, "place_equity_order", dict(buy, quantity="9"))
    check("plan can't be reused", code == 2, err)

    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="AAPL", side="sell",
                                                      type="limit", quantity="5", limit_price="200"))
    check("short sell blocked", code == 2 and "short" in err, err)

    run(tmp, ["tools/journal.py", "open", "--symbol", "MSFT", "--qty", "9", "--entry", "410.50",
              "--stop", "404.20", "--setup", "A", "--grade", "A", "--sector", "tech"])
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="MSFT", side="sell",
                                                      type="stop_market", quantity="9", stop_price="404.20"))
    check("protective stop allowed", code == 0, err)
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="MSFT", side="sell",
                                                      type="stop_market", quantity="9", stop_price="400"))
    check("widened stop blocked", code == 2 and "never widened" in err, err)

    code, err = gate(tmp, "get_portfolio", acct)
    check("read-only call allowed", code == 0, err)

    # Daily outlook: open MSFT (9 sh, entry 410.50, stop 404.20 -> $56.70 risk, target 2R -> $113.40)
    r = run(tmp, ["tools/daily_outlook.py", "estimate", "--prices", "MSFT=410.50"])
    o = json.loads(r.stdout)
    check("outlook worst case = -$56.70", abs(o["worst_case"]["dollars"] + 56.70) < 0.01, o["worst_case"])
    check("outlook best case = $113.40", abs(o["best_case"]["dollars"] - 113.40) < 0.01, o["best_case"])
    check("outlook loss budget = -$375", abs(o["daily_loss_budget"]["limit_dollars"] + 375) < 0.01,
          o["daily_loss_budget"])
    r = run(tmp, ["tools/daily_outlook.py", "review"])
    check("outlook review runs", r.returncode == 0 and "actual_day_pnl" in r.stdout, r.stderr)

    # Setup A needs 2R: 1.5R plan rejected
    r = run(tmp, ["tools/plan.py", "add", "--symbol", "QQQ", "--setup", "A", "--grade", "A",
                  "--entry", "400", "--stop", "396", "--target", "406", "--sector", "index", "--reason", "t"])
    check("Setup A plan under 2R rejected", r.returncode != 0 and "reward:risk" in (r.stderr + r.stdout),
          r.stderr)

    # Walk-away: day starts 25000, peaks 25200 (+0.8%), falls to 25090 (gave back 55%)
    run(tmp, ["tools/state.py", "snapshot", "--equity", "25200", "--cash", "20900"])
    r = run(tmp, ["tools/state.py", "snapshot", "--equity", "25090", "--cash", "20900"])
    check("walk-away breaker trips after 50% giveback", "walk-away" in r.stdout, r.stdout)
    r = run(tmp, ["tools/state.py", "snapshot", "--equity", "25150", "--cash", "20900"])
    check("walk-away clear when giveback < 50%", "walk-away" not in r.stdout, r.stdout)

    # Daily loss breaker
    run(tmp, ["tools/state.py", "snapshot", "--equity", "24600", "--cash", "20900"])
    run(tmp, ["tools/plan.py", "add", "--symbol", "SPY", "--setup", "A", "--grade", "A",
              "--entry", "500", "--stop", "495", "--target", "510", "--sector", "index", "--reason", "t"])
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="SPY", side="buy", type="limit",
                                                      quantity="1", limit_price="500"))
    check("daily loss breaker blocks buys", code == 2 and "breakers" in err, err)

    # Kill switch at -8%
    r = run(tmp, ["tools/state.py", "snapshot", "--equity", "22900", "--cash", "20000"])
    check("kill switch trips at 8% drawdown", "KILL SWITCH" in r.stdout, r.stdout)

    # STOP file
    open(os.path.join(tmp, "STOP"), "w").close()
    code, err = gate(tmp, "place_equity_order", dict(buy, quantity="1"))
    check("STOP file blocks buys", code == 2, err)

    # Indicators sanity
    r = run(tmp, ["tools/indicators.py", "fib", "--low", "100", "--high", "200"])
    lv = json.loads(r.stdout)["retracements"]
    check("fib 61.8% of 100-200 swing = 138.2", abs(lv["61.8%"] - 138.2) < 1e-6, lv)

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
