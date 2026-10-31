"""Claude Code PreToolUse hook. Runs before EVERY Robinhood tool call.

Exit 0  = allow the call.
Exit 2  = block the call; the reason on stderr is shown to the agent.

This is code, not a prompt: the agent cannot talk its way past it.

Fails CLOSED: Claude Code lets a call through if a hook crashes with any exit code other
than 2, so every unexpected error here is converted into a block (exit 2).

Shadow mode: place_equity_order is NEVER passed to Robinhood. A buy that passes every
live check is recorded as a paper fill in the shadow journal instead, and paper sells and
stops update that journal. The call is then blocked with a "SHADOW" message.
"""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from common import (config, state, save_state, journal, save_journal, plans, save_plans, now,
                        today_str, breaker_status, find_open_pos, journal_open, journal_partial,
                        journal_close, GATE_LOG, STOP_FILE)
except BaseException as e:  # bad config/state at import time must also block, not allow
    print(f"RISK GATE ERROR - call blocked for safety: {type(e).__name__}: {e}", file=sys.stderr)
    sys.exit(2)

READ_ONLY_PREFIXES = ("get_", "search", "preview_", "review_", "run_scan", "mark_alerts_read")
NEVER_ALLOWED = (
    "place_option_order", "place_crypto_order", "exercise_option", "cancel_option_exercise",
    "review_option_order", "preview_crypto_order",
)
# Watchlist/alert/scan/chart housekeeping is harmless; let it through.
HOUSEKEEPING_PREFIXES = ("add_", "remove_", "create_", "update_", "delete_", "follow_",
                         "unfollow_", "set_legend")


def log(line):
    os.makedirs(os.path.dirname(GATE_LOG), exist_ok=True)
    with open(GATE_LOG, "a", encoding="utf-8") as f:
        f.write(f"{now().isoformat(timespec='seconds')} {line}\n")


def deny(reason, tool, ti):
    log(f"DENY {tool} {json.dumps(ti)} :: {reason}")
    print(f"RISK GATE BLOCKED THIS ORDER: {reason}", file=sys.stderr)
    sys.exit(2)


def allow(tool, ti, note=""):
    log(f"ALLOW {tool} {json.dumps(ti)} {note}")
    sys.exit(0)


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def in_window(cfg, t):
    hm = t.strftime("%H:%M")
    return any(a <= hm <= b for a, b in cfg["entry_windows_local"])


