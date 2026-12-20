"""Automated verification suite for Milestone 1 (backend/dataset.py + backend/solver.py).

Run with:
    python backend/test_solver.py
"""

from __future__ import annotations

import ast
import math
import os
import sys
import time

# Ensure backend/ is importable whether invoked from repo root or backend/
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from dataset import (  # noqa: E402
    CONFLICT_DISTANCE_METERS,
    HIGH_DRAUGHT_THRESHOLD,
    generate_wedding_dataset,
    make_impossible_conflict_clique,
    make_impossible_seat_overflow,
    make_impossible_wheelchair_shortage,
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


def audit_assignment_independently(
    tables: list[dict],
    families: list[dict],
    assignment: dict[int, int],
) -> list[str]:
    """Independent from-scratch verifier for all 4 hard rules in SPEC.md."""
    errors: list[str] = []
    tbl_by_id = {int(t["id"]): t for t in tables}
    fam_by_id = {int(f["id"]): f for f in families}

    if set(assignment.keys()) != set(fam_by_id.keys()):
        missing = set(fam_by_id.keys()) - set(assignment.keys())
        extra = set(assignment.keys()) - set(fam_by_id.keys())
        errors.append(f"Family key mismatch: missing={missing}, extra={extra}")
        return errors

    used_slots = {tid: 0 for tid in tbl_by_id}
    for fid, fam in fam_by_id.items():
        tid = assignment[fid]
        if tid not in tbl_by_id:
            errors.append(f"Family {fid} assigned to unknown table {tid}")
            continue
        tbl = tbl_by_id[tid]
        used_slots[tid] += int(fam["size"]) + int(fam.get("wheelchair_count", 0))

        # Hard Rule 2: wheelchair >= 1 must sit at aisle-accessible table
        if fam.get("wheelchair_count", 0) >= 1 and not tbl["is_aisle_accessible"]:
            errors.append(
                f"Wheelchair violation: {fam['name']} (wc={fam['wheelchair_count']}) "
                f"at non-aisle table {tbl['name']}"
            )

        # Hard Rule 3: cold_sensitivity == 3 cannot sit in high-draught table
        if fam.get("cold_sensitivity", 0) == 3 and tbl["draught_score"] >= HIGH_DRAUGHT_THRESHOLD:
            errors.append(
                f"Draught violation: {fam['name']} (cold=3) at high-draught table "
                f"{tbl['name']} (draught={tbl['draught_score']})"
            )

    # Hard Rule 1: capacity >= used + wheelchair arc-slots
    for tid, tbl in tbl_by_id.items():
        if used_slots[tid] > tbl["capacity"]:
            errors.append(
                f"Capacity violation: table {tbl['name']} uses {used_slots[tid]} > {tbl['capacity']}"
            )

    # Hard Rule 4: hard conflicts cannot share a table or sit within 4.0m
    checked_pairs: set[tuple[int, int]] = set()
    for fid, fam in fam_by_id.items():
        t1 = tbl_by_id[assignment[fid]]
        for cid in fam.get("hard_conflict_ids", ()):
            if cid not in fam_by_id:
                continue
            pair = (min(fid, cid), max(fid, cid))
            if pair in checked_pairs:
                continue
            checked_pairs.add(pair)
            t2 = tbl_by_id[assignment[cid]]
            dist = math.hypot(t1["x"] - t2["x"], t1["y"] - t2["y"])
            if dist <= CONFLICT_DISTANCE_METERS + 1e-9:
                errors.append(
                    f"Conflict violation: {fam['name']} ({t1['name']}) vs "
                    f"{fam_by_id[cid]['name']} ({t2['name']}), dist={dist:.2f}m <= {CONFLICT_DISTANCE_METERS}m"
                )

    return errors


def check_pure_stdlib_solver() -> None:
    """Verify backend/solver.py imports only Python standard library modules."""
    solver_path = os.path.join(_THIS_DIR, "solver.py")
    with open(solver_path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=solver_path)

    allowed = set(sys.stdlib_module_names) | {"__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root in allowed, f"Non-stdlib import '{root}' in solver.py!"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root in allowed, f"Non-stdlib import '{root}' in solver.py!"


def main() -> None:
    print("=== Shaadi Seating Solver: Milestone 1 Verification ===\n")

    # 1. Pure stdlib check
    check_pure_stdlib_solver()
    print("[PASS] solver.py uses only Python standard library modules.")

    # 2. Dataset check
    ds = generate_wedding_dataset(seed=42)
    meta = ds["metadata"]
    assert meta["total_tables"] == 42, f"Expected 42 tables, got {meta['total_tables']}"
    assert meta["total_guests"] == 400, f"Expected 400 guests, got {meta['total_guests']}"
    assert 88 <= meta["total_families"] <= 95, f"Unexpected family count: {meta['total_families']}"
    assert 6 <= meta["total_wheelchairs"] <= 8, f"Expected 6-8 wheelchairs, got {meta['total_wheelchairs']}"
    assert len(ds["heaters"]) == 4
    assert len(ds["entrances"]) == 2
    assert len(meta["feuding_uncle_pairs"]) == 6

    sharma = ds["late_rsvp_family"]
    assert sharma["size"] == 6 and sharma["wheelchair_count"] == 1
    assert len(sharma["hard_conflict_ids"]) >= 1
    print(
        f"[PASS] Dataset verified: {meta['total_tables']} tables ({meta['total_capacity']} seats), "
        f"{meta['total_families']} families, {meta['total_guests']} guests, "
        f"{meta['total_wheelchairs']} wheelchairs, 6 feuding uncle pairs."
    )

    # 3. All 5 tactic presets
    print("\n--- Testing 5 Tactic Presets ---")
    results = []
    for tactic in TACTIC_NAMES:
        res = solve_seating(ds, tactic=tactic, seed=42)
        audit_errors = audit_assignment_independently(ds["tables"], ds["families"], res["assignment"])
        assert res["hard_violations"] == 0, f"Tactic {tactic} reported {res['hard_violations']} hard violations"
        assert not audit_errors, f"Tactic {tactic} failed independent audit: {audit_errors[:3]}"
        assert res["runtime_ms"] < 1500.0, f"Tactic {tactic} exceeded 1500 ms ({res['runtime_ms']} ms)"
        results.append(res)
        print(
            f"  [PASS] {tactic:<18} | hard_viol=0 | soft_penalty={res['soft_penalty']:>8.3f} "
            f"| runtime={res['runtime_ms']:>7.2f} ms | tables_used={res['tables_used']}/42"
        )

    best_res = min(results, key=lambda r: (r["hard_violations"], r["soft_penalty"]))
    print(f"  Best tactic: {best_res['tactic']} (soft_penalty={best_res['soft_penalty']:.3f})")

    # 4. Fail-fast impossible checks
    print("\n--- Testing Fail-Fast Validator ---")
    impossible_cases = [
        ("Seat Overflow", make_impossible_seat_overflow(ds)),
        ("Wheelchair Aisle Shortage", make_impossible_wheelchair_shortage(ds)),
        ("Conflict Clique Impossibility", make_impossible_conflict_clique(ds)),
    ]
    for label, bad_ds in impossible_cases:
        t0 = time.perf_counter()
        try:
            validate_and_prep(bad_ds)
            raise AssertionError(f"{label} should have raised InfeasibleLayoutError!")
        except InfeasibleLayoutError as exc:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            msg = str(exc)
            assert len(msg) > 20, "Error message too terse"
            print(f"  [PASS] {label} ({dt_ms:.2f} ms): {msg}")

    # 5. Late RSVP repair (Sharma family: 6 guests, 1 wheelchair, uncle conflict)
    print("\n--- Testing Minimal-Disruption Late RSVP Repair (Sharma Family) ---")
    repair = repair_late_rsvp(ds, best_res["assignment"], sharma)
    augmented_families = ds["families"] + [sharma]
    repair_audit = audit_assignment_independently(ds["tables"], augmented_families, repair["assignment"])
    assert repair["hard_violations"] == 0, f"Late RSVP left {repair['hard_violations']} hard violations"
    assert not repair_audit, f"Late RSVP failed independent audit: {repair_audit[:3]}"

    diff = repair["diff"]
    assert diff["guests_moved"] + diff["guests_untouched"] == meta["total_guests"]
    assert diff["guests_moved"] <= 30, f"Too many guests displaced: {diff['guests_moved']}"
    print(
        f"  [PASS] Late RSVP repaired via Tier {diff['tier']} in {repair['runtime_ms']:.2f} ms "
        f"(hard_viol=0, total_guests={meta['total_guests'] + sharma['size']})"
    )
    print("\n--- Late RSVP Diff ---")
    lf = diff["late_family"]
    print(
        f"  Added   : {lf['family_name']} ({lf['size']} guests, {lf['wheelchair_count']} wheelchair) "
        f"-> Table {lf['to_table'] + 1:02d}"
    )
    if diff["moved_families"]:
        for mv in diff["moved_families"]:
            print(
                f"  Moved   : {mv['family_name']} ({mv['size']} guests) | "
                f"Table {mv['from_table'] + 1:02d} -> Table {mv['to_table'] + 1:02d}"
            )
    else:
        print("  Moved   : (none - direct Tier 0 fit)")
    print(f"  Summary : {diff['guests_moved']} guests moved, {diff['guests_untouched']} guests untouched")

    # Verify Tier 0 direct fit on a small 2-guest late RSVP
    small_late = {
        "id": len(ds["families"]),
        "name": "Mehta Cousin (Late RSVP)",
        "size": 2,
        "wheelchair_count": 0,
        "cold_sensitivity": 0,
        "family_side": "groom",
        "is_locked": False,
        "hard_conflict_ids": [],
        "soft_affinity_ids": [],
    }
    t0_repair = repair_late_rsvp(ds, best_res["assignment"], small_late)
    assert t0_repair["hard_violations"] == 0
    assert t0_repair["diff"]["tier"] == 0 and t0_repair["diff"]["guests_moved"] == 0
    print(
        f"  [PASS] Small Late RSVP direct Tier 0 fit verified "
        f"({t0_repair['runtime_ms']:.2f} ms, 0 guests moved)"
    )

    # 6. Heater-outage minimal-disruption elder rescue
    print("\n--- Testing Heater-Outage Minimal-Disruption Elder Rescue ---")
    import copy
    import math as _math
    outage_ds = copy.deepcopy(ds)
    # Turn off Heater 3 (Bonfire East-North) to chill elders in that quadrant
    outage_heaters = [{**h, "enabled": h["id"] != 3} for h in outage_ds["heaters"]]
    base_max_w = max(
        sum(
            float(h.get("power", 1.0)) / ((t["x"] - h["x"]) ** 2 + (t["y"] - h["y"]) ** 2 + 4.0)
            for h in outage_ds["heaters"]
        )
        for t in outage_ds["tables"]
    )
    for t in outage_ds["tables"]:
        raw_w = sum(
            float(h.get("power", 1.0)) / ((t["x"] - h["x"]) ** 2 + (t["y"] - h["y"]) ** 2 + 4.0)
            for h in outage_heaters
            if h["enabled"]
        )
        t["warmth_score"] = round(min(1.0, raw_w / base_max_w), 4)
    outage_ds["heaters"] = outage_heaters

    rescue = rescue_chilled_elders(outage_ds, best_res["assignment"])
    rescue_audit = audit_assignment_independently(outage_ds["tables"], outage_ds["families"], rescue["assignment"])
    assert rescue["hard_violations"] == 0, f"Elder rescue left {rescue['hard_violations']} hard violations"
    assert not rescue_audit, f"Elder rescue failed independent audit: {rescue_audit[:3]}"
    rdiff = rescue["diff"]
    assert rdiff["chilled_before"] >= 1, "Expected at least 1 chilled elder family when Heater 4 turns off"
    assert rdiff["chilled_after"] == 0, f"Expected all chilled elders rescued, got {rdiff['chilled_after']}"
    assert rdiff["guests_moved"] + rdiff["guests_untouched"] == meta["total_guests"]
    assert rdiff["guests_moved"] <= 60, f"Elder rescue moved too many guests: {rdiff['guests_moved']}"
    print(
        f"  [PASS] Elder rescue in {rescue['runtime_ms']:.2f} ms | "
        f"chilled {rdiff['chilled_before']} -> {rdiff['chilled_after']} | "
        f"{rdiff['guests_moved']} moved, {rdiff['guests_untouched']} untouched | hard_viol=0"
    )

    # 7. Impossible +12 undivided party fail-fast rejection
    print("\n--- Testing Impossible +12 Party Fail-Fast Rejection ---")
    impossible_party = {
        "id": len(ds["families"]),
        "name": "Baraat VIP Party (+12)",
        "size": 12,
        "wheelchair_count": 1,
        "cold_sensitivity": 2,
        "family_side": "vip",
        "is_locked": True,
        "hard_conflict_ids": [],
        "soft_affinity_ids": [],
    }
    precheck = validate_rsvp_candidate(ds, impossible_party)
    assert precheck["feasible"] is False
    assert precheck["code"] == "INFEASIBLE_TABLE_CAPACITY"
    assert "13 arc-slots" in precheck["reason"] and precheck["suggestion"]
    print(f"  [PASS] Fail-fast rejected +12 party: {precheck['code']} — {precheck['reason']}")

    print("\nALL MILESTONE 1 TESTS PASSED!")


if __name__ == "__main__":
    main()
