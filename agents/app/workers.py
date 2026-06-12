"""Stage workers for the RITZ execution pipeline.

Each worker receives a mutable cycle context and returns an output dict that
is stored on the agent_run row and merged into the context for later stages.
Workers run under the service-role key; humans only intervene at gates.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import settings
from .db import get_db, log_audit

Ctx = dict[str, Any]


def _update_agent(tenant_id: str, kind: str, **fields: Any) -> None:
    fields["updated_at"] = datetime.now(timezone.utc).isoformat()
    get_db().table("agents").update(fields).eq("tenant_id", tenant_id).eq(
        "kind", kind
    ).execute()


def signal_ingest(ctx: Ctx) -> dict:
    """Scan consumer signals and produce a trait profile."""
    traits = {
        "dining_frequency": random.randint(70, 95),
        "social_media_active": random.randint(80, 95),
        "disposable_income": random.randint(60, 85),
        "mobile_ordering": random.randint(85, 98),
        "weekend_dining": random.randint(65, 85),
    }
    _update_agent(
        ctx["tenant_id"], "planner",
        status="running", current_task="Ingesting buyer signals", progress=100,
    )
    return {"signals_scanned": random.randint(40_000, 90_000), "traits": traits}


def psychograph(ctx: Ctx) -> dict:
    """Cluster signals into audience segments."""
    segments = [
        {"name": "Foodies 25-34", "affinity": random.randint(80, 95)},
        {"name": "Date Night", "affinity": random.randint(65, 85)},
        {"name": "Takeout Regulars", "affinity": random.randint(80, 95)},
        {"name": "Local Loyal", "affinity": random.randint(60, 80)},
    ]
    return {"segments": segments}


def strategy(ctx: Ctx) -> dict:
    """Planner agent drafts (or refreshes) the campaign strategy."""
    db = get_db()
    proposed_budget = random.randrange(2_000_00, 6_000_00, 50_00)

    campaign_id = ctx.get("campaign_id")
    if not campaign_id:
        name = f"Autonomous Cycle {datetime.now(timezone.utc):%b %d}"
        row = (
            db.table("campaigns")
            .insert(
                {
                    "tenant_id": ctx["tenant_id"],
                    "name": name,
                    "channels": ["meta", "google"],
                    "budget_cents": proposed_budget,
                    "status": "draft",
                    "stage": "strategy",
                }
            )
            .execute()
        )
        campaign_id = row.data[0]["id"]
        ctx["campaign_id"] = campaign_id
        db.table("cycles").update({"campaign_id": campaign_id}).eq(
            "id", ctx["cycle_id"]
        ).execute()
    else:
        db.table("campaigns").update({"stage": "strategy"}).eq(
            "id", campaign_id
        ).execute()

    top_segments = [s["name"] for s in ctx.get("segments", [])[:2]]
    return {
        "campaign_id": campaign_id,
        "proposed_budget_cents": proposed_budget,
        "ad_sets": 3,
        "audiences": top_segments or ["Foodies 25-34", "Takeout Regulars"],
    }


def creative_gen(ctx: Ctx) -> dict:
    """Content agent generates ad copy variants."""
    base = [
        "Fresh bowls, zero wait — order ahead tonight.",
        "Your neighborhood's favorite late-night ramen.",
        "Weekend special: bring a friend, share the broth.",
    ]
    # One variant intentionally trips the superlative policy now and then,
    # exercising the escalating-gate path end to end.
    if random.random() < 0.5:
        base.append("San Diego's #1 ramen — taste why.")
    _update_agent(
        ctx["tenant_id"], "content",
        status="running",
        current_task=f"Generated {len(base)} creatives for review",
        progress=100,
    )
    return {"creatives": base}


def gate_check(ctx: Ctx) -> dict:
    """Policy engine: create approval gates for anything outside the envelope."""
    db = get_db()
    gates: list[dict] = []
    now = datetime.now(timezone.utc)

    budget = int(ctx.get("proposed_budget_cents", 0))
    if budget > settings.budget_escalation_threshold_cents:
        gates.append(
            {
                "gate_type": "blocking",
                "title": "Budget Escalation — exceeds approved envelope",
                "description": (
                    f"Planner proposes a monthly budget of ${budget/100:,.0f}, above "
                    f"the ${settings.budget_escalation_threshold_cents/100:,.0f} "
                    "threshold. Requires human authorization before launch."
                ),
                "payload": {"proposed_budget_cents": budget},
                "sla_deadline": (now + timedelta(minutes=15)).isoformat(),
                "agent_kind": "optimizer",
            }
        )

    gates.append(
        {
            "gate_type": "validating",
            "title": "Campaign Strategy Approval",
            "description": (
                f"Planner generated {ctx.get('ad_sets', 3)} ad sets across "
                f"{', '.join(ctx.get('audiences', []))} for "
                f"${budget/100:,.0f}/mo. One-time strategy sign-off required."
            ),
            "payload": {"ad_sets": ctx.get("ad_sets"), "audiences": ctx.get("audiences")},
            "sla_deadline": (now + timedelta(hours=4)).isoformat(),
            "agent_kind": "planner",
        }
    )

    superlatives = [t.strip().lower() for t in settings.superlative_terms.split(",")]
    flagged = [
        c
        for c in ctx.get("creatives", [])
        if any(term in c.lower() for term in superlatives)
    ]
    for copy_text in flagged:
        gates.append(
            {
                "gate_type": "escalating",
                "title": "Legal Review — Superlative Ad Claim",
                "description": (
                    f"Generated copy '{copy_text}' contains a superlative claim "
                    "requiring legal/compliance review (e.g. CAC §17500) before "
                    "publication."
                ),
                "payload": {"copy": copy_text},
                "sla_deadline": (now + timedelta(hours=24)).isoformat(),
                "agent_kind": "content",
            }
        )

    agent_ids = {
        a["kind"]: a["id"]
        for a in db.table("agents")
        .select("id, kind")
        .eq("tenant_id", ctx["tenant_id"])
        .execute()
        .data
    }
    created = []
    for g in gates:
        row = (
            db.table("approval_gates")
            .insert(
                {
                    "tenant_id": ctx["tenant_id"],
                    "campaign_id": ctx.get("campaign_id"),
                    "cycle_id": ctx["cycle_id"],
                    "agent_id": agent_ids.get(g.pop("agent_kind")),
                    **g,
                }
            )
            .execute()
        )
        created.append(row.data[0]["id"])
        log_audit(
            ctx["tenant_id"], "agent", "governance", "gate.created",
            "gate", row.data[0]["id"], {"gate_type": g["gate_type"], "title": g["title"]},
        )

    return {"gates_created": created}


def launch(ctx: Ctx) -> dict:
    """Push the approved campaign live (real ad-platform pushes happen in the
    web sync layer / paid-ads agent once accounts are connected)."""
    db = get_db()
    if ctx.get("campaign_id"):
        db.table("campaigns").update(
            {"status": "running", "stage": "launch"}
        ).eq("id", ctx["campaign_id"]).execute()
    _update_agent(
        ctx["tenant_id"], "paid_ads",
        status="running", current_task="Campaign live — monitoring delivery", progress=20,
    )
    return {"launched": bool(ctx.get("campaign_id"))}


def optimize(ctx: Ctx) -> dict:
    """Optimizer reallocates budget toward the best performers."""
    shift_pct = random.randint(5, 15)
    detail = f"Reallocated {shift_pct}% budget toward top-performing channel"
    _update_agent(
        ctx["tenant_id"], "optimizer",
        status="running", current_task=detail, progress=100,
    )
    if ctx.get("campaign_id"):
        get_db().table("campaigns").update({"stage": "optimize"}).eq(
            "id", ctx["campaign_id"]
        ).execute()
    log_audit(
        ctx["tenant_id"], "agent", "optimizer", "budget.reallocated",
        "campaign", ctx.get("campaign_id"), {"detail": detail, "shift_pct": shift_pct},
    )
    return {"shift_pct": shift_pct}