def check_buy(cfg, st, ti, tool):
    r = cfg["risk"]
    t = now()
    sym = (ti.get("symbol") or "").upper()

    if os.path.exists(STOP_FILE):
        deny("STOP file present in the kit folder - buys disabled by owner", tool, ti)
    if t.weekday() >= 5 or today_str() in cfg["market_holidays"]:
        deny("market closed today", tool, ti)
    if not in_window(cfg, t):
        deny(f"outside entry windows {cfg['entry_windows_local']} (local time)", tool, ti)

    snap = st["last_snapshot"]
    if not snap:
        deny("no equity snapshot - run tools/state.py snapshot first", tool, ti)
    age_min = (t - datetime.fromisoformat(snap)).total_seconds() / 60
    if age_min > cfg["snapshot_max_age_minutes"]:
        deny(f"equity snapshot is {age_min:.0f} min old - refresh it first", tool, ti)

    tripped = breaker_status(cfg, st)
    if tripped:
        deny("breakers tripped: " + "; ".join(tripped), tool, ti)
    if st["entries_today"] >= r["max_new_entries_per_day"]:
        deny(f"already {st['entries_today']} new entries today (max {r['max_new_entries_per_day']})", tool, ti)

    if ti.get("dollar_amount"):
        deny("dollar_amount orders not allowed - use whole-share quantity", tool, ti)
    if ti.get("type") != "limit":
        deny("entries must be limit orders", tool, ti)
    qty, limit = f(ti.get("quantity")), f(ti.get("limit_price"))
    if not qty or qty <= 0 or qty != int(qty):
        deny("quantity must be a whole number of shares", tool, ti)
    if not limit:
        deny("limit_price required", tool, ti)

    p_all = plans()
    plan = next((p for p in p_all if p["symbol"] == sym and not p["used"]), None)
    if not plan:
        deny(f"no unused plan for {sym} registered today - run tools/plan.py add first", tool, ti)
    if qty > plan["max_qty"]:
        deny(f"quantity {qty:.0f} > plan max {plan['max_qty']}", tool, ti)
    if limit > plan["entry"] * (1 + r["entry_price_tolerance_pct"] / 100):
        deny(f"limit {limit} is more than {r['entry_price_tolerance_pct']}% above planned entry {plan['entry']}", tool, ti)
    if limit <= plan["stop"]:
        deny("limit is at or below the planned stop", tool, ti)

    j = journal()
    if any(p["symbol"] == sym for p in j["open"]):
        deny(f"{sym} already open - no adding or averaging down", tool, ti)
    if len(j["open"]) >= r["max_open_positions"]:
        deny(f"{len(j['open'])} positions open (max {r['max_open_positions']})", tool, ti)

    equity, cash = st["last_equity"], st["last_cash"] or 0
    open_risk = sum(max(0.0, (p["entry"] - p["stop"]) * p["qty"]) for p in j["open"])
    new_risk = (limit - plan["stop"]) * qty
    if open_risk + new_risk > equity * r["max_total_open_risk_pct"] / 100:
        deny(f"total open risk would be ${open_risk + new_risk:,.0f} > {r['max_total_open_risk_pct']}% of equity", tool, ti)

    cost = qty * limit
    if cost > equity * r["max_position_pct"] / 100:
        deny(f"position ${cost:,.0f} > {r['max_position_pct']}% of equity", tool, ti)
    if cash - cost < equity * r["min_cash_pct"] / 100:
        deny(f"would leave cash below the {r['min_cash_pct']}% floor", tool, ti)
    sector_cost = sum(p["entry"] * p["qty"] for p in j["open"] if p["sector"] == plan["sector"])
    if sector_cost + cost > equity * r["max_sector_pct"] / 100:
        deny(f"sector '{plan['sector']}' would exceed {r['max_sector_pct']}% of equity", tool, ti)

    # Passed. Consume the plan and count the entry.
    plan["used"] = True
    save_plans(p_all)
    st["entries_today"] += 1
    save_state(st)
    return plan, int(qty), limit, new_risk


def check_sell(cfg, ti, tool):
    sym = (ti.get("symbol") or "").upper()
    j = journal()
    pos = next((p for p in j["open"] if p["symbol"] == sym), None)
    if not pos:
        deny(f"no open {sym} position in journal - short selling is not allowed "
             f"(if you hold it, journal it first)", tool, ti)
    qty = f(ti.get("quantity"))
    if ti.get("dollar_amount") or qty is None:
        deny("sells must use a share quantity", tool, ti)
    if qty > pos["qty"] + 1e-9:
        deny(f"sell qty {qty} > journaled position {pos['qty']}", tool, ti)
    if ti.get("type") in ("stop_market", "stop_limit"):
        sp = f(ti.get("stop_price"))
        if sp is not None and sp < pos["stop"] - 1e-9:
            deny(f"stop {sp} is below the journaled stop {pos['stop']} - stops are never widened", tool, ti)
    return pos, qty


def shadow_buy(cfg, st, ti, tool):
    plan, qty, limit, risk = check_buy(cfg, st, ti, tool)
    j = journal()
    journal_open(j, plan["symbol"], qty, limit, plan["stop"], plan["setup"], plan["grade"],
                 plan["sector"], plan["target"])
    save_journal(j)
    shadow_deny(f"paper BUY {qty} {plan['symbol']} @ {limit} filled and journaled "
                f"(stop {plan['stop']}, target {plan['target']}, risk ${risk:,.2f}). "
                f"Do NOT run journal.py open. Next: place the stop_market sell at {plan['stop']} "
                f"so the paper stop is recorded.", tool, ti)


