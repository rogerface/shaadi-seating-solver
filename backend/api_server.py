"""Pure Python stdlib HTTP+CORS API bridge for the Shaadi Seating Solver.

Exposes:
  - GET  /api/scenario : deterministic 42-table, 400-guest scenario + Sharma late RSVP
  - POST /api/solve    : parallel 5-tactic solve (ThreadPoolExecutor) + thermal/audit output
  - POST /api/rsvp     : minimal-disruption Tier 0-2 late RSVP repair + explicit diff

Run with:
  python backend/api_server.py
"""

from __future__ import annotations

import copy
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from authz import VALID_ROLES, authorize_action, get_policy_text  # noqa: E402
from dataset import (  # noqa: E402
    CONFLICT_DISTANCE_METERS,
    HIGH_DRAUGHT_THRESHOLD,
    generate_wedding_dataset,
)
from solver import (  # noqa: E402
    TACTIC_NAMES,
    InfeasibleLayoutError,
    repair_late_rsvp,
    rescue_chilled_elders,
    solve_seating,
    validate_and_prep,
    validate_rsvp_candidate,
)

PORT = int(os.environ.get("PORT", "8000"))

# Compute baseline reference max warmth once from the default 4 active heaters
# so turning off a heater strictly cools its region without brightening other zones.
_BASE_SCENARIO = generate_wedding_dataset(seed=42)


def _raw_warmth_at(tx: float, ty: float, heaters: list[dict[str, Any]]) -> float:
    w = 0.0
    for h in heaters:
        if not h.get("enabled", True):
            continue
        power = float(h.get("power", 1.0))
        if power <= 0.0:
            continue
        dx = tx - float(h["x"])
        dy = ty - float(h["y"])
        w += power / (dx * dx + dy * dy + 4.0)
    return w


def _raw_draught_at(tx: float, ty: float, entrances: list[dict[str, Any]]) -> float:
    d_score = 0.0
    for ent in entrances:
        vx = tx - float(ent["x"])
        vy = ty - float(ent["y"])
        dist_sq = vx * vx + vy * vy
        dist = math.sqrt(dist_sq)
        cos_t = 1.0 if dist < 1e-6 else (vx * float(ent["dir_x"]) + vy * float(ent["dir_y"])) / dist
        if cos_t > 0.0:
            d_score += float(ent.get("intensity", 1.0)) * (cos_t ** 1.5) / (dist_sq + 6.0)
    return d_score


_BASELINE_MAX_WARMTH = max(
    _raw_warmth_at(t["x"], t["y"], _BASE_SCENARIO["heaters"]) for t in _BASE_SCENARIO["tables"]
) or 1.0
_BASELINE_MAX_DRAUGHT = max(
    _raw_draught_at(t["x"], t["y"], _BASE_SCENARIO["entrances"]) for t in _BASE_SCENARIO["tables"]
) or 1.0


