"""Deterministic dataset generator for the Shaadi Seating Solver.

Generates a realistic 400-guest Indian winter wedding across 42 round tables
with 4 patio heaters/bonfires, 2 draughty tent entrances, ~90 atomic families,
6-8 wheelchair guests, 6 pairs of feuding uncles, bride/groom/VIP/friend groups,
plus the Sharma late-RSVP test case and impossible fail-fast scenarios.
"""

from __future__ import annotations

import copy
import math
import random
from typing import Any

HIGH_DRAUGHT_THRESHOLD = 0.50
CONFLICT_DISTANCE_METERS = 4.0
DEFAULT_TABLE_CAPACITY = 10


def _compute_thermal_and_draught(
    tables: list[dict[str, Any]],
    heaters: list[dict[str, float]],
    entrances: list[dict[str, float]],
) -> None:
    """Populate normalized warmth_score and draught_score on each table in-place."""
    raw_warmth: list[float] = []
    raw_draught: list[float] = []

    for tbl in tables:
        tx, ty = tbl["x"], tbl["y"]

        # Inverse-square falloff from heaters/bonfires
        w = 0.0
        for h in heaters:
            dx = tx - h["x"]
            dy = ty - h["y"]
            dist_sq = dx * dx + dy * dy
            w += h["power"] / (dist_sq + 4.0)
        raw_warmth.append(w)

        # Directional cone falloff from open tent entrances
        d_score = 0.0
        for ent in entrances:
            vx = tx - ent["x"]
            vy = ty - ent["y"]
            dist_sq = vx * vx + vy * vy
            dist = math.sqrt(dist_sq)
            if dist < 1e-6:
                cos_theta = 1.0
            else:
                cos_theta = (vx * ent["dir_x"] + vy * ent["dir_y"]) / dist
            if cos_theta > 0.0:
                d_score += ent["intensity"] * (cos_theta ** 1.5) / (dist_sq + 6.0)
        raw_draught.append(d_score)

    max_w = max(raw_warmth) if raw_warmth else 1.0
    max_d = max(raw_draught) if raw_draught else 1.0
    if max_w <= 0.0:
        max_w = 1.0
    if max_d <= 0.0:
        max_d = 1.0

    for i, tbl in enumerate(tables):
        tbl["warmth_score"] = round(raw_warmth[i] / max_w, 4)
        tbl["draught_score"] = round(raw_draught[i] / max_d, 4)
        tbl["is_high_draught"] = tbl["draught_score"] >= HIGH_DRAUGHT_THRESHOLD


def _generate_tables() -> tuple[list[dict[str, Any]], list[dict[str, float]], list[dict[str, float]]]:
    """Create 42 round tables (7x6 with main cross aisles), 4 heaters, 2 entrances."""
    # Columns: 3 on west side (3.6m apart), 5.2m central aisle, 4 on east side (3.6m apart)
    col_xs = [4.0, 7.6, 11.2, 16.4, 20.0, 23.6, 27.2]
    # Rows: 3 on south side (3.5m apart), 5.0m horizontal aisle, 3 on north side (3.5m apart)
    row_ys = [3.5, 7.0, 10.5, 15.5, 19.0, 22.5]

    heaters = [
        {"id": 0, "name": "Bonfire West-South", "x": 5.8, "y": 5.25, "power": 1.0},
        {"id": 1, "name": "Heater East-South", "x": 21.8, "y": 5.25, "power": 1.1},
        {"id": 2, "name": "Heater West-North", "x": 5.8, "y": 20.75, "power": 1.0},
        {"id": 3, "name": "Bonfire East-North", "x": 21.8, "y": 20.75, "power": 0.95},
    ]

    entrances = [
        {
            "id": 0,
            "name": "Main West Gate",
            "x": 0.5,
            "y": 13.0,
            "dir_x": 1.0,
            "dir_y": 0.0,
            "intensity": 1.2,
        },
        {
            "id": 1,
            "name": "North-East Garden Flap",
            "x": 29.8,
            "y": 1.2,
            "dir_x": -0.45,
            "dir_y": 0.893,
            "intensity": 1.0,
        },
    ]

    tables: list[dict[str, Any]] = []
    tid = 0
    for r_idx, y in enumerate(row_ys):
        for c_idx, x in enumerate(col_xs):
            # Tables bordering the main central vertical aisle (cols 2, 3)
            # or central horizontal aisle inner bays are aisle-accessible
            is_aisle = (c_idx in (2, 3)) or (r_idx in (2, 3) and c_idx in (1, 4))
            tables.append(
                {
                    "id": tid,
                    "name": f"T-{tid + 1:02d}",
                    "x": x,
                    "y": y,
                    "capacity": DEFAULT_TABLE_CAPACITY,
                    "is_aisle_accessible": is_aisle,
                    "warmth_score": 0.0,
                    "draught_score": 0.0,
                    "is_high_draught": False,
                }
            )
            tid += 1

    _compute_thermal_and_draught(tables, heaters, entrances)
    return tables, heaters, entrances


