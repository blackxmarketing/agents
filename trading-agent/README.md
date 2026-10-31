# Claude trading agent kit (Windows + Robinhood)

This kit runs Claude Code on your PC on a fixed schedule. It is connected to your Robinhood agent account and follows the rulebook in `CLAUDE.md`. Every Robinhood call goes through `tools/risk_gate.py`, a code-level check the agent can't override. It blocks any order that breaks the size, loss, account or instrument rules.

> Educational tool, not financial advice. Automated trading can lose money quickly, including through bugs, bad data, or outages. Only fund the agent account with money you can afford to lose.

## Start here: shadow mode, then live

The kit ships in **shadow mode**: the agent runs the full schedule on real Robinhood quotes, but every order is paper-filled by the risk gate and nothing reaches Robinhood. Paper results live in `data/shadow/`, separate from live data. This is the rulebook's Stage 1, and it's free. No Alpaca account is needed.

**Account size matters.** Sizing is whole shares, from the stop: at ladder step 1, a grade-A trade risks 0.25% of equity, and a position is capped at 15%. On a **$150** account that's $0.38 of risk and $22.50 per position, so almost every plan is rejected as "under 1 share". Roughly:

| Live equity | What the rules allow at step 1 |
| --- | --- |
| $150 | Effectively nothing |
| ~$2,000 | 1–2 shares of $50–150 stocks; most large caps and SPY/QQQ are still too big |
| $5,000+ | Works as designed on most liquid names |

So paper-trade at the size you plan to fund: set `shadow.paper_start_equity` in `config.json` (default $5,000). Don't switch to live until the account holds about that much and the scorecard passes.

**Going live** (only after 30+ paper trades and 100% rule compliance):
1. Fund the agent account, set `"mode": "auto"` in `config.json`.
2. Leave Robinhood trade approvals **on** for the first live trades (rulebook Stage 2) and approve them from your phone.
3. When you're satisfied, turn approvals off in the Robinhood app to run fully autonomous. No tool can change that setting; only you can.

## Email notifications

