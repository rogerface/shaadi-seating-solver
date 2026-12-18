"""AWS Lambda handler entrypoints for AWS SAM / Step Functions / LocalStack.

Maps directly to infra/template.yaml and infra/statemachine.asl.json.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from typing import Any

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from api_server import _BASE_SCENARIO, compute_metrics_and_audit, recompute_table_physics  # noqa: E402
from authz import VALID_ROLES, authorize_action, get_policy_text  # noqa: E402
from solver import InfeasibleLayoutError, repair_late_rsvp, solve_seating, validate_and_prep  # noqa: E402


def _http_response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-User-Role",
        },
        "body": json.dumps(body),
    }


def _extract_role(event: dict[str, Any]) -> str | None:
    headers = event.get("headers") or {}
    for k, v in headers.items():
        if k.lower() == "x-user-role":
            return v
    return event.get("role")


def scenario_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """HTTP GET /api/scenario Lambda handler."""
    base = copy.deepcopy(_BASE_SCENARIO)
    heaters = [{**h, "enabled": True} for h in base["heaters"]]
    tables = recompute_table_physics(base["tables"], heaters, base["entrances"])
    metrics = compute_metrics_and_audit(tables, base["families"], heaters, None)
    return _http_response(
        200,
        {
            "tables": tables,
            "heaters": heaters,
            "entrances": base["entrances"],
            "families": base["families"],
            "late_rsvp_family": base["late_rsvp_family"],
            "metadata": base["metadata"],
            **metrics,
        },
    )


def policies_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """HTTP GET /api/policies Lambda handler."""
    return _http_response(200, {"policies": get_policy_text(), "roles": list(VALID_ROLES)})


def validate_and_prep_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Step Functions pre-solve validator & Cedar check."""
    authz = authorize_action(_extract_role(event), "solve_layout")
    if not authz["allowed"]:
        return {"statusCode": 403, "error": authz["reason"], "cedar": authz}

    base = copy.deepcopy(_BASE_SCENARIO)
    heaters = event.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
    entrances = event.get("entrances") or base["entrances"]
    tables = recompute_table_physics(event.get("tables") or base["tables"], heaters, entrances)
    families = event.get("families") or base["families"]
    dataset = {"tables": tables, "heaters": heaters, "entrances": entrances, "families": families}

    try:
        validate_and_prep(dataset)
    except InfeasibleLayoutError as exc:
        return {"statusCode": 400, "error": str(exc), "error_type": "InfeasibleLayoutError"}

    return {
        "statusCode": 200,
        "dataset": dataset,
        "seed": int(event.get("seed", 42)),
        "previous_assignment": event.get("previous_assignment"),
        "cedar": authz,
    }


def solve_worker_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Step Functions Parallel worker Lambda for a single tactic preset."""
    tactic = event["tactic"]
    dataset = event["dataset"]
    seed = int(event.get("seed", 42))
    return solve_seating(dataset, tactic=tactic, seed=seed)


def pick_best_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Step Functions reducer Lambda selecting the winning 0-violation layout."""
    results = event["results"]
    dataset = event["dataset"]
    prev_assign = event.get("previous_assignment")
    winner = min(results, key=lambda r: (r["hard_violations"], r["soft_penalty"], r["runtime_ms"]))
    win_assign = {int(k): int(v) for k, v in winner["assignment"].items()}
    metrics = compute_metrics_and_audit(
        dataset["tables"],
        dataset["families"],
        dataset["heaters"],
        win_assign,
        runtime_ms=float(winner["runtime_ms"]),
        previous_assignment={int(k): int(v) for k, v in prev_assign.items()} if prev_assign else None,
    )
    return {
        "statusCode": 200,
        "tables": dataset["tables"],
        "heaters": dataset["heaters"],
        "families": dataset["families"],
        "assignment": {str(k): v for k, v in win_assign.items()},
        "winner": winner,
        "tactics": results,
        "cedar": event.get("cedar"),
        **metrics,
    }


def repair_rsvp_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Step Functions & HTTP POST /api/rsvp Lambda for Tier 0-2 minimal-disruption repair."""
    authz = authorize_action(_extract_role(event), "repair_rsvp")
    if not authz["allowed"]:
        return _http_response(403, {"error": authz["reason"], "cedar": authz})

    base = copy.deepcopy(_BASE_SCENARIO)
    heaters = event.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
    entrances = event.get("entrances") or base["entrances"]
    tables = recompute_table_physics(event.get("tables") or base["tables"], heaters, entrances)
    families = event.get("families") or base["families"]
    late_family = event.get("late_family") or base["late_rsvp_family"]
    current_assign = {int(k): int(v) for k, v in (event.get("assignment") or {}).items()}

    dataset = {"tables": tables, "heaters": heaters, "entrances": entrances, "families": families}
    repair = repair_late_rsvp(dataset, current_assign, late_family)
    diff = dict(repair["diff"])
    diff["tier_used"] = diff["tier"]
    augmented_families = list(families) + [late_family]
    new_assign = {int(k): int(v) for k, v in repair["assignment"].items()}
    metrics = compute_metrics_and_audit(
        tables, augmented_families, heaters, new_assign, runtime_ms=repair["runtime_ms"]
    )
    return _http_response(
        200,
        {
            "tables": tables,
            "heaters": heaters,
            "families": augmented_families,
            "assignment": {str(k): v for k, v in new_assign.items()},
            "diff": diff,
            "runtime_ms": repair["runtime_ms"],
            "hard_violations": repair["hard_violations"],
            "cedar": authz,
            **metrics,
        },
    )