_FAMILY_SURNAMES = [
    "Kapoor", "Verma", "Malhotra", "Singhania", "Patel", "Mehta", "Chatterjee",
    "Iyer", "Nair", "Reddy", "Joshi", "Kulkarni", "Gupta", "Agarwal", "Bansal",
    "Chopra", "Bhatia", "Khanna", "Deshmukh", "Rao", "Bose", "Sengupta",
    "Tiwari", "Mishra", "Saxena", "Trivedi", "Jain", "Shah", "Parekh", "Menon",
    "Pillai", "Krishnan", "Subramanian", "Choudhary", "Thakur", "Rajput", "Yadav",
    "Pandey", "Dubey", "Chauhan", "Solanki", "Rathore", "Vyas", "Hegde", "Shetty",
    "Kamath", "Pai", "Gokhale", "Phadke", "Bhosale", "More", "Shinde", "Pawar",
    "Jadhav", "Gaikwad", "Salunkhe", "Kadam", "Ahluwalia", "Bedi", "Gill",
    "Grewal", "Sandhu", "Sidhu", "Brar", "Dhillon", "Randhawa", "Virk", "Bajaj",
    "Goel", "Garg", "Mittal", "Jindal", "Singhal", "Rastogi", "Tandon", "Anand",
    "Kohli", "Sethi", "Luthra", "Oberoi", "Nanda", "Grover", "Sabharwal", "Arneja",
    "Dua", "Kakkar", "Khurana", "Trehan", "Bhalla", "Sood",
]