`tools/notify.py` runs after every scheduled run (the agent itself can't send email). It emails you the daily journal and weekly reports, any failed run, each breaker or kill-switch trip (once per day), and a warning if the risk gate shows no activity after the PLAN run.

Set it up once, in PowerShell (Gmail / Google Workspace shown; any SMTP server works):
1. Create an app password: Google Account → Security → 2-Step Verification → App passwords. (If you're on Google Workspace and the option is missing, your admin has disabled app passwords; use another SMTP provider.)
2. Run, filling in your values, then open a new PowerShell window:
   ```
   setx AGENT_EMAIL_TO "you@example.com"
   setx AGENT_SMTP_USER "you@example.com"
   setx AGENT_SMTP_PASSWORD "your-16-char-app-password"
   ```
   Optional: `AGENT_SMTP_HOST` (default smtp.gmail.com), `AGENT_SMTP_PORT` (default 587).
3. Test: `python tools\notify.py test`

## What runs when (your PC's local time, Mountain)

| Time | Run | Can trade? |
| --- | --- | --- |
| 6:45am | PLAN: global signals gate, regime, calendar, scan, register plans | No |
| 8:00am | ENTRY | Buys from today's plans only |
| 10:30am | MANAGE | Exits and stop moves only |
| 12:30pm | ENTRY | Buys from today's plans only |
| 1:45pm | CLOSE | Exits only |
| 2:30pm | JOURNAL | No |
| Sun 4:00pm | WEEKLY review | No |

## One-time setup

1. **Install:**
   - **Python 3.10+** from python.org. Tick "Add python.exe to PATH" during install.
   - **Git for Windows.** Claude Code needs it.
   - **Claude Code**, following the Windows instructions at docs.claude.com.
   - Check that `python --version` and `claude --version` both work in a new PowerShell window.
2. **Unzip** this kit to a fixed folder, for example `C:\TradingAgent`.
3. **Robinhood:** in the app, open Agentic and create and fund the dedicated agent account.
4. **Connect Robinhood to Claude Code**, from PowerShell:
   ```
   claude mcp add robinhood-trading --transport http --scope user https://agent.robinhood.com/mcp/trading
   cd C:\TradingAgent
   claude
   ```
   Inside Claude, type `/mcp`, select **robinhood-trading** and sign in. Then ask: "list my accounts with get_accounts". Copy the agent account's `account_number`.
5. **Edit `config.json`:** paste the account number into `account_number`. Leave `mode` as `"shadow"` and set `shadow.paper_start_equity` (see "Start here" above).
6. **Test the guardrails:** `python tests\test_gate.py` should end with `24/24 checks passed`, and `python tests\test_shadow.py` with `33/33 checks passed`.
7. **Do a manual dry run** at any time of day: `powershell -ExecutionPolicy Bypass -File run_session.ps1 -RunType PLAN`. Then read `reports\` and `logs\`.
   **Important:** `logs\gate.log` must now contain `READ mcp__robinhood-trading__...` lines. If it's empty, the risk gate hook isn't running, most likely because `python` isn't on PATH. Claude Code lets a call through when a hook crashes, so don't schedule anything until those lines appear.
8. **Fully automatic orders:** Robinhood asks you to approve agent orders until **you** turn trade approvals off for the agent account in the Robinhood app. No tool can change that setting. Leave approvals on to approve each order from your phone.
9. **Turn on the schedule**, from PowerShell in the kit folder:
   ```
   powershell -ExecutionPolicy Bypass -File schedule_tasks.ps1
   ```
   Your PC needs to be on and you need to be signed in during market hours. Wake timers must be allowed in Power Options for the 6:45am run to wake it.

## Controls

- **Pause buying immediately:** create an empty file named `STOP` in the kit folder. Exits and journaling still run. Delete the file to resume.
- **Remove the schedule:** `powershell -ExecutionPolicy Bypass -File schedule_tasks.ps1 -Remove`
- **Kill switch (8% drawdown):** the agent drops to exits-only and stays there. Only you can reset it, after reviewing the rules: `python tools\state.py reset-kill --confirm`. The ladder restarts at step 1.
- **Check status any time:** `python tools\state.py status` and `python tools\journal.py summary`
- **Review what was blocked:** `logs\gate.log` lists every allowed and denied order with the reason.

## What the risk gate enforces in code

- It runs on every Robinhood connector the agent can see: the `robinhood-trading` server from step 4, and the claude.ai Robinhood connector if that's also enabled. It **fails closed**: if the gate itself errors (bad config, corrupt state), the call is blocked.
- In shadow mode, `place_equity_order` never reaches Robinhood. Buys that pass every live check become paper fills.
- One account only. Long stocks and ETFs only. Options, crypto, exercising and shorting are blocked.
- A buy must match a plan registered today through `tools/plan.py`. The plan computes the maximum shares from the Fibonacci ladder step × setup grade × global gate, with a 1.25% risk cap.
- Limit-order entries only. No chasing more than 0.5% above the planned entry. Entries only between 8:00am and 12:35pm local time, on market days.
- At most 2 entries a day and 4 open positions. Total open risk 2% or less. Each position 15% or less, each sector 30% or less, and at least 25% cash.
- Breakers: day -1.5%, week -4%, 3 losses in a row, day +3% (protect the gain), walk-away (giving back half of the day's peak gain once the day was up 0.3% or more), -8% drawdown (kill switch). Setup A needs a planned 2R or more.
- Stops can only move up. Sells are limited to positions in the journal.

## Known limits

- The Robinhood sign-in can expire. If runs start failing, check `logs\` and repeat step 4's `/mcp` sign-in.
- The global-signal scoring and setup reading are done by Claude, so they're judgment calls within rules. Sizing and limits are not.
- Each run uses Claude usage on your plan, roughly 7 runs a weekday.
- Update `market_holidays` in `config.json` every December.
- Check the scorecard in the rulebook doc after every 50 trades.
- Paper fills are optimistic: limit buys fill immediately, and stops fill at the stop minus 0.05% with no gaps. Expect live results to be somewhat worse.