def recompute_table_physics(
    tables: list[dict[str, Any]],
    heaters: list[dict[str, Any]],
    entrances: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return updated tables with live warmth_score and draught_score."""
    raw_w = [_raw_warmth_at(float(t["x"]), float(t["y"]), heaters) for t in tables]
    raw_d = [_raw_draught_at(float(t["x"]), float(t["y"]), entrances) for t in tables]
    max_w = max(_BASELINE_MAX_WARMTH, max(raw_w) if raw_w else 0.0)
    max_d = max(_BASELINE_MAX_DRAUGHT, max(raw_d) if raw_d else 0.0)

    updated: list[dict[str, Any]] = []
    for i, tbl in enumerate(tables):
        t_copy = dict(tbl)
        t_copy["warmth_score"] = round(min(1.0, raw_w[i] / max_w), 4)
        t_copy["draught_score"] = round(min(1.0, raw_d[i] / max_d), 4)
        t_copy["is_high_draught"] = t_copy["draught_score"] >= HIGH_DRAUGHT_THRESHOLD
        updated.append(t_copy)
    return updated


def _normalize_assignment(raw_assign: dict[Any, Any]) -> dict[int, int]:
    return {int(k): int(v) for k, v in raw_assign.items()}


def compute_metrics_and_audit(
    tables: list[dict[str, Any]],
    families: list[dict[str, Any]],
    heaters: list[dict[str, Any]],
    assignment: dict[int, int] | None,
    runtime_ms: float = 0.0,
    previous_assignment: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Compute KPIs, conflict lines, occupancy stats, and human-readable audit log."""
    tbl_by_id = {int(t["id"]): t for t in tables}
    fam_by_id = {int(f["id"]): f for f in families}
    total_cap = sum(int(t["capacity"]) for t in tables)

    # Conflict pairs
    conflict_lines: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for fid, fam in fam_by_id.items():
        for cid in fam.get("hard_conflict_ids", ()):
            cid = int(cid)
            if cid not in fam_by_id:
                continue
            pair = (min(fid, cid), max(fid, cid))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            f1 = fam_by_id[pair[0]]
            f2 = fam_by_id[pair[1]]
            t1_id = assignment.get(pair[0]) if assignment else None
            t2_id = assignment.get(pair[1]) if assignment else None
            dist_m = None
            violated = False
            if t1_id is not None and t2_id is not None and t1_id in tbl_by_id and t2_id in tbl_by_id:
                tb1 = tbl_by_id[t1_id]
                tb2 = tbl_by_id[t2_id]
                dist_m = round(math.hypot(float(tb1["x"]) - float(tb2["x"]), float(tb1["y"]) - float(tb2["y"])), 2)
                violated = dist_m <= CONFLICT_DISTANCE_METERS + 1e-6
            conflict_lines.append(
                {
                    "id": f"{pair[0]}-{pair[1]}",
                    "fam1_id": pair[0],
                    "fam1_name": f1["name"],
                    "fam2_id": pair[1],
                    "fam2_name": f2["name"],
                    "table1_id": t1_id,
                    "table2_id": t2_id,
                    "distance_m": dist_m,
                    "violated": violated,
                }
            )

    if not assignment:
        total_req = sum(int(f["size"]) + int(f.get("wheelchair_count", 0)) for f in families)
        return {
            "kpis": {
                "hard_violations": None,
                "warmth_fairness": None,
                "runtime_ms": 0.0,
                "seats_free": total_cap,
                "total_guests": sum(int(f["size"]) for f in families),
                "total_slots_needed": total_req,
            },
            "conflict_lines": conflict_lines,
            "audit_log": [
                {
                    "id": "ready",
                    "label": "Scenario Loaded",
                    "detail": (
                        f"{len(families)} families ({sum(int(f['size']) for f in families)} guests, "
                        f"{sum(int(f.get('wheelchair_count', 0)) for f in families)} wheelchairs) · "
                        f"{len(conflict_lines)} conflict pairs"
                    ),
                    "status": "info",
                }
            ],
        }

    # Count slots, violations, warmth fairness
    used_slots = {tid: 0 for tid in tbl_by_id}
    wc_fams = 0
    wc_ok = 0
    cold3_fams = 0
    cold3_ok = 0
    fairness_num = 0.0
    fairness_den = 0.0

    for fid, fam in fam_by_id.items():
        tid = assignment[fid]
        tbl = tbl_by_id[tid]
        slots = int(fam["size"]) + int(fam.get("wheelchair_count", 0))
        used_slots[tid] += slots

        if int(fam.get("wheelchair_count", 0)) >= 1:
            wc_fams += 1
            if tbl["is_aisle_accessible"]:
                wc_ok += 1

        cold = int(fam.get("cold_sensitivity", 0))
        if cold == 3:
            cold3_fams += 1
            if float(tbl["draught_score"]) < HIGH_DRAUGHT_THRESHOLD:
                cold3_ok += 1

        if cold > 0:
            target_w = 0.22 + 0.11 * cold
            sat = min(1.0, float(tbl["warmth_score"]) / target_w) if target_w > 0 else 1.0
            weight = cold * int(fam["size"])
            fairness_num += weight * sat
            fairness_den += weight

    cap_over = sum(max(0, used_slots[tid] - int(tbl["capacity"])) for tid, tbl in tbl_by_id.items())
    conf_viol = sum(1 for c in conflict_lines if c["violated"])
    hard_violations = cap_over + (wc_fams - wc_ok) + (cold3_fams - cold3_ok) + conf_viol
    warmth_fairness = round(100.0 * fairness_num / fairness_den, 1) if fairness_den > 0 else 100.0
    total_used_slots = sum(used_slots.values())
    seats_free = total_cap - total_used_slots

    min_conf_dist = min((c["distance_m"] for c in conflict_lines if c["distance_m"] is not None), default=0.0)
    disabled_heaters = [h.get("name", f"Heater {h['id']}") for h in heaters if not h.get("enabled", True)]

    audit_log = [
        {
            "id": "capacity",
            "label": "Capacity & Wheelchairs",
            "detail": f"{total_used_slots}/{total_cap} arc-slots used ({seats_free} free) · {cap_over} overages",
            "status": "pass" if cap_over == 0 else "fail",
        },
        {
            "id": "aisle",
            "label": "Wheelchair Aisles",
            "detail": f"{wc_ok}/{wc_fams} wheelchair families on aisle-accessible tables",
            "status": "pass" if wc_ok == wc_fams else "fail",
        },
        {
            "id": "draught",
            "label": "Elder Draught Safety",
            "detail": f"{cold3_ok}/{cold3_fams} cold-sensitivity=3 elder families clear of entrances",
            "status": "pass" if cold3_ok == cold3_fams else "fail",
        },
        {
            "id": "conflicts",
            "label": "Feud Separation (> 4.0m)",
            "detail": (
                f"{len(conflict_lines) - conf_viol}/{len(conflict_lines)} conflict pairs separated "
                f"(min {min_conf_dist:.2f}m)"
            ),
            "status": "pass" if conf_viol == 0 else "fail",
        },
    ]

    if disabled_heaters:
        rescued_cold = 0
        if previous_assignment:
            for fid, fam in fam_by_id.items():
                if int(fam.get("cold_sensitivity", 0)) >= 2 and previous_assignment.get(fid) != assignment.get(fid):
                    rescued_cold += 1
        rescue_suffix = f" · {rescued_cold} elder/sensitive families shifted to warmer zones" if previous_assignment else ""
        audit_log.append(
            {
                "id": "heater_outage",
                "label": "Heater Outage Rescue",
                "detail": f"Off: {', '.join(disabled_heaters)}{rescue_suffix}",
                "status": "warn",
            }
        )

    return {
        "kpis": {
            "hard_violations": hard_violations,
            "warmth_fairness": warmth_fairness,
            "runtime_ms": round(runtime_ms, 2),
            "seats_free": seats_free,
            "total_guests": sum(int(f["size"]) for f in families),
            "total_slots_used": total_used_slots,
        },
        "conflict_lines": conflict_lines,
        "audit_log": audit_log,
    }


class ShaadiAPIHandler(BaseHTTPRequestHandler):
    """CORS-enabled REST handler for scenario, 5-tactic parallel solve, and RSVP repair."""

    protocol_version = "HTTP/1.1"

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-User-Role")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        return json.loads(raw.decode("utf-8"))

    def log_message(self, format: str, *args: Any) -> None:
        # Clean concise stdout logging
        sys.stdout.write(f"[api_server] {self.address_string()} - {format % args}\n")
        sys.stdout.flush()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.split("?")[0] == "/api/scenario":
            base = copy.deepcopy(_BASE_SCENARIO)
            heaters = [{**h, "enabled": True} for h in base["heaters"]]
            tables = recompute_table_physics(base["tables"], heaters, base["entrances"])
            metrics = compute_metrics_and_audit(tables, base["families"], heaters, None)
            self._send_json(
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
            return

        if self.path.split("?")[0] == "/api/policies":
            self._send_json(
                200,
                {
                    "policies": get_policy_text(),
                    "roles": list(VALID_ROLES),
                },
            )
            return

        if self.path.split("?")[0] == "/api/health":
            self._send_json(200, {"status": "ok"})
            return

        self._send_json(404, {"error": f"Unknown endpoint: {self.path}"})

    def do_POST(self) -> None:
        path = self.path.split("?")[0]
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
            return

        if path == "/api/solve":
            self._handle_solve(body)
        elif path == "/api/rsvp":
            self._handle_rsvp(body)
        elif path == "/api/rescue-elders":
            self._handle_rescue_elders(body)
        elif path == "/api/validate-rsvp":
            self._handle_validate_rsvp(body)
        elif path == "/api/heaters/toggle":
            self._handle_toggle_heater(body)
        else:
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

    def _enforce_cedar(self, action: str) -> dict[str, Any] | None:
        role = self.headers.get("X-User-Role")
        authz = authorize_action(role, action)
        if not authz["allowed"]:
            self._send_json(403, {"error": authz["reason"], "cedar": authz})
            return None
        return authz

    def _handle_toggle_heater(self, body: dict[str, Any]) -> None:
        authz = self._enforce_cedar("toggle_heater")
        if authz is None:
            return
        base = copy.deepcopy(_BASE_SCENARIO)
        heaters = body.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
        entrances = body.get("entrances") or base["entrances"]
        raw_tables = body.get("tables") or base["tables"]
        tables = recompute_table_physics(raw_tables, heaters, entrances)
        self._send_json(200, {"cedar": authz, "tables": tables, "heaters": heaters})

    def _handle_solve(self, body: dict[str, Any]) -> None:
        authz = self._enforce_cedar("solve_layout")
        if authz is None:
            return
        base = copy.deepcopy(_BASE_SCENARIO)
        heaters = body.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
        entrances = body.get("entrances") or base["entrances"]
        raw_tables = body.get("tables") or base["tables"]
        families = body.get("families") or base["families"]
        seed = int(body.get("seed", 42))
        prev_assign = (
            _normalize_assignment(body["previous_assignment"])
            if body.get("previous_assignment")
            else None
        )

        tables = recompute_table_physics(raw_tables, heaters, entrances)
        problem_ds = {
            "tables": tables,
            "heaters": heaters,
            "entrances": entrances,
            "families": families,
        }

        t_wall_start = time.perf_counter()
        try:
            compiled = validate_and_prep(problem_ds)
        except InfeasibleLayoutError as exc:
            self._send_json(400, {"error": str(exc), "error_type": "InfeasibleLayoutError"})
            return

        # Run all 5 tactics in parallel to mirror AWS Step Functions Parallel workers
        with ThreadPoolExecutor(max_workers=len(TACTIC_NAMES)) as pool:
            futures = [
                pool.submit(solve_seating, problem_ds, tactic, seed, compiled)
                for tactic in TACTIC_NAMES
            ]
            results = [fut.result() for fut in futures]

        wall_ms = (time.perf_counter() - t_wall_start) * 1000.0
        winner = min(results, key=lambda r: (r["hard_violations"], r["soft_penalty"], r["runtime_ms"]))
        win_assign = _normalize_assignment(winner["assignment"])

        leaderboard = [
            {
                "tactic": r["tactic"],
                "runtime_ms": r["runtime_ms"],
                "hard_violations": r["hard_violations"],
                "soft_penalty": r["soft_penalty"],
                "tables_used": r["tables_used"],
                "is_winner": r["tactic"] == winner["tactic"],
            }
            for r in sorted(results, key=lambda x: (x["hard_violations"], x["soft_penalty"]))
        ]

        metrics = compute_metrics_and_audit(
            tables,
            families,
            heaters,
            win_assign,
            runtime_ms=wall_ms,
            previous_assignment=prev_assign,
        )

        self._send_json(
            200,
            {
                "tables": tables,
                "heaters": heaters,
                "families": families,
                "assignment": {str(k): v for k, v in win_assign.items()},
                "winner": {
                    "tactic": winner["tactic"],
                    "runtime_ms": winner["runtime_ms"],
                    "wall_runtime_ms": round(wall_ms, 2),
                    "hard_violations": winner["hard_violations"],
                    "soft_penalty": winner["soft_penalty"],
                },
                "tactics": leaderboard,
                "cedar": authz,
                **metrics,
            },
        )

    def _handle_rsvp(self, body: dict[str, Any]) -> None:
        authz = self._enforce_cedar("repair_rsvp")
        if authz is None:
            return
        base = copy.deepcopy(_BASE_SCENARIO)
        heaters = body.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
        entrances = body.get("entrances") or base["entrances"]
        raw_tables = body.get("tables") or base["tables"]
        families = body.get("families") or base["families"]
        late_family = body.get("late_family") or base["late_rsvp_family"]

        if not body.get("assignment"):
            self._send_json(400, {"error": "Current assignment is required before adding a late RSVP."})
            return

        current_assign = _normalize_assignment(body["assignment"])
        tables = recompute_table_physics(raw_tables, heaters, entrances)
        problem_ds = {
            "tables": tables,
            "heaters": heaters,
            "entrances": entrances,
            "families": families,
        }

        precheck = validate_rsvp_candidate(problem_ds, late_family)
        if not precheck["feasible"]:
            self._send_json(422, {**precheck, "error": precheck["reason"], "cedar": authz})
            return

        try:
            repair = repair_late_rsvp(problem_ds, current_assign, late_family)
        except InfeasibleLayoutError as exc:
            self._send_json(422, {"feasible": False, "code": "INFEASIBLE_CONSTRAINTS", "reason": str(exc), "error": str(exc)})
            return

        augmented_families = list(families) + [late_family]
        new_assign = _normalize_assignment(repair["assignment"])
        diff = dict(repair["diff"])
        diff["tier_used"] = diff["tier"]

        metrics = compute_metrics_and_audit(
            tables,
            augmented_families,
            heaters,
            new_assign,
            runtime_ms=repair["runtime_ms"],
        )

        self._send_json(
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

    def _handle_rescue_elders(self, body: dict[str, Any]) -> None:
        authz = self._enforce_cedar("repair_rsvp")
        if authz is None:
            return
        base = copy.deepcopy(_BASE_SCENARIO)
        heaters = body.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
        entrances = body.get("entrances") or base["entrances"]
        raw_tables = body.get("tables") or base["tables"]
        families = body.get("families") or base["families"]

        if not body.get("assignment"):
            self._send_json(400, {"error": "Current assignment is required before rescuing elders."})
            return

        current_assign = _normalize_assignment(body["assignment"])
        tables = recompute_table_physics(raw_tables, heaters, entrances)
        problem_ds = {
            "tables": tables,
            "heaters": heaters,
            "entrances": entrances,
            "families": families,
        }

        try:
            rescue = rescue_chilled_elders(problem_ds, current_assign)
        except InfeasibleLayoutError as exc:
            self._send_json(400, {"error": str(exc), "error_type": "InfeasibleLayoutError"})
            return

        new_assign = _normalize_assignment(rescue["assignment"])
        metrics = compute_metrics_and_audit(
            tables,
            families,
            heaters,
            new_assign,
            runtime_ms=rescue["runtime_ms"],
            previous_assignment=current_assign,
        )

        self._send_json(
            200,
            {
                "tables": tables,
                "heaters": heaters,
                "families": families,
                "assignment": {str(k): v for k, v in new_assign.items()},
                "diff": rescue["diff"],
                "runtime_ms": rescue["runtime_ms"],
                "hard_violations": rescue["hard_violations"],
                "cedar": authz,
                **metrics,
            },
        )

    def _handle_validate_rsvp(self, body: dict[str, Any]) -> None:
        base = copy.deepcopy(_BASE_SCENARIO)
        heaters = body.get("heaters") or [{**h, "enabled": True} for h in base["heaters"]]
        entrances = body.get("entrances") or base["entrances"]
        raw_tables = body.get("tables") or base["tables"]
        families = body.get("families") or base["families"]
        late_family = body.get("late_family") or {
            "id": len(families),
            "name": "Baraat VIP Party (+12)",
            "size": 12,
            "wheelchair_count": 1,
            "cold_sensitivity": 2,
            "family_side": "vip",
            "is_locked": True,
            "hard_conflict_ids": [],
            "soft_affinity_ids": [],
        }

        tables = recompute_table_physics(raw_tables, heaters, entrances)
        problem_ds = {
            "tables": tables,
            "heaters": heaters,
            "entrances": entrances,
            "families": families,
        }
        result = validate_rsvp_candidate(problem_ds, late_family)
        self._send_json(200, result)


def run_server(port: int = PORT) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), ShaadiAPIHandler)
    print(f"Shaadi Seating Solver API listening on http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down API server...")
        server.server_close()


if __name__ == "__main__":
    run_server()