def generate_wedding_dataset(seed: int = 42) -> dict[str, Any]:
    """Generate a deterministic 400-guest Indian winter wedding problem instance.

    Returns a dictionary containing:
      - tables (42 round tables, capacity 10 each)
      - heaters (4)
      - entrances (2)
      - families (90 atomic families totaling 400 guests)
      - late_rsvp_family (Sharma family: 6 guests, 1 wheelchair, uncle conflict)
      - metadata (counts and thresholds)
    """
    rng = random.Random(seed)
    tables, heaters, entrances = _generate_tables()

    num_families = 90
    target_guests = 400

    # Generate 90 family sizes in [2, 8] summing to exactly 400
    # Balanced distribution including couples (2) and small groups (3) alongside
    # medium/joint families (4-8) so 407 initial slots and 414 post-RSVP slots pack cleanly.
    size_choices = [2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 7, 8]
    sizes = [rng.choice(size_choices) for _ in range(num_families)]
    diff = target_guests - sum(sizes)
    while diff != 0:
        idx = rng.randrange(num_families)
        if diff > 0 and sizes[idx] < 8:
            step = min(diff, 8 - sizes[idx])
            sizes[idx] += step
            diff -= step
        elif diff < 0 and sizes[idx] > 2:
            step = min(-diff, sizes[idx] - 2)
            sizes[idx] -= step
            diff += step

    # Build family side labels: ~36 bride, ~36 groom, ~8 vip, ~10 friends
    sides = (
        ["bride"] * 36
        + ["groom"] * 36
        + ["vip"] * 8
        + ["friends"] * 10
    )
    rng.shuffle(sides)

    # Assign 6 wheelchair families totaling 7 wheelchair guests (within 6-8 spec)
    # Keep wheelchair family effective slots <= 8 so aisle tables pack cleanly
    candidate_wc = [i for i, s in enumerate(sizes) if s <= 6]
    rng.shuffle(candidate_wc)
    wc_indices = candidate_wc[:6]
    wheelchair_map: dict[int, int] = {}
    for k, fid in enumerate(wc_indices):
        if k == 0 and sizes[fid] <= 6:
            wheelchair_map[fid] = 2  # 2 wheelchairs in one family -> total 7 WCs
        else:
            wheelchair_map[fid] = 1

    # Assign cold sensitivity (0-3). 11 families at level 3 (grandparents & infants).
    cold_sensitivities = [0] * num_families
    non_wc = [i for i in range(num_families) if i not in wheelchair_map]
    rng.shuffle(non_wc)

    # Include 2 wheelchair families as elder grandparents (cold_sensitivity == 3)
    # plus 9 non-wheelchair grandparent/infant families => 11 total cold_sensitivity == 3
    cold3_ids = set(wc_indices[:2] + non_wc[:9])
    for fid in cold3_ids:
        cold_sensitivities[fid] = 3

    remaining = [i for i in range(num_families) if i not in cold3_ids]
    rng.shuffle(remaining)
    for fid in remaining[:18]:
        cold_sensitivities[fid] = 2
    for fid in remaining[18:43]:
        cold_sensitivities[fid] = 1

    # Locked families: VIPs and elder grandparents (high churn penalty, avoided in Tier 1/2 moves)
    is_locked = [
        (sides[i] == "vip") or (cold_sensitivities[i] == 3 and i not in wc_indices[1:2])
        for i in range(num_families)
    ]
    # Keep a healthy pool of unlocked small flexible families (size <= 3, cold <= 1)
    for i in range(num_families):
        if sizes[i] <= 3 and cold_sensitivities[i] <= 1 and sides[i] != "vip":
            is_locked[i] = False

    # 6 pairs of feuding uncles (12 distinct families, symmetric hard conflicts)
    # Prefer non-VIP, medium-sized bride/groom families so uncle names make narrative sense
    uncle_candidates = [
        i for i in range(num_families)
        if sides[i] in ("bride", "groom") and i not in cold3_ids and i not in wheelchair_map
    ]
    rng.shuffle(uncle_candidates)
    feuding_pairs = [
        (uncle_candidates[2 * k], uncle_candidates[2 * k + 1]) for k in range(6)
    ]

    hard_conflicts: list[set[int]] = [set() for _ in range(num_families)]
    for u1, u2 in feuding_pairs:
        hard_conflicts[u1].add(u2)
        hard_conflicts[u2].add(u1)

    # Soft affinities: college friend cliques + bride/groom cousin clusters
    soft_affinities: list[set[int]] = [set() for _ in range(num_families)]
    friend_ids = [i for i, s in enumerate(sides) if s == "friends"]
    for group_start in range(0, len(friend_ids), 3):
        grp = friend_ids[group_start : group_start + 3]
        for a in grp:
            for b in grp:
                if a != b:
                    soft_affinities[a].add(b)

    bride_non_uncle = [i for i, s in enumerate(sides) if s == "bride" and not hard_conflicts[i]]
    groom_non_uncle = [i for i, s in enumerate(sides) if s == "groom" and not hard_conflicts[i]]
    for cluster_pool in (bride_non_uncle[:8], groom_non_uncle[:8]):
        for idx in range(0, len(cluster_pool) - 1, 2):
            a, b = cluster_pool[idx], cluster_pool[idx + 1]
            soft_affinities[a].add(b)
            soft_affinities[b].add(a)

    # Build family records
    surnames = list(_FAMILY_SURNAMES)
    rng.shuffle(surnames)
    uncle_set = {u for pair in feuding_pairs for u in pair}

    families: list[dict[str, Any]] = []
    for i in range(num_families):
        base_name = surnames[i % len(surnames)]
        if sides[i] == "friends":
            label = f"{base_name} (College Friends)"
        elif i in uncle_set:
            label = f"{base_name} Uncle Family"
        elif cold_sensitivities[i] == 3 and sides[i] != "vip":
            label = f"{base_name} Elders"
        elif sides[i] == "vip":
            label = f"{base_name} (VIP)"
        else:
            label = f"{base_name} Family"

        families.append(
            {
                "id": i,
                "name": label,
                "size": sizes[i],
                "wheelchair_count": wheelchair_map.get(i, 0),
                "cold_sensitivity": cold_sensitivities[i],
                "family_side": sides[i],
                "is_locked": is_locked[i],
                "hard_conflict_ids": sorted(hard_conflicts[i]),
                "soft_affinity_ids": sorted(soft_affinities[i]),
            }
        )

    # Hard Late-RSVP Test Case:
    # Sharma family: 6 guests, 1 wheelchair (7 effective slots!), conflicts with an existing uncle
    target_uncle_id = feuding_pairs[0][0]
    cousin_id = bride_non_uncle[0] if bride_non_uncle else 0
    late_rsvp_family = {
        "id": num_families,
        "name": "Sharma Family (Late RSVP)",
        "size": 6,
        "wheelchair_count": 1,
        "cold_sensitivity": 2,
        "family_side": "bride",
        "is_locked": False,
        "hard_conflict_ids": [target_uncle_id],
        "soft_affinity_ids": [cousin_id],
    }

    return {
        "tables": tables,
        "heaters": heaters,
        "entrances": entrances,
        "families": families,
        "late_rsvp_family": late_rsvp_family,
        "metadata": {
            "seed": seed,
            "total_tables": len(tables),
            "total_capacity": sum(t["capacity"] for t in tables),
            "total_families": len(families),
            "total_guests": sum(f["size"] for f in families),
            "total_wheelchairs": sum(f["wheelchair_count"] for f in families),
            "feuding_uncle_pairs": feuding_pairs,
            "high_draught_threshold": HIGH_DRAUGHT_THRESHOLD,
            "conflict_distance_meters": CONFLICT_DISTANCE_METERS,
        },
    }


