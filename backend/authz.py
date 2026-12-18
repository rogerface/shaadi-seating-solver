"""AWS Cedar authorization layer for the Shaadi Seating Solver API.

Evaluates incoming requests against backend/policies/seating.cedar using cedarpy.
"""

from __future__ import annotations

import os
import re
from typing import Any

from cedarpy import is_authorized

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
POLICY_PATH = os.path.join(_THIS_DIR, "policies", "seating.cedar")

VALID_ROLES = ("LeadPlanner", "FamilyHost", "VenueUsher")
VALID_ACTIONS = ("solve_layout", "repair_rsvp", "toggle_heater", "unlock_elder_table")

_ROLE_ALIASES = {
    "leadplanner": "LeadPlanner",
    "lead planner": "LeadPlanner",
    "lead_planner": "LeadPlanner",
    "familyhost": "FamilyHost",
    "family host": "FamilyHost",
    "family_host": "FamilyHost",
    "venueusher": "VenueUsher",
    "venue usher": "VenueUsher",
    "venue_usher": "VenueUsher",
}

_ACTION_REASONS = {
    ("FamilyHost", "toggle_heater"): "FamilyHost is forbidden from toggling heaters to protect elders from cold.",
    ("FamilyHost", "solve_layout"): "FamilyHost cannot run a full tent reset/solve; only late-RSVP minimal repair is permitted.",
    ("FamilyHost", "unlock_elder_table"): "FamilyHost cannot unlock elder/VIP tables.",
    ("VenueUsher", "solve_layout"): "VenueUsher is view-only and cannot trigger layout solving.",
    ("VenueUsher", "repair_rsvp"): "VenueUsher is view-only and cannot modify seating for late RSVPs.",
    ("VenueUsher", "toggle_heater"): "VenueUsher is view-only and cannot toggle patio heaters.",
    ("VenueUsher", "unlock_elder_table"): "VenueUsher is view-only and cannot unlock elder tables.",
}


def get_policy_text() -> str:
    """Return raw Cedar policy source from backend/policies/seating.cedar."""
    with open(POLICY_PATH, "r", encoding="utf-8") as fh:
        return fh.read()


def _parse_policy_id_map(policy_text: str) -> dict[str, str]:
    """Map Cedar default policy0..policyN IDs to @id('...') annotations if present."""
    annotations = re.findall(r'@id\("([^"]+)"\)\s*(?:permit|forbid)\s*\(', policy_text)
    return {f"policy{idx}": name for idx, name in enumerate(annotations)}


def normalize_role(role: str | None) -> str:
    """Normalize X-User-Role header value, defaulting to LeadPlanner."""
    if not role or not role.strip():
        return "LeadPlanner"
    cleaned = role.strip()
    if cleaned in VALID_ROLES:
        return cleaned
    return _ROLE_ALIASES.get(cleaned.lower(), cleaned)


def authorize_action(
    role: str | None,
    action: str,
    resource: str = "wedding-tent",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate (role, action, resource) using cedarpy.is_authorized."""
    norm_role = normalize_role(role)
    policy_text = get_policy_text()
    id_map = _parse_policy_id_map(policy_text)

    request = {
        "principal": f'Role::"{norm_role}"',
        "action": f'Action::"{action}"',
        "resource": f'Floorplan::"{resource}"',
        "context": context or {},
    }
    entities = [
        {"uid": {"type": "Role", "id": r}, "attrs": {}, "parents": []}
        for r in VALID_ROLES
    ] + [
        {"uid": {"type": "Floorplan", "id": resource}, "attrs": {}, "parents": []}
    ]

    result = is_authorized(request, policy_text, entities)
    raw_reasons = list(getattr(result.diagnostics, "reasons", ()) or ())
    policy_ids = [id_map.get(str(pid), str(pid)) for pid in raw_reasons]
    errors = [str(e) for e in (getattr(result.diagnostics, "errors", ()) or ())]

    allowed = bool(result.allowed) and norm_role in VALID_ROLES
    decision = "ALLOW" if allowed else "DENY"

    if allowed:
        reason = f"{norm_role} is permitted to execute '{action}'."
    elif norm_role not in VALID_ROLES:
        reason = f"Unknown role '{norm_role}'; denied by Cedar default-deny."
    elif errors:
        reason = f"Cedar policy evaluation error: {'; '.join(errors)}"
    else:
        reason = _ACTION_REASONS.get(
            (norm_role, action),
            f"{norm_role} is denied for '{action}' ({', '.join(policy_ids) or 'default-deny'}).",
        )

    return {
        "allowed": allowed,
        "decision": decision,
        "policy_ids": policy_ids,
        "role": norm_role,
        "action": action,
        "reason": reason,
    }
