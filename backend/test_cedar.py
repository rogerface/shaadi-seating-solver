"""Verification suite for AWS Cedar policy enforcement (backend/authz.py).

Run with:
    .venv\\Scripts\\python.exe backend/test_cedar.py
"""

from __future__ import annotations

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from authz import VALID_ACTIONS, authorize_action, get_policy_text  # noqa: E402


def main() -> None:
    print("=== AWS Cedar Policy Verification ===\n")

    policy_text = get_policy_text()
    assert "LeadPlanner" in policy_text and "FamilyHost" in policy_text and "VenueUsher" in policy_text
    print("[PASS] Loaded backend/policies/seating.cedar")

    # 1. LeadPlanner: ALLOW for all actions
    for action in VALID_ACTIONS:
        res = authorize_action("LeadPlanner", action)
        assert res["allowed"] is True, f"LeadPlanner should be allowed for {action}: {res}"
        assert res["decision"] == "ALLOW"
        assert len(res["policy_ids"]) >= 1, f"Expected policy_ids for {action}: {res}"
        print(f"  [PASS] LeadPlanner | {action:<18} -> {res['decision']} ({res['policy_ids']})")

    # 2. FamilyHost: ALLOW repair_rsvp, DENY toggle_heater / solve_layout / unlock_elder_table
    expected_host = {
        "repair_rsvp": True,
        "toggle_heater": False,
        "solve_layout": False,
        "unlock_elder_table": False,
    }
    for action, exp_allow in expected_host.items():
        res = authorize_action("FamilyHost", action)
        assert res["allowed"] is exp_allow, f"FamilyHost {action} expected {exp_allow}, got {res}"
        exp_dec = "ALLOW" if exp_allow else "DENY"
        assert res["decision"] == exp_dec
        assert len(res["policy_ids"]) >= 1, f"Expected triggering policy_id for FamilyHost {action}: {res}"
        print(f"  [PASS] FamilyHost  | {action:<18} -> {res['decision']} ({res['policy_ids']})")

    # 3. VenueUsher: DENY all mutating actions
    for action in VALID_ACTIONS:
        res = authorize_action("VenueUsher", action)
        assert res["allowed"] is False, f"VenueUsher should be denied for {action}: {res}"
        assert res["decision"] == "DENY"
        assert len(res["policy_ids"]) >= 1, f"Expected triggering policy_id for VenueUsher {action}: {res}"
        print(f"  [PASS] VenueUsher  | {action:<18} -> {res['decision']} ({res['policy_ids']})")

    # 4. Unknown role / default-deny check
    unk = authorize_action("RandomGuest", "solve_layout")
    assert unk["allowed"] is False and unk["decision"] == "DENY"
    print(f"  [PASS] RandomGuest | solve_layout       -> {unk['decision']} (default-deny)")

    print("\nALL CEDAR POLICY TESTS PASSED!")


if __name__ == "__main__":
    main()