def make_impossible_seat_overflow(dataset: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy where effective seats + wheelchair slots exceed tent capacity."""
    bad = copy.deepcopy(dataset)
    bad["families"].append(
        {
            "id": len(bad["families"]),
            "name": "Overflow Bus Party",
            "size": 10,
            "wheelchair_count": 0,
            "cold_sensitivity": 0,
            "family_side": "friends",
            "is_locked": False,
            "hard_conflict_ids": [],
            "soft_affinity_ids": [],
        }
    )
    bad["families"].append(
        {
            "id": len(bad["families"]),
            "name": "Second Overflow Party",
            "size": 8,
            "wheelchair_count": 0,
            "cold_sensitivity": 0,
            "family_side": "friends",
            "is_locked": False,
            "hard_conflict_ids": [],
            "soft_affinity_ids": [],
        }
    )
    return bad


def make_impossible_wheelchair_shortage(dataset: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy with only 2 aisle-accessible tables for 6+ wheelchair families."""
    bad = copy.deepcopy(dataset)
    kept = 0
    for tbl in bad["tables"]:
        if tbl["is_aisle_accessible"]:
            if kept < 2:
                kept += 1
            else:
                tbl["is_aisle_accessible"] = False
    return bad


def make_impossible_conflict_clique(dataset: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy where a family conflicts with every table's occupants or forms an impossible clique."""
    bad = copy.deepcopy(dataset)
    # Force all 16 aisle-accessible tables' slots to conflict: create 18 mutually conflicting
    # wheelchair families (each needing 1 aisle table, but only 16 aisle tables exist!)
    # Even simpler: create 17 mutually conflicting families all needing cold_sensitivity=3 & wheelchair=1
    # while fewer than 17 aisle+non-draught tables exist.
    bad["families"] = []
    for i in range(18):
        bad["families"].append(
            {
                "id": i,
                "name": f"Feuding VIP Wheelchair {i}",
                "size": 2,
                "wheelchair_count": 1,
                "cold_sensitivity": 3,
                "family_side": "vip",
                "is_locked": True,
                "hard_conflict_ids": [j for j in range(18) if j != i],
                "soft_affinity_ids": [],
            }
        )
    return bad
