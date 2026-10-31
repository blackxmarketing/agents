"""Email notifications. Run by run_session.ps1 after every run, never by the agent.

Settings come from environment variables (set once with `setx`, see README):
  AGENT_EMAIL_TO        where to send (required to enable email)
  AGENT_SMTP_USER       SMTP login, e.g. your Gmail / Google Workspace address
  AGENT_SMTP_PASSWORD   an app password (NOT your normal password)
  AGENT_SMTP_HOST       default smtp.gmail.com
  AGENT_SMTP_PORT       default 587 (STARTTLS)
  AGENT_NOTIFY_DRYRUN   tests only: path of a file to append emails to instead of sending

Emails sent:
  - JOURNAL / WEEKLY run: the day's or week's report.
  - Any run that exits with an error.
  - A breaker or the kill switch tripping (once per breaker per day).
  - PLAN run with no risk-gate heartbeat in logs/gate.log today (the hook isn't running).

Usage:
  python tools/notify.py after-run --run-type JOURNAL --exit-code 0 --log logs/2026-11-03-JOURNAL.log
  python tools/notify.py test
"""
import argparse
import os
import smtplib
import sys
from email.message import EmailMessage

from common import (MODE, ROOT, GATE_LOG, config, state, save_state, breaker_status, today_str)


def send(subject, body):
    to = os.environ.get("AGENT_EMAIL_TO")
    if not to:
        print("email not configured (AGENT_EMAIL_TO unset), skipping: " + subject)
        return False
    msg = EmailMessage()
    msg["Subject"] = f"[Trading agent{' PAPER' if MODE != 'auto' else ''}] {subject}"
    msg["To"] = to
    msg["From"] = os.environ.get("AGENT_SMTP_USER", to)
    msg.set_content(body)

    dry = os.environ.get("AGENT_NOTIFY_DRYRUN")
    if dry:
        with open(dry, "a", encoding="utf-8") as f:
            f.write(f"SUBJECT: {msg['Subject']}\n{body}\n=====\n")
        return True
    try:
        host = os.environ.get("AGENT_SMTP_HOST", "smtp.gmail.com")
        port = int(os.environ.get("AGENT_SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(os.environ.get("AGENT_SMTP_USER", ""), os.environ.get("AGENT_SMTP_PASSWORD", ""))
            s.send_message(msg)
        print("emailed: " + subject)
        return True
    except Exception as e:  # never let email trouble break a trading run
        print(f"email failed ({type(e).__name__}: {e}): {subject}")
        return False


def read(path, limit=20000):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        return text[-limit:]
    except FileNotFoundError:
        return None


def breaker_alerts():
    st = state()
    tripped = breaker_status(config(), st) if st["last_equity"] is not None else []
    key = today_str()
    sent = st.get("alerted_breakers", {}).get(key, [])
    new = [t for t in tripped if t not in sent]
    if new:
        if send("Breaker tripped: " + new[0][:80],
                "These circuit breakers are now tripped. No new entries until they clear:\n\n- "
                + "\n- ".join(new) + "\n\nKill switch resets are human-only: "
                "python tools/state.py reset-kill --confirm"):
            st["alerted_breakers"] = {key: sent + new}  # keep today only
            save_state(st)


def after_run(run_type, exit_code, log_path):
    day = today_str()
    if exit_code != 0:
        tail = read(log_path, 4000) or "(no log)"
        send(f"{run_type} run failed (exit {exit_code})", f"Last part of {log_path}:\n\n{tail}")

    if run_type == "PLAN":
        gl = read(GATE_LOG, 200000) or ""
        if not any(line.startswith(day) for line in gl.splitlines()):
            send("Risk gate NOT running",
                 f"The PLAN run finished but logs/gate.log has no entries for {day}. "
                 "The risk-gate hook may not be wired up (often: python not on PATH). "
                 "Create a STOP file in the kit folder until this is fixed.")

    if run_type in ("JOURNAL", "WEEKLY"):
        name = "journal" if run_type == "JOURNAL" else "weekly"
        rpt = read(os.path.join(ROOT, "reports", f"{day}-{name}.md"))
        send(f"{run_type.title()} report {day}",
             rpt or f"No reports/{day}-{name}.md was written. Check {log_path}.")

    breaker_alerts()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("after-run")
    r.add_argument("--run-type", required=True)
    r.add_argument("--exit-code", type=int, default=0)
    r.add_argument("--log", default="")
    sub.add_parser("test")
    a = ap.parse_args()
    if a.cmd == "test":
        ok = send("Test email", "If you can read this, trading-agent email notifications work.")
        sys.exit(0 if ok else 1)
    after_run(a.run_type, a.exit_code, a.log)


if __name__ == "__main__":
    main()