def shadow_sell(cfg, ti, tool):
    pos, qty = check_sell(cfg, ti, tool)
    sym, typ = pos["symbol"], ti.get("type")
    if typ in ("stop_market", "stop_limit"):
        sp = f(ti.get("stop_price"))
        if sp is None:
            deny("stop orders need stop_price", tool, ti)
        j = journal()
        find_open_pos(j, sym)["stop"] = sp
        save_journal(j)
        shadow_deny(f"paper stop for {sym} recorded at {sp}. Do NOT run journal.py stop.", tool, ti)
    if typ != "limit":
        deny("in shadow mode, exits must be limit orders so the paper fill has a price", tool, ti)
    px = f(ti.get("limit_price"))
    if not px:
        deny("limit_price required", tool, ti)
    j = journal()
    if qty < pos["qty"] - 1e-9:
        p = journal_partial(j, sym, qty, px)
        save_journal(j)
        shadow_deny(f"paper SELL {qty:g} {sym} @ {px} filled, {p['qty']:g} left. "
                    f"Do NOT run journal.py partial.", tool, ti)
    rec, _ = journal_close(j, sym, px, "Y", "shadow limit exit")
    shadow_deny(f"paper SELL {qty:g} {sym} @ {px} filled, position closed "
                f"(P&L ${rec['pnl']:,.2f}, {rec['r']}R). Do NOT run journal.py close.", tool, ti)


def shadow_deny(msg, tool, ti):
    """Exit 2 so the real order never reaches Robinhood, with a message that it was paper-filled."""
    log(f"SHADOW {tool} {json.dumps(ti)} :: {msg}")
    print(f"SHADOW MODE (not an error, no real order was sent): {msg}", file=sys.stderr)
    sys.exit(2)


def main():
    try:
        event = json.load(sys.stdin)
    except Exception:
        print("risk gate could not read hook input", file=sys.stderr)
        sys.exit(2)

    tool_full = event.get("tool_name", "")
    tool = tool_full.split("__")[-1]
    ti = event.get("tool_input", {}) or {}
    cfg, st = config(), state()

    if any(tool.startswith(n) for n in NEVER_ALLOWED):
        deny("options, crypto and exercises are disabled for this agent", tool_full, ti)

    acct = cfg.get("account_number")
    if "account_number" in ti and acct and ti["account_number"] != acct:
        deny("wrong account - this agent may only touch the configured agent account", tool_full, ti)

    if tool.startswith(READ_ONLY_PREFIXES):
        log(f"READ {tool_full}")  # heartbeat: proves the hook is wired up
        sys.exit(0)

    if tool == "place_equity_order":
        mh = ti.get("market_hours", "regular_hours")
        if mh != "regular_hours":
            deny("regular-hours orders only", tool_full, ti)
        side = (ti.get("side") or "").lower()
        live = cfg.get("mode") == "auto"
        if side == "buy":
            if not live:
                shadow_buy(cfg, st, ti, tool_full)  # always exits 2
            plan, qty, limit, risk = check_buy(cfg, st, ti, tool_full)
            allow(tool_full, ti, f"plan={plan['setup']}/{plan['grade']} risk=${risk:,.0f}")
        elif side == "sell":
            if not live:
                shadow_sell(cfg, ti, tool_full)  # always exits 2
            check_sell(cfg, ti, tool_full)
            allow(tool_full, ti, "sell")
        deny("side must be buy or sell", tool_full, ti)
        return

    if tool in ("cancel_equity_order", "decline_trade_approval"):
        if cfg.get("mode") != "auto":
            shadow_deny("nothing to cancel in shadow mode (paper orders fill or are skipped "
                        "immediately)", tool_full, ti)
        allow(tool_full, ti, "cancel/decline")

    if tool.startswith(HOUSEKEEPING_PREFIXES):
        sys.exit(0)

    deny(f"tool '{tool}' is not on the agent's allow list", tool_full, ti)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # fail closed: any crash blocks the call
        try:
            log(f"DENY (gate error) {type(e).__name__}: {e}")
        except Exception:
            pass
        print(f"RISK GATE ERROR - call blocked for safety: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
