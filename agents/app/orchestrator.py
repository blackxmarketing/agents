"""Cycle state machine.

A cycle walks the seven pipeline stages in order. Every stage execution is
recorded as an agent_run and audit-logged. The gate_check stage may create
approval gates: the cycle then parks in 'gated' status until every gate is
decided. Approval resumes the remaining stages; any denial halts the cycle.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

from . import workers
from .db import get_db, log_audit

log = logging.getLogger("ritz.orchestrator")

# stage name -> (agent kind that performs it, worker)
STAGES: list[tuple[str, str, Callable[[dict], dict]]] = [
    ("signal_ingest", "planner", workers.signal_ingest),
    ("psychograph", "planner", workers.psychograph),
    ("strategy", "planner", workers.strategy),
    ("creative_gen", "content", workers.creative_gen),
    ("gate_check", "planner", workers.gate_check),
    ("launch", "paid_ads", workers.launch),
    ("optimize", "optimizer", workers.optimize),
]

STAGE_INDEX = {name: i for i, (name, _, _) in enumerate(STAGES)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _agent_id(tenant_id: str, kind: str) -> str | None:
    rows = (
        get_db()
        .table("agents")
        .select("id")
        .eq("tenant_id", tenant_id)
        .eq("kind", kind)
        .execute()
        .data
    )
    return rows[0]["id"] if rows else None


def _run_stage(ctx: dict[str, Any], stage: str, kind: str, fn) -> dict:
    db = get_db()
    run = (
        db.table("agent_runs")
        .insert(
            {
                "tenant_id": ctx["tenant_id"],
                "cycle_id": ctx["cycle_id"],
                "agent_id": _agent_id(ctx["tenant_id"], kind),
                "stage": stage,
                "status": "running",
                "detail": f"Executing {stage}",
            }
        )
        .execute()
        .data[0]
    )
    db.table("cycles").update({"stage": stage, "status": "running"}).eq(
        "id", ctx["cycle_id"]
    ).execute()

    try:
        output = fn(ctx) or {}
        ctx.update(output)
        db.table("agent_runs").update(
            {"status": "succeeded", "output": output, "finished_at": _now()}
        ).eq("id", run["id"]).execute()
        log_audit(
            ctx["tenant_id"], "agent", kind, f"stage.{stage}.completed",
            "cycle", ctx["cycle_id"], {k: v for k, v in output.items() if not isinstance(v, list)} ,
        )
        return output
    except Exception as exc:  # noqa: BLE001 — recorded, cycle fails cleanly
        log.exception("stage %s failed", stage)
        db.table("agent_runs").update(
            {"status": "failed", "detail": str(exc), "finished_at": _now()}
        ).eq("id", run["id"]).execute()
        db.table("cycles").update({"status": "failed", "finished_at": _now()}).eq(
            "id", ctx["cycle_id"]
        ).execute()
        raise


def run_cycle(cycle_id: str, start_stage: str = "signal_ingest") -> None:
    """Execute pipeline stages from start_stage onward (blocking; call in a
    background task)."""
    db = get_db()
    cycle = db.table("cycles").select("*").eq("id", cycle_id).execute().data
    if not cycle:
        log.error("cycle %s not found", cycle_id)
        return
    cycle = cycle[0]

    ctx: dict[str, Any] = {
        "cycle_id": cycle_id,
        "tenant_id": cycle["tenant_id"],
        "campaign_id": cycle.get("campaign_id"),
    }

    for stage, kind, fn in STAGES[STAGE_INDEX[start_stage]:]:
        try:
            output = _run_stage(ctx, stage, kind, fn)
        except Exception:
            return

        if stage == "gate_check" and output.get("gates_created"):
            db.table("cycles").update({"status": "gated"}).eq("id", cycle_id).execute()
            db.table("agents").update(
                {"status": "waiting", "current_task": "Awaiting gate approval"}
            ).eq("tenant_id", ctx["tenant_id"]).in_(
                "kind", ["paid_ads", "email"]
            ).execute()
            log.info("cycle %s parked at gate_check (%d gates)",
                     cycle_id, len(output["gates_created"]))
            return

    db.table("cycles").update(
        {"status": "succeeded", "finished_at": _now()}
    ).eq("id", cycle_id).execute()
    log.info("cycle %s completed", cycle_id)


def handle_gate_decision(gate_id: str, decision: str) -> dict:
    """React to a human gate decision recorded by the web app."""
    db = get_db()
    rows = db.table("approval_gates").select("*").eq("id", gate_id).execute().data
    if not rows:
        return {"resumed": False, "reason": "gate not found"}
    gate = rows[0]
    cycle_id = gate.get("cycle_id")
    if not cycle_id:
        return {"resumed": False, "reason": "gate has no cycle"}

    if decision == "denied":
        db.table("cycles").update({"status": "failed", "finished_at": _now()}).eq(
            "id", cycle_id
        ).execute()
        db.table("agents").update(
            {"status": "paused", "current_task": "Halted — gate denied, revising plan"}
        ).eq("tenant_id", gate["tenant_id"]).execute()
        log_audit(
            gate["tenant_id"], "system", "orchestrator", "cycle.halted",
            "cycle", cycle_id, {"gate_id": gate_id},
        )
        return {"resumed": False, "reason": "denied — cycle halted"}

    # Approved: resume only when no sibling gates remain pending.
    pending = (
        db.table("approval_gates")
        .select("id")
        .eq("cycle_id", cycle_id)
        .eq("status", "pending")
        .execute()
        .data
    )
    if pending:
        return {"resumed": False, "reason": f"{len(pending)} gates still pending"}

    log_audit(
        gate["tenant_id"], "system", "orchestrator", "cycle.resumed",
        "cycle", cycle_id, {"after_gate": gate_id},
    )
    run_cycle(cycle_id, start_stage="launch")
    return {"resumed": True}
