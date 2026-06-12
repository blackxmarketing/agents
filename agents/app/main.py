"""RITZ agent-orchestration service.

Run locally:
    cd agents
    python -m venv .venv && .venv\\Scripts\\activate   (Windows)
    pip install -r requirements.txt
    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from .config import settings
from .db import get_db, log_audit
from .orchestrator import handle_gate_decision, run_cycle

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="RITZ Orchestrator",
    description="Agent pipeline state machine behind the RITZ Marketing OS.",
    version="1.0.0",
)


def require_api_key(x_api_key: str = Header(default="")) -> None:
    if x_api_key != settings.orchestrator_api_key:
        raise HTTPException(status_code=401, detail="invalid API key")


class CycleRequest(BaseModel):
    tenant_id: str
    campaign_id: str | None = None


class GateDecision(BaseModel):
    decision: Literal["approved", "denied"]


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "service": "ritz-orchestrator"}


@app.post("/cycles", dependencies=[Depends(require_api_key)], status_code=202)
def start_cycle(req: CycleRequest, background: BackgroundTasks) -> dict:
    """Create a cycle row and execute the pipeline in the background."""
    db = get_db()

    tenant = db.table("tenants").select("id").eq("id", req.tenant_id).execute().data
    if not tenant:
        raise HTTPException(status_code=404, detail="tenant not found")

    active = (
        db.table("cycles")
        .select("id")
        .eq("tenant_id", req.tenant_id)
        .in_("status", ["queued", "running", "gated"])
        .execute()
        .data
    )
    if active:
        raise HTTPException(
            status_code=409,
            detail=f"cycle {active[0]['id']} already in progress for tenant",
        )

    cycle = (
        db.table("cycles")
        .insert(
            {
                "tenant_id": req.tenant_id,
                "campaign_id": req.campaign_id,
                "status": "queued",
            }
        )
        .execute()
        .data[0]
    )
    log_audit(
        req.tenant_id, "system", "orchestrator", "cycle.started",
        "cycle", cycle["id"], {},
    )
    background.add_task(run_cycle, cycle["id"])
    return {"cycle_id": cycle["id"], "status": "queued"}


@app.get("/cycles/{cycle_id}", dependencies=[Depends(require_api_key)])
def get_cycle(cycle_id: str) -> dict:
    db = get_db()
    rows = db.table("cycles").select("*").eq("id", cycle_id).execute().data
    if not rows:
        raise HTTPException(status_code=404, detail="cycle not found")
    runs = (
        db.table("agent_runs")
        .select("stage, status, detail, started_at, finished_at")
        .eq("cycle_id", cycle_id)
        .order("started_at")
        .execute()
        .data
    )
    return {"cycle": rows[0], "runs": runs}


@app.post("/gates/{gate_id}/decision", dependencies=[Depends(require_api_key)])
def gate_decision(
    gate_id: str, body: GateDecision, background: BackgroundTasks
) -> dict:
    """Called by the web app after a human decides a gate. Resuming the
    pipeline can take a while, so it runs in the background."""
    db = get_db()
    rows = (
        db.table("approval_gates")
        .select("id, status, cycle_id")
        .eq("id", gate_id)
        .execute()
        .data
    )
    if not rows:
        raise HTTPException(status_code=404, detail="gate not found")
    if rows[0]["status"] == "pending":
        raise HTTPException(
            status_code=409,
            detail="gate is still pending in the database — decide it first",
        )

    background.add_task(handle_gate_decision, gate_id, body.decision)
    return {"accepted": True}
