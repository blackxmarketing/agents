"""Shared helpers for the trading agent kit. Standard library only."""
import json
import math
import os
from datetime import datetime, date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")


def _mode():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("mode", "shadow")


# Shadow (paper) mode keeps its own state, journal and plans, so paper results never
# leak into the live account's breakers, peak equity or size ladder.
MODE = _mode()
DATA_DIR = os.path.join(ROOT, "data") if MODE == "auto" else os.path.join(ROOT, "data", "shadow")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
JOURNAL_PATH = os.path.join(DATA_DIR, "journal.json")
PLANS_DIR = os.path.join(DATA_DIR, "plans")
GATE_LOG = os.path.join(ROOT, "logs", "gate.log")
STOP_FILE = os.path.join(ROOT, "STOP")


def now():
    fake = os.environ.get("AGENT_FAKE_NOW")  # for tests/test_gate.py only
    return datetime.fromisoformat(fake) if fake else datetime.now()


def today_str(d=None):
    return (d or now()).strftime("%Y-%m-%d")


def week_id(d=None):
    y, w, _ = (d or now()).isocalendar()
    return f"{y}-W{w:02d}"


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def config():
    return load_json(CONFIG_PATH, {})


DEFAULT_STATE = {
    "start_equity": None,
    "peak_equity": None,
    "last_equity": None,
    "last_cash": None,
    "last_snapshot": None,
    "day": None,
    "day_start_equity": None,
    "day_peak_equity": None,
    "week": None,
    "week_start_equity": None,
    "ladder_step": 1,
    "last_stepup_equity": None,
    "trades_at_step": 0,
    "ladder_dropped_at_peak": None,
    "consecutive_losses": 0,
    "entries_today": 0,
    "killed": False,
    "kill_reason": None,
}


def state():
    s = dict(DEFAULT_STATE)
    s.update(load_json(STATE_PATH, {}))
    return s


def save_state(s):
    save_json(STATE_PATH, s)


def journal():
    return load_json(JOURNAL_PATH, {"open": [], "closed": []})


def save_journal(j):
    save_json(JOURNAL_PATH, j)


def plans_path(d=None):
    return os.path.join(PLANS_DIR, today_str(d) + ".json")


def plans(d=None):
    return load_json(plans_path(d), [])


def save_plans(p, d=None):
    save_json(plans_path(d), p)


def risk_pct_for(cfg, st, grade, gate):
    r = cfg["risk"]
    step = max(1, min(st["ladder_step"], len(r["ladder_units"])))
    units = r["ladder_units"][step - 1]
    pct = r["unit_pct"] * units * r["grade_mult"][grade] * gate
    return min(pct, r["max_risk_pct"])


def pct_change(a, b):
    """Percent change from a to b."""
    if not a:
        return 0.0
    return (b - a) / a * 100.0


def breaker_status(cfg, st):
    """Return a list of tripped breakers (strings). Empty list = clear."""
    b = cfg["breakers"]
    tripped = []
    eq = st["last_equity"]
    if st["killed"]:
        tripped.append(f"KILL SWITCH: {st['kill_reason']}")
    if eq is None:
        tripped.append("no equity snapshot yet")
        return tripped
    day_chg = pct_change(st["day_start_equity"], eq)
    week_chg = pct_change(st["week_start_equity"], eq)
    if day_chg <= -b["daily_loss_pct"]:
        tripped.append(f"daily loss {day_chg:.2f}% <= -{b['daily_loss_pct']}%")
    if week_chg <= -b["weekly_loss_pct"]:
        tripped.append(f"weekly loss {week_chg:.2f}% <= -{b['weekly_loss_pct']}%")
    if st["consecutive_losses"] >= b["consecutive_losses"]:
        tripped.append(f"{st['consecutive_losses']} losses in a row")
    if day_chg >= b["daily_profit_stop_pct"]:
        tripped.append(f"daily profit stop: up {day_chg:.2f}% today, protect the green day")
    # Walk-away rule: gave back half (or more) of today's peak gain
    peak = st.get("day_peak_equity") or st["day_start_equity"]
    peak_gain = (peak or 0) - (st["day_start_equity"] or 0)
    if (st["day_start_equity"] and peak_gain > 0
            and peak_gain / st["day_start_equity"] * 100 >= b["giveback_min_peak_gain_pct"]
            and (peak - eq) >= peak_gain * b["giveback_pct"] / 100):
        tripped.append(f"walk-away: gave back {(peak - eq) / peak_gain * 100:.0f}% of today's "
                       f"peak gain (${peak_gain:,.0f}) - done for the day")
    return tripped


def floor_shares(x):
    return int(math.floor(x + 1e-9))


# ---- Journal records (shared by journal.py, the risk gate's shadow fills and shadow.py) ----

def find_open_pos(j, sym):
    return next((p for p in j["open"] if p["symbol"] == sym.upper()), None)


def journal_open(j, sym, qty, entry, stop, setup, grade, sector, target=None):
    sym = sym.upper()
    if find_open_pos(j, sym):
        raise ValueError(f"{sym} already open in journal")
    j["open"].append({
        "symbol": sym, "qty": qty, "orig_qty": qty, "entry": entry,
        "stop": stop, "init_stop": stop, "setup": setup, "grade": grade,
        "sector": sector, "opened": now().isoformat(timespec="seconds"), "realized": 0.0,
        "target": target if target else entry + 2 * (entry - stop),
    })


def journal_partial(j, sym, qty, exit_price):
    p = find_open_pos(j, sym)
    if not p:
        raise ValueError(f"no open position for {sym} in journal")
    if qty >= p["qty"]:
        raise ValueError("use close for the full position")
    p["realized"] += (exit_price - p["entry"]) * qty
    p["qty"] -= qty
    return p


def journal_close(j, sym, exit_price, rules_followed, note=""):
    """Close a position, record R, and update the loss streak and ladder trade count."""
    p = find_open_pos(j, sym)
    if not p:
        raise ValueError(f"no open position for {sym} in journal")
    j["open"].remove(p)
    pnl = p["realized"] + (exit_price - p["entry"]) * p["qty"]
    r1 = (p["entry"] - p["init_stop"]) * p["orig_qty"]
    r_mult = pnl / r1 if r1 > 0 else 0.0
    rec = dict(p, exit=exit_price, closed=now().isoformat(timespec="seconds"), pnl=round(pnl, 2),
               r=round(r_mult, 2), rules_followed=rules_followed, note=note)
    j["closed"].append(rec)
    save_journal(j)
    st = state()
    st["trades_at_step"] += 1
    st["consecutive_losses"] = st["consecutive_losses"] + 1 if pnl < 0 else 0
    save_state(st)
    return rec, st
