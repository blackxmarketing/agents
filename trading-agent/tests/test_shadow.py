"""Tests for shadow (paper) mode, fail-closed gate, connector coverage and email alerts.
Uses a temp copy of the kit, never touches real data or sends email.
Run:  python tests/test_shadow.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = "2026-11-03T08:30:00"  # a Tuesday inside the entry window


def make_kit(mode):
    tmp = tempfile.mkdtemp()
    for item in ("tools", "config.json", ".claude"):
        src = os.path.join(KIT, item)
        (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, os.path.join(tmp, item))
    cfg = json.load(open(os.path.join(tmp, "config.json")))
    cfg["account_number"] = "TEST123"
    cfg["mode"] = mode
    json.dump(cfg, open(os.path.join(tmp, "config.json"), "w"))
    return tmp


def run(tmp, args, stdin=None, extra_env=None):
    env = dict(os.environ, AGENT_FAKE_NOW=NOW, **(extra_env or {}))
    if "AGENT_EMAIL_TO" not in (extra_env or {}):
        env.pop("AGENT_EMAIL_TO", None)  # never email from tests
    return subprocess.run([sys.executable] + args, cwd=tmp, input=stdin, env=env,
                          capture_output=True, text=True)


def gate(tmp, tool, ti, server="robinhood-trading"):
    ev = json.dumps({"tool_name": f"mcp__{server}__{tool}", "tool_input": ti})
    r = run(tmp, ["tools/risk_gate.py"], ev)
    return r.returncode, r.stderr.strip()


def jload(tmp, *parts):
    return json.load(open(os.path.join(tmp, *parts)))


def main():
    results = []

    def check(name, cond, detail=""):
        results.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))

    acct = {"account_number": "TEST123"}

    # ---------- shipped defaults ----------
    shipped = jload(KIT, "config.json")
    check("kit ships in shadow mode", shipped["mode"] == "shadow", shipped["mode"])
    matcher = jload(KIT, ".claude", "settings.json")["hooks"]["PreToolUse"][0]["matcher"]
    for name in ("mcp__robinhood-trading__place_equity_order",
                 "mcp__Robinhood_app__place_equity_order",
                 "mcp__claude_ai_Robinhood__place_equity_order"):
        check(f"hook matcher covers {name.split('__')[1]}", re.fullmatch(matcher, name), matcher)

    # ---------- shadow mode ----------
    tmp = make_kit("shadow")
    r = run(tmp, ["tools/state.py", "snapshot", "--equity", "150", "--cash", "150"])
    check("real-equity snapshot refused in shadow mode", r.returncode != 0 and "shadow" in r.stderr, r.stderr)

    r = run(tmp, ["tools/shadow.py", "snapshot", "--prices", ""])
    snap = json.loads(r.stdout)
    check("paper snapshot uses paper_start_equity 5000", snap["equity"] == 5000, r.stdout + r.stderr)
    check("shadow state is separate from live state",
          os.path.exists(os.path.join(tmp, "data", "shadow", "state.json"))
          and not os.path.exists(os.path.join(tmp, "data", "state.json")))

    # 0.25% of 5000 = 12.50 risk / 2.00 per share = 6 shares; 15% cap = 750/100 = 7
    r = run(tmp, ["tools/plan.py", "add", "--symbol", "XLF", "--setup", "A", "--grade", "A",
                  "--entry", "100", "--stop", "98", "--target", "104", "--sector", "fin", "--reason", "t"])
    plan = json.loads(r.stdout)["PLAN_ACCEPTED"]
    check("paper plan sizes 6 shares", plan["max_qty"] == 6, plan)

    buy = dict(acct, symbol="XLF", side="buy", type="limit", quantity="6", limit_price="100")
    code, err = gate(tmp, "place_equity_order", dict(buy, quantity="7"))
    check("shadow still enforces plan max", code == 2 and "plan max" in err and "SHADOW" not in err, err)

    code, err = gate(tmp, "place_equity_order", buy)
    check("shadow buy never reaches Robinhood (exit 2)", code == 2, err)
    check("shadow buy reported as paper fill", "SHADOW MODE" in err and "paper BUY 6 XLF" in err, err)
    j = jload(tmp, "data", "shadow", "journal.json")
    check("paper buy journaled automatically", j["open"] and j["open"][0]["qty"] == 6, j)

    code, err = gate(tmp, "place_equity_order", buy)
    check("shadow plan can't be reused", code == 2 and "no unused plan" in err, err)

    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="XLF", side="sell",
                                                      type="stop_market", quantity="6", stop_price="97"))
    check("shadow blocks widened stop", code == 2 and "never widened" in err, err)
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="XLF", side="sell",
                                                      type="stop_market", quantity="6", stop_price="98.5"))
    check("shadow stop recorded", code == 2 and "paper stop for XLF recorded at 98.5" in err, err)
    check("paper stop saved in journal", jload(tmp, "data", "shadow", "journal.json")["open"][0]["stop"] == 98.5)

    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="XLF", side="sell",
                                                      type="limit", quantity="3", limit_price="102"))
    check("shadow partial sell", code == 2 and "3 left" in err, err)

    r = run(tmp, ["tools/shadow.py", "snapshot", "--prices", "XLF=103"])
    # cash 5000 - 600 + 306 = 4706 ; open 3 * 103 = 309 ; equity 5015 (+6 realized, +9 unrealized)
    check("paper equity marks open position", json.loads(r.stdout)["equity"] == 5015, r.stdout + r.stderr)
    r = run(tmp, ["tools/shadow.py", "snapshot", "--prices", ""])
    check("paper snapshot refuses missing prices", r.returncode != 0 and "never invent" in r.stderr, r.stderr)

    r = run(tmp, ["tools/shadow.py", "check", "--bars", "XLF=101:104"])
    check("stop not hit when low stays above it", json.loads(r.stdout)["still_open"] == ["XLF"], r.stdout)
    r = run(tmp, ["tools/shadow.py", "check", "--bars", "XLF=98.0:103"])
    out = json.loads(r.stdout)
    check("stop hit closes paper position", out["stopped_out"] and out["stopped_out"][0]["symbol"] == "XLF",
          r.stdout + r.stderr)
    closed = jload(tmp, "data", "shadow", "journal.json")["closed"]
    # partial +6, rest 3 * (98.5*0.9995 - 100) = -4.6478 -> +1.35
    check("paper P&L includes partial and slippage", abs(closed[0]["pnl"] - 1.35) < 0.01, closed)

    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="XLF", side="sell",
                                                      type="limit", quantity="3", limit_price="102"))
    check("shadow sell of closed position blocked", code == 2 and "short" in err, err)

    code, err = gate(tmp, "place_equity_order", dict(buy, symbol="XLF"),
                     server="Robinhood_app")
    check("claude.ai connector order goes through the same gate", code == 2 and "SHADOW" not in err, err)
    code, err = gate(tmp, "place_option_order", acct, server="Robinhood_app")
    check("claude.ai connector options blocked", code == 2, err)

    # ---------- email ----------
    mail = os.path.join(tmp, "mail.txt")
    env = {"AGENT_EMAIL_TO": "owner@example.com", "AGENT_NOTIFY_DRYRUN": mail}
    os.makedirs(os.path.join(tmp, "reports"), exist_ok=True)
    open(os.path.join(tmp, "reports", "2026-11-03-journal.md"), "w").write("# PAPER journal\nall good")
    r = run(tmp, ["tools/notify.py", "after-run", "--run-type", "JOURNAL", "--exit-code", "0"], extra_env=env)
    body = open(mail).read() if os.path.exists(mail) else ""
    check("journal report emailed", "Journal report 2026-11-03" in body and "all good" in body, r.stdout + r.stderr)
    check("paper emails are labeled PAPER", "[Trading agent PAPER]" in body, body[:200])

    r = run(tmp, ["tools/notify.py", "after-run", "--run-type", "ENTRY", "--exit-code", "1"], extra_env=env)
    check("failed run emailed", "ENTRY run failed" in open(mail).read(), r.stdout + r.stderr)

    # daily loss: start 5000 -> 4900 (-2%) trips the breaker; alert only once
    st = jload(tmp, "data", "shadow", "state.json")
    st["last_equity"] = 4900
    json.dump(st, open(os.path.join(tmp, "data", "shadow", "state.json"), "w"))
    run(tmp, ["tools/notify.py", "after-run", "--run-type", "MANAGE", "--exit-code", "0"], extra_env=env)
    run(tmp, ["tools/notify.py", "after-run", "--run-type", "CLOSE", "--exit-code", "0"], extra_env=env)
    n = open(mail).read().count("Breaker tripped")
    check("breaker alert emailed exactly once", n == 1, n)

    r = run(tmp, ["tools/notify.py", "after-run", "--run-type", "JOURNAL", "--exit-code", "0"],
            extra_env={"AGENT_NOTIFY_DRYRUN": mail})
    check("no email settings = no crash", r.returncode == 0 and "not configured" in r.stdout, r.stdout + r.stderr)
    shutil.rmtree(tmp, ignore_errors=True)

    # ---------- fail closed ----------
    tmp = make_kit("auto")
    open(os.path.join(tmp, "config.json"), "w").write("{ not json")
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="SPY", side="buy", type="limit",
                                                      quantity="1", limit_price="500"))
    check("corrupt config blocks orders (fail closed)", code == 2 and "blocked for safety" in err, err)
    shutil.rmtree(tmp, ignore_errors=True)

    tmp = make_kit("auto")
    os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
    open(os.path.join(tmp, "data", "state.json"), "w").write("{ broken")
    code, err = gate(tmp, "place_equity_order", dict(acct, symbol="SPY", side="buy", type="limit",
                                                      quantity="1", limit_price="500"))
    check("corrupt state blocks orders (fail closed)", code == 2 and "blocked for safety" in err, err)
    shutil.rmtree(tmp, ignore_errors=True)

    # ---------- small live account message ----------
    tmp = make_kit("auto")
    run(tmp, ["tools/state.py", "snapshot", "--equity", "150", "--cash", "150"])
    r = run(tmp, ["tools/plan.py", "add", "--symbol", "MSFT", "--setup", "A", "--grade", "A",
                  "--entry", "410", "--stop", "404", "--target", "425", "--sector", "tech", "--reason", "t"])
    check("$150 account: plan rejected with size explanation",
          r.returncode != 0 and "too small" in r.stderr and "$0.38" in r.stderr, r.stderr)
    shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
