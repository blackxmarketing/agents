"""Daily estimated loss vs return.

PLAN run (morning):   python tools/daily_outlook.py estimate [--prices "MSFT=415.2,SPY=501.1"]
JOURNAL run (close):  python tools/daily_outlook.py review

estimate prints and saves (data/outlook/<date>.json):
  worst case  - every open stop and every planned stop is hit
  best case   - every open target and every planned target is hit
  expected    - your own historical expectancy (R per trade) x today's dollars at risk,
                with plans weighted by how often your plans actually trigger
  daily loss budget - the -1.5% breaker in dollars, and how much is left today
review compares the estimate with what actually happened today.
"""
import argparse
import glob
import json
import os

from common import (config, state, journal, plans, load_json, save_json, today_str,
                    pct_change, ROOT, PLANS_DIR)

OUTLOOK_DIR = os.path.join(ROOT, "data", "outlook")
PRIOR = {"win_rate": 0.45, "avg_win_R": 1.5, "avg_loss_R": -1.0}  # used until 20 trades exist
MIN_TRADES = 20


def history_stats(j):
    t = j["closed"][-50:]
    if len(t) < MIN_TRADES:
        p = PRIOR
        exp = p["win_rate"] * p["avg_win_R"] + (1 - p["win_rate"]) * p["avg_loss_R"]
        return {"source": f"assumed (only {len(t)} closed trades; real stats after {MIN_TRADES})",
                "win_rate": p["win_rate"], "expectancy_R": round(exp, 3)}
    wins = [x for x in t if x["pnl"] > 0]
    return {"source": f"your last {len(t)} trades",
            "win_rate": round(len(wins) / len(t), 3),
            "expectancy_R": round(sum(x["r"] for x in t) / len(t), 3)}


def trigger_rate():
    used = total = 0
    for f in glob.glob(os.path.join(PLANS_DIR, "*.json")):
        if os.path.basename(f).startswith(today_str()):
            continue
        for p in load_json(f, []):
            total += 1
            used += 1 if p.get("used") else 0
    if total < 10:
        return 0.5, "assumed 50% (fewer than 10 past plans)"
    return used / total, f"{used}/{total} past plans triggered"


def parse_prices(s):
    out = {}
    for part in (s or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().upper()] = float(v)
    return out


def estimate(prices):
    cfg, st, j = config(), state(), journal()
    eq = st["last_equity"]
    if eq is None:
        raise SystemExit("no equity snapshot yet: run tools/state.py snapshot first")
    stats = history_stats(j)
    trig, trig_note = trigger_rate()
    max_new = cfg["risk"]["max_new_entries_per_day"] - st["entries_today"]

    rows, worst, best, expected = [], 0.0, 0.0, 0.0
    for p in j["open"]:
        px = prices.get(p["symbol"], p["entry"])
        down = (px - p["stop"]) * p["qty"]          # + = loss if stopped, - = locked-in gain
        up = (p["target"] - px) * p["qty"]
        r_dollars = max(0.0, (px - p["stop"]) * p["qty"])
        e = stats["expectancy_R"] * r_dollars
        rows.append({"symbol": p["symbol"], "kind": "open", "price_used": px,
                     "loss_if_stopped": round(down, 2), "gain_if_target": round(up, 2)})
        worst += down
        best += max(0.0, up)
        expected += e

    pending = sorted([p for p in plans() if not p["used"]], key=lambda p: -p["risk_dollars"])
    for i, p in enumerate(pending):
        down = p["risk_dollars"]
        up = p["max_qty"] * (p["target"] - p["entry"])
        counts = i < max(0, max_new)                 # only the next N entries can happen today
        rows.append({"symbol": p["symbol"], "kind": "plan" if counts else "plan (over daily entry cap)",
                     "loss_if_stopped": round(down, 2), "gain_if_target": round(up, 2)})
        if counts:
            worst += down
            best += up
            expected += trig * stats["expectancy_R"] * down

    budget = st["day_start_equity"] * cfg["breakers"]["daily_loss_pct"] / 100
    day_pnl = st["last_equity"] - st["day_start_equity"]
    out = {
        "date": today_str(),
        "equity": eq,
        "worst_case": {"dollars": round(-worst, 2), "pct": round(-worst / eq * 100, 2)},
        "best_case": {"dollars": round(best, 2), "pct": round(best / eq * 100, 2)},
        "realistic_best": {"dollars": round(best * cfg["risk"]["target_capture_pct"] / 100, 2),
                           "pct": round(best * cfg["risk"]["target_capture_pct"] / 100 / eq * 100, 2),
                           "note": f"assumes {cfg['risk']['target_capture_pct']}% of each target is captured"},
        "expected": {"dollars": round(expected, 2), "pct": round(expected / eq * 100, 3)},
        "reward_to_risk": round(best / worst, 2) if worst > 0 else None,
        "daily_loss_budget": {"limit_dollars": round(-budget, 2),
                              "used_dollars": round(min(0.0, day_pnl), 2),
                              "left_dollars": round(budget + min(0.0, day_pnl), 2)},
        "basis": {"stats": stats, "plan_trigger_rate": round(trig, 2), "trigger_note": trig_note},
        "positions": rows,
        "note": "Gaps through stops can make a real loss worse than the worst case. "
                "Once the daily loss budget is used up, no new entries are allowed.",
    }
    save_json(os.path.join(OUTLOOK_DIR, today_str() + ".json"), out)
    return out


def review():
    st = state()
    est = load_json(os.path.join(OUTLOOK_DIR, today_str() + ".json"), None)
    if not est:
        raise SystemExit("no estimate saved for today")
    actual = st["last_equity"] - st["day_start_equity"]
    lo, hi = est["worst_case"]["dollars"], est["best_case"]["dollars"]
    return {
        "date": today_str(),
        "estimated_range": [lo, hi],
        "estimated_expected": est["expected"]["dollars"],
        "actual_day_pnl": round(actual, 2),
        "actual_day_pct": round(pct_change(st["day_start_equity"], st["last_equity"]), 2),
        "inside_range": lo - 0.01 <= actual <= hi + 0.01,
        "vs_expected": round(actual - est["expected"]["dollars"], 2),
    }


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("estimate")
    e.add_argument("--prices", default="")
    sub.add_parser("review")
    a = ap.parse_args()
    res = estimate(parse_prices(a.prices)) if a.cmd == "estimate" else review()
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
