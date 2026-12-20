"""Pure Python constraint-optimization seating solver for Shaadi Seating Solver.

Strict constraints:
- Uses ONLY Python standard library modules (no numpy, OR-Tools, ML, or LLMs).
- Never splits a family across tables (each family is an atomic unit).
- Uses flat integer arrays and bitmasks in the hot optimization loop.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Any

HIGH_DRAUGHT_THRESHOLD = 0.50
CONFLICT_DISTANCE_METERS = 4.0
AFFINITY_NEAR_DISTANCE_METERS = 6.0

SIDE_TO_INT = {
    "bride": 0,
    "groom": 1,
    "vip": 2,
    "friends": 3,
}

TACTIC_NAMES = (
    "elders_first",
    "conflict_breaker",
    "slow_cool",
    "frequent_reset",
    "side_cohesion",
)


class InfeasibleLayoutError(ValueError):
    """Raised during fail-fast validation when no legal seating plan can exist."""


@dataclass(frozen=True)
class TacticConfig:
    name: str
    seed_mode: str
    sa_iters: int
    t_start: float
    t_end: float
    reset_patience: int
    p_relocate: float
    p_swap_1_1: float
    p_swap_1_2: float
    w_warmth: float
    w_draught_soft: float
    w_affinity: float
    w_side: float
    rng_offset: int


TACTIC_PRESETS: dict[str, TacticConfig] = {
    "elders_first": TacticConfig(
        name="elders_first",
        seed_mode="elders_first",
        sa_iters=14000,
        t_start=6.0,
        t_end=0.05,
        reset_patience=2800,
        p_relocate=0.32,
        p_swap_1_1=0.45,
        p_swap_1_2=0.23,
        w_warmth=14.0,
        w_draught_soft=5.0,
        w_affinity=4.0,
        w_side=2.5,
        rng_offset=101,
    ),
    "conflict_breaker": TacticConfig(
        name="conflict_breaker",
        seed_mode="conflict_breaker",
        sa_iters=14000,
        t_start=7.5,
        t_end=0.05,
        reset_patience=2400,
        p_relocate=0.25,
        p_swap_1_1=0.40,
        p_swap_1_2=0.35,
        w_warmth=8.0,
        w_draught_soft=3.0,
        w_affinity=4.5,
        w_side=2.5,
        rng_offset=202,
    ),
    "slow_cool": TacticConfig(
        name="slow_cool",
        seed_mode="default",
        sa_iters=18000,
        t_start=10.0,
        t_end=0.02,
        reset_patience=3000,
        p_relocate=0.30,
        p_swap_1_1=0.45,
        p_swap_1_2=0.25,
        w_warmth=9.0,
        w_draught_soft=3.5,
        w_affinity=5.0,
        w_side=3.0,
        rng_offset=303,
    ),
    "frequent_reset": TacticConfig(
        name="frequent_reset",
        seed_mode="default",
        sa_iters=14000,
        t_start=6.5,
        t_end=0.05,
        reset_patience=1200,
        p_relocate=0.30,
        p_swap_1_1=0.45,
        p_swap_1_2=0.25,
        w_warmth=9.0,
        w_draught_soft=3.5,
        w_affinity=5.0,
        w_side=3.0,
        rng_offset=404,
    ),
    "side_cohesion": TacticConfig(
        name="side_cohesion",
        seed_mode="side_cohesion",
        sa_iters=14000,
        t_start=6.5,
        t_end=0.05,
        reset_patience=2800,
        p_relocate=0.30,
        p_swap_1_1=0.48,
        p_swap_1_2=0.22,
        w_warmth=7.5,
        w_draught_soft=2.5,
        w_affinity=9.5,
        w_side=7.5,
        rng_offset=505,
    ),
}


class CompiledProblem:
    """Flat integer-array and bitmask representation for the hot optimization loop."""

    __slots__ = (
        "num_tables",
        "num_families",
        "table_ids",
        "table_names",
        "table_cap",
        "table_aisle",
        "table_high_draught",
        "table_warmth",
        "table_draught",
        "table_adj",
        "table_adj_mask",
        "table_near_mask",
        "fam_ids",
        "fam_names",
        "fam_size",
        "fam_wc",
        "fam_slots",
        "fam_cold",
        "fam_side",
        "fam_locked",
        "fam_conflicts",
        "fam_conflict_mask",
        "fam_affinities",
        "fam_legal_tables",
        "fam_legal_mask",
        "all_tables",
    )

    def __init__(self, tables: list[dict[str, Any]], families: list[dict[str, Any]]) -> None:
        self.num_tables = len(tables)
        self.num_families = len(families)
        self.all_tables = tuple(range(self.num_tables))

        self.table_ids = [int(t["id"]) for t in tables]
        self.table_names = [str(t.get("name", f"T-{t['id']}")) for t in tables]
        self.table_cap = [int(t["capacity"]) for t in tables]
        self.table_aisle = [1 if t["is_aisle_accessible"] else 0 for t in tables]
        self.table_warmth = [float(t["warmth_score"]) for t in tables]
        self.table_draught = [float(t["draught_score"]) for t in tables]
        self.table_high_draught = [
            1 if t.get("is_high_draught", t["draught_score"] >= HIGH_DRAUGHT_THRESHOLD) else 0
            for t in tables
        ]

        # Precompute 4.0m conflict adjacency (including self) and 6.0m affinity proximity
        dist_sq_limit = CONFLICT_DISTANCE_METERS * CONFLICT_DISTANCE_METERS
        near_sq_limit = AFFINITY_NEAR_DISTANCE_METERS * AFFINITY_NEAR_DISTANCE_METERS
        table_adj: list[tuple[int, ...]] = []
        table_adj_mask: list[int] = []
        table_near_mask: list[int] = []
        for i in range(self.num_tables):
            xi, yi = float(tables[i]["x"]), float(tables[i]["y"])
            adj_list: list[int] = []
            adj_m = 0
            near_m = 0
            for j in range(self.num_tables):
                xj, yj = float(tables[j]["x"]), float(tables[j]["y"])
                d2 = (xi - xj) ** 2 + (yi - yj) ** 2
                if d2 <= dist_sq_limit + 1e-9:
                    adj_list.append(j)
                    adj_m |= 1 << j
                if i != j and d2 <= near_sq_limit + 1e-9:
                    near_m |= 1 << j
            table_adj.append(tuple(adj_list))
            table_adj_mask.append(adj_m)
            table_near_mask.append(near_m)

        self.table_adj = table_adj
        self.table_adj_mask = table_adj_mask
        self.table_near_mask = table_near_mask

        # Map family external IDs to dense integer indices 0..F-1
        ext_to_idx = {int(f["id"]): idx for idx, f in enumerate(families)}
        self.fam_ids = [int(f["id"]) for f in families]
        self.fam_names = [str(f.get("name", f"Family-{f['id']}")) for f in families]
        self.fam_size = [int(f["size"]) for f in families]
        self.fam_wc = [int(f.get("wheelchair_count", 0)) for f in families]
        self.fam_slots = [self.fam_size[i] + self.fam_wc[i] for i in range(self.num_families)]
        self.fam_cold = [int(f.get("cold_sensitivity", 0)) for f in families]
        self.fam_side = [SIDE_TO_INT.get(str(f.get("family_side", "bride")).lower(), 0) for f in families]
        self.fam_locked = [1 if f.get("is_locked", False) else 0 for f in families]

        # Symmetrize hard conflicts
        conflict_sets = [set() for _ in range(self.num_families)]
        for i, f in enumerate(families):
            for cid in f.get("hard_conflict_ids", ()):
                if int(cid) in ext_to_idx:
                    j = ext_to_idx[int(cid)]
                    if j != i:
                        conflict_sets[i].add(j)
                        conflict_sets[j].add(i)

        self.fam_conflicts = [tuple(sorted(s)) for s in conflict_sets]
        self.fam_conflict_mask = [0] * self.num_families
        for i, s in enumerate(conflict_sets):
            m = 0
            for j in s:
                m |= 1 << j
            self.fam_conflict_mask[i] = m

        # Symmetrize soft affinities
        aff_sets = [set() for _ in range(self.num_families)]
        for i, f in enumerate(families):
            for aid in f.get("soft_affinity_ids", ()):
                if int(aid) in ext_to_idx:
                    j = ext_to_idx[int(aid)]
                    if j != i and j not in conflict_sets[i]:
                        aff_sets[i].add(j)
                        aff_sets[j].add(i)
        self.fam_affinities = [tuple(sorted(s)) for s in aff_sets]

        # Precompute legal tables per family (ignoring dynamic capacity/conflicts)
        legal_tables: list[tuple[int, ...]] = []
        legal_mask: list[int] = []
        for i in range(self.num_families):
            slots = self.fam_slots[i]
            need_aisle = self.fam_wc[i] >= 1
            no_draught = self.fam_cold[i] == 3
            ok: list[int] = []
            m = 0
            for t in range(self.num_tables):
                if self.table_cap[t] < slots:
                    continue
                if need_aisle and not self.table_aisle[t]:
                    continue
                if no_draught and self.table_high_draught[t]:
                    continue
                ok.append(t)
                m |= 1 << t
            legal_tables.append(tuple(ok))
            legal_mask.append(m)

        self.fam_legal_tables = legal_tables
        self.fam_legal_mask = legal_mask


def ensure_thermal_scores(
    tables: list[dict[str, Any]],
    heaters: list[dict[str, float]] | None = None,
    entrances: list[dict[str, float]] | None = None,
) -> list[dict[str, Any]]:
    """Compute inverse-square warmth and directional-cone draught if missing or heaters provided."""
    if heaters is None and entrances is None:
        return tables

    updated = [dict(t) for t in tables]
    raw_w: list[float] = []
    raw_d: list[float] = []
    for tbl in updated:
        tx, ty = float(tbl["x"]), float(tbl["y"])
        w = 0.0
        for h in (heaters or ()):
            dx = tx - float(h["x"])
            dy = ty - float(h["y"])
            w += float(h.get("power", 1.0)) / (dx * dx + dy * dy + 4.0)
        raw_w.append(w)

        d_val = 0.0
        for ent in (entrances or ()):
            vx = tx - float(ent["x"])
            vy = ty - float(ent["y"])
            d2 = vx * vx + vy * vy
            dist = math.sqrt(d2)
            cos_t = 1.0 if dist < 1e-6 else (vx * float(ent["dir_x"]) + vy * float(ent["dir_y"])) / dist
            if cos_t > 0.0:
                d_val += float(ent.get("intensity", 1.0)) * (cos_t ** 1.5) / (d2 + 6.0)
        raw_d.append(d_val)

    max_w = max(raw_w) if raw_w and max(raw_w) > 0 else 1.0
    max_d = max(raw_d) if raw_d and max(raw_d) > 0 else 1.0
    for i, tbl in enumerate(updated):
        if heaters is not None:
            tbl["warmth_score"] = round(raw_w[i] / max_w, 4)
        if entrances is not None:
            tbl["draught_score"] = round(raw_d[i] / max_d, 4)
            tbl["is_high_draught"] = tbl["draught_score"] >= HIGH_DRAUGHT_THRESHOLD
    return updated


def validate_and_prep(dataset: dict[str, Any]) -> CompiledProblem:
    """Fail-fast validator & integer-array compiler.

    Checks total seat capacity, wheelchair aisle-accessible capacity,
    non-high-draught capacity for cold_sensitivity == 3, single-family legal
    table availability, and conflict-component table coloring feasibility.
    Raises InfeasibleLayoutError with actionable text on failure.
    """
    tables = ensure_thermal_scores(
        dataset["tables"],
        dataset.get("heaters") if "warmth_score" not in dataset["tables"][0] else None,
        dataset.get("entrances") if "draught_score" not in dataset["tables"][0] else None,
    )
    families = dataset["families"]
    if not tables:
        raise InfeasibleLayoutError("Infeasible layout: 0 tables provided.")
    if not families:
        raise InfeasibleLayoutError("Infeasible layout: 0 families provided.")

    prob = CompiledProblem(tables, families)

    total_cap = sum(prob.table_cap)
    total_guests = sum(prob.fam_size)
    total_wc = sum(prob.fam_wc)
    total_slots = sum(prob.fam_slots)
    if total_slots > total_cap:
        raise InfeasibleLayoutError(
            f"Infeasible seat capacity: {len(families)} families require {total_slots} arc-slots "
            f"({total_guests} guests + {total_wc} wheelchair slots), exceeding {total_cap} total seats "
            f"across {len(tables)} tables (short by {total_slots - total_cap} slots)."
        )

    max_cap = max(prob.table_cap)
    for f in range(prob.num_families):
        if prob.fam_slots[f] > max_cap:
            raise InfeasibleLayoutError(
                f"Infeasible family size: '{prob.fam_names[f]}' requires {prob.fam_slots[f]} arc-slots, "
                f"exceeding largest table capacity ({max_cap})."
            )
        if not prob.fam_legal_tables[f]:
            reasons = []
            if prob.fam_wc[f] >= 1:
                reasons.append("aisle-accessible")
            if prob.fam_cold[f] == 3:
                reasons.append("non-high-draught")
            raise InfeasibleLayoutError(
                f"Infeasible table constraints: '{prob.fam_names[f]}' ({prob.fam_slots[f]} slots) "
                f"requires a table that is {', '.join(reasons) or 'valid'}, but 0 tables satisfy all rules."
            )

    # Wheelchair-accessible table capacity check
    aisle_cap = sum(prob.table_cap[t] for t in range(prob.num_tables) if prob.table_aisle[t])
    wc_slots = sum(prob.fam_slots[f] for f in range(prob.num_families) if prob.fam_wc[f] >= 1)
    if wc_slots > aisle_cap:
        aisle_count = sum(prob.table_aisle)
        raise InfeasibleLayoutError(
            f"Infeasible wheelchair capacity: wheelchair families require {wc_slots} arc-slots, "
            f"but only {aisle_count} aisle-accessible tables ({aisle_cap} seats) exist."
        )

    # Cold sensitivity == 3 non-draught capacity check
    safe_cap = sum(prob.table_cap[t] for t in range(prob.num_tables) if not prob.table_high_draught[t])
    cold3_slots = sum(prob.fam_slots[f] for f in range(prob.num_families) if prob.fam_cold[f] == 3)
    if cold3_slots > safe_cap:
        raise InfeasibleLayoutError(
            f"Infeasible thermal safety: cold_sensitivity=3 families require {cold3_slots} arc-slots, "
            f"but non-high-draught tables only offer {safe_cap} seats."
        )

    # Intersection check: families needing BOTH aisle and non-high-draught
    both_cap = sum(
        prob.table_cap[t]
        for t in range(prob.num_tables)
        if prob.table_aisle[t] and not prob.table_high_draught[t]
    )
    both_slots = sum(
        prob.fam_slots[f]
        for f in range(prob.num_families)
        if prob.fam_wc[f] >= 1 and prob.fam_cold[f] == 3
    )
    if both_slots > both_cap:
        raise InfeasibleLayoutError(
            f"Infeasible elder-wheelchair capacity: families needing both aisle access and "
            f"non-draught seating require {both_slots} arc-slots, exceeding {both_cap} eligible seats."
        )

    # Conflict graph feasibility check per connected component
    visited = [False] * prob.num_families
    for start in range(prob.num_families):
        if visited[start] or not prob.fam_conflicts[start]:
            continue
        comp: list[int] = []
        stack = [start]
        visited[start] = True
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in prob.fam_conflicts[u]:
                if not visited[v]:
                    visited[v] = True
                    stack.append(v)

        # Check conflict clique upper bound + forward-checked backtracking on component
        comp.sort(key=lambda f: (len(prob.fam_legal_tables[f]), -len(prob.fam_conflicts[f])))

        # Find a greedy maximal conflict clique inside comp
        clique: list[int] = []
        for f in comp:
            cm = prob.fam_conflict_mask[f]
            if all((cm >> cf) & 1 for cf in clique):
                clique.append(f)

        if len(clique) > 1:
            # Partition union of legal tables for the clique into 4m-cliques (at most 1 family per table-clique)
            legal_union: set[int] = set()
            for f in clique:
                legal_union.update(prob.fam_legal_tables[f])
            if len(clique) > len(legal_union):
                names = ", ".join(prob.fam_names[f] for f in clique[:4])
                raise InfeasibleLayoutError(
                    f"Infeasible conflict clique: {len(clique)} mutually conflicting families "
                    f"[{names}, ...] only have {len(legal_union)} eligible tables."
                )
            table_cliques: list[list[int]] = []
            for t in sorted(legal_union):
                placed_in_tc = False
                adj_m = prob.table_adj_mask[t]
                for tc in table_cliques:
                    if all((adj_m >> other_t) & 1 for other_t in tc):
                        tc.append(t)
                        placed_in_tc = True
                        break
                if not placed_in_tc:
                    table_cliques.append([t])
            if len(clique) > len(table_cliques):
                names = ", ".join(prob.fam_names[f] for f in clique[:4])
                raise InfeasibleLayoutError(
                    f"Infeasible conflict clique: {len(clique)} mutually conflicting families "
                    f"[{names}, ...] require {len(clique)} positions >{CONFLICT_DISTANCE_METERS}m apart, "
                    f"but eligible tables only form {len(table_cliques)} non-adjacent zones."
                )

        if len(comp) <= 24:
            # Forward-checked backtracking with node budget to catch subtle multi-constraint deadlocks
            assigned_t = [-1] * len(comp)
            used_t = [0] * prob.num_tables
            nodes = 0
            max_nodes = 15000

            def _can_place_comp(idx: int) -> bool:
                nonlocal nodes
                if idx == len(comp):
                    return True
                nodes += 1
                if nodes > max_nodes:
                    return True  # Defer to SA if huge search space
                f = comp[idx]
                slots = prob.fam_slots[f]
                c_mask = prob.fam_conflict_mask[f]
                for t in prob.fam_legal_tables[f]:
                    if used_t[t] + slots > prob.table_cap[t]:
                        continue
                    adj_m = prob.table_adj_mask[t]
                    clash = False
                    for prev_i in range(idx):
                        pf = comp[prev_i]
                        if ((c_mask >> pf) & 1) and ((adj_m >> assigned_t[prev_i]) & 1):
                            clash = True
                            break
                    if clash:
                        continue
                    # Forward check: ensure every remaining family in comp still has >= 1 legal slot
                    assigned_t[idx] = t
                    used_t[t] += slots
                    fc_ok = True
                    for rem_i in range(idx + 1, len(comp)):
                        rf = comp[rem_i]
                        r_slots = prob.fam_slots[rf]
                        r_cmask = prob.fam_conflict_mask[rf]
                        has_opt = False
                        for rt in prob.fam_legal_tables[rf]:
                            if used_t[rt] + r_slots > prob.table_cap[rt]:
                                continue
                            r_adj = prob.table_adj_mask[rt]
                            if any(
                                ((r_cmask >> comp[pi]) & 1) and ((r_adj >> assigned_t[pi]) & 1)
                                for pi in range(idx + 1)
                            ):
                                continue
                            has_opt = True
                            break
                        if not has_opt:
                            fc_ok = False
                            break
                    if fc_ok and _can_place_comp(idx + 1):
                        return True
                    used_t[t] -= slots
                    assigned_t[idx] = -1
                return False

            if not _can_place_comp(0):
                names = ", ".join(prob.fam_names[f] for f in comp[:4])
                suffix = f" (+{len(comp) - 4} more)" if len(comp) > 4 else ""
                raise InfeasibleLayoutError(
                    f"Infeasible conflict graph: conflicting family group [{names}{suffix}] "
                    f"cannot be seated >{CONFLICT_DISTANCE_METERS}m apart on legal tables."
                )

    return prob


class _SolverState:
    """Mutable hot-loop state using flat integer arrays and bitmasks."""

    __slots__ = (
        "prob",
        "cfg",
        "fam_table",
        "table_used",
        "table_fam_mask",
        "table_fams",
        "table_side_counts",
        "thermal_cost",
        "hard_viol",
        "soft_cost",
    )

    def __init__(self, prob: CompiledProblem, cfg: TacticConfig) -> None:
        self.prob = prob
        self.cfg = cfg
        F = prob.num_families
        T = prob.num_tables

        self.fam_table = [-1] * F
        self.table_used = [0] * T
        self.table_fam_mask = [0] * T
        self.table_fams: list[list[int]] = [[] for _ in range(T)]
        self.table_side_counts = [[0, 0, 0, 0] for _ in range(T)]

        # Precompute F x T thermal + draught soft cost matrix
        # Nonlinear deficit penalty promotes warmth fairness across cold-sensitive families
        cold_mult = (0.0, 0.35, 0.85, 1.65)
        w_warm = cfg.w_warmth
        w_dr = cfg.w_draught_soft
        t_warmth = prob.table_warmth
        t_draught = prob.table_draught
        f_cold = prob.fam_cold

        self.thermal_cost: list[list[float]] = []
        for f in range(F):
            c = f_cold[f]
            cm = cold_mult[c]
            row = [0.0] * T
            if c > 0:
                target_w = 0.45 + 0.15 * c  # 0.60, 0.75, 0.90
                for t in range(T):
                    deficit = target_w - t_warmth[t]
                    fairness_pen = (deficit * deficit) if deficit > 0.0 else 0.0
                    row[t] = (
                        w_warm * cm * ((1.0 - t_warmth[t]) + 1.5 * fairness_pen)
                        + w_dr * c * t_draught[t]
                    )
            self.thermal_cost.append(row)

        self.hard_viol = 0
        self.soft_cost = 0.0

    def clone_assignment(self) -> list[int]:
        return list(self.fam_table)

    def load_assignment(self, assignment: list[int]) -> None:
        prob = self.prob
        T = prob.num_tables
        F = prob.num_families
        self.fam_table[:] = assignment
        for t in range(T):
            self.table_used[t] = 0
            self.table_fam_mask[t] = 0
            self.table_fams[t].clear()
            sc = self.table_side_counts[t]
            sc[0] = sc[1] = sc[2] = sc[3] = 0

        for f in range(F):
            t = assignment[f]
            if t >= 0:
                self.table_used[t] += prob.fam_slots[f]
                self.table_fam_mask[t] |= 1 << f
                self.table_fams[t].append(f)
                self.table_side_counts[t][prob.fam_side[f]] += 1

        self.recompute_objectives()

    def _table_side_penalty(self, t: int) -> float:
        sc = self.table_side_counts[t]
        total = sc[0] + sc[1] + sc[2] + sc[3]
        if total <= 1:
            return 0.0
        mx = sc[0]
        if sc[1] > mx:
            mx = sc[1]
        if sc[2] > mx:
            mx = sc[2]
        if sc[3] > mx:
            mx = sc[3]
        # Extra slight penalty for directly mixing bride & groom on the same table
        bg_mix = 0.5 if (sc[0] > 0 and sc[1] > 0) else 0.0
        return self.cfg.w_side * ((total - mx) + bg_mix)

    def recompute_objectives(self) -> tuple[int, float]:
        prob = self.prob
        F = prob.num_families
        T = prob.num_tables

        hv = 0
        # 1. Capacity overages
        for t in range(T):
            over = self.table_used[t] - prob.table_cap[t]
            if over > 0:
                hv += over

        # 2 & 3. Aisle + Cold3 draught
        for f in range(F):
            t = self.fam_table[f]
            if t < 0:
                hv += 10
                continue
            if prob.fam_wc[f] >= 1 and not prob.table_aisle[t]:
                hv += 1
            if prob.fam_cold[f] == 3 and prob.table_high_draught[t]:
                hv += 1

        # 4. Hard conflicts (count each violating pair once: f < g)
        for f in range(F):
            tf = self.fam_table[f]
            if tf < 0:
                continue
            c_mask = prob.fam_conflict_mask[f]
            if not c_mask:
                continue
            for nt in prob.table_adj[tf]:
                m = self.table_fam_mask[nt] & c_mask
                while m:
                    lsb = m & -m
                    g = lsb.bit_length() - 1
                    if f < g:
                        hv += 1
                    m ^= lsb

        # Soft cost
        sc = 0.0
        for f in range(F):
            t = self.fam_table[f]
            if t >= 0:
                sc += self.thermal_cost[f][t]

        # Soft affinities (each pair counted once: f < a)
        w_aff = self.cfg.w_affinity
        for f in range(F):
            tf = self.fam_table[f]
            if tf < 0:
                continue
            near_m = prob.table_near_mask[tf]
            for a in prob.fam_affinities[f]:
                if f < a:
                    ta = self.fam_table[a]
                    if ta < 0 or ta == tf:
                        continue
                    elif (near_m >> ta) & 1:
                        sc += 0.35 * w_aff
                    else:
                        sc += w_aff

        for t in range(T):
            sc += self._table_side_penalty(t)

        self.hard_viol = hv
        self.soft_cost = sc
        return hv, sc

    def count_family_conflicts(self, f: int, t: int, ignore_mask: int = 0) -> int:
        c_mask = self.prob.fam_conflict_mask[f] & ~ignore_mask
        if not c_mask:
            return 0
        cnt = 0
        for nt in self.prob.table_adj[t]:
            m = self.table_fam_mask[nt] & c_mask
            if m:
                cnt += m.bit_count()
        return cnt

    def family_hard_penalty(self, f: int) -> int:
        t = self.fam_table[f]
        if t < 0:
            return 10
        prob = self.prob
        hv = 0
        over = self.table_used[t] - prob.table_cap[t]
        if over > 0:
            hv += over
        if prob.fam_wc[f] >= 1 and not prob.table_aisle[t]:
            hv += 1
        if prob.fam_cold[f] == 3 and prob.table_high_draught[t]:
            hv += 1
        hv += self.count_family_conflicts(f, t)
        return hv

    def family_soft_penalty(self, f: int) -> float:
        t = self.fam_table[f]
        if t < 0:
            return 1e6
        prob = self.prob
        pen = self.thermal_cost[f][t]
        w_aff = self.cfg.w_affinity
        near_m = prob.table_near_mask[t]
        for a in prob.fam_affinities[f]:
            ta = self.fam_table[a]
            if ta >= 0 and ta != t:
                pen += (0.35 * w_aff) if ((near_m >> ta) & 1) else w_aff
        sc = self.table_side_counts[t]
        total = sc[0] + sc[1] + sc[2] + sc[3]
        if total > 1:
            own = sc[prob.fam_side[f]]
            mx = max(sc)
            if own < mx:
                pen += self.cfg.w_side
        return pen

    def move_family(self, f: int, to_t: int) -> None:
        """Apply single-family relocation from current table (or -1) to to_t."""
        prob = self.prob
        from_t = self.fam_table[f]
        slots = prob.fam_slots[f]
        side = prob.fam_side[f]
        bit = 1 << f

        if from_t >= 0:
            self.table_used[from_t] -= slots
            self.table_fam_mask[from_t] ^= bit
            self.table_fams[from_t].remove(f)
            self.table_side_counts[from_t][side] -= 1

        self.fam_table[f] = to_t
        if to_t >= 0:
            self.table_used[to_t] += slots
            self.table_fam_mask[to_t] |= bit
            self.table_fams[to_t].append(f)
            self.table_side_counts[to_t][side] += 1

    def delta_relocate(self, f: int, to_t: int) -> tuple[int, float]:
        """Exact O(1) hard-violation and soft-cost delta for moving f from t1 to to_t."""
        prob = self.prob
        from_t = self.fam_table[f]
        if from_t == to_t:
            return 0, 0.0

        slots = prob.fam_slots[f]
        cap1 = prob.table_cap[from_t]
        cap2 = prob.table_cap[to_t]
        u1 = self.table_used[from_t]
        u2 = self.table_used[to_t]

        dh = 0
        # Capacity delta
        old_over1 = u1 - cap1 if u1 > cap1 else 0
        new_over1 = (u1 - slots) - cap1 if (u1 - slots) > cap1 else 0
        old_over2 = u2 - cap2 if u2 > cap2 else 0
        new_over2 = (u2 + slots) - cap2 if (u2 + slots) > cap2 else 0
        dh += (new_over1 - old_over1) + (new_over2 - old_over2)

        # Aisle + draught delta
        if prob.fam_wc[f] >= 1:
            dh += (0 if prob.table_aisle[to_t] else 1) - (0 if prob.table_aisle[from_t] else 1)
        if prob.fam_cold[f] == 3:
            dh += (1 if prob.table_high_draught[to_t] else 0) - (1 if prob.table_high_draught[from_t] else 0)

        # Conflict delta
        if prob.fam_conflict_mask[f]:
            dh += self.count_family_conflicts(f, to_t) - self.count_family_conflicts(f, from_t)

        # Soft delta: thermal + affinity + side
        ds = self.thermal_cost[f][to_t] - self.thermal_cost[f][from_t]

        affs = prob.fam_affinities[f]
        if affs:
            w_aff = self.cfg.w_affinity
            near1 = prob.table_near_mask[from_t]
            near2 = prob.table_near_mask[to_t]
            for a in affs:
                ta = self.fam_table[a]
                if ta < 0:
                    continue
                old_c = 0.0 if ta == from_t else (0.35 * w_aff if (near1 >> ta) & 1 else w_aff)
                new_c = 0.0 if ta == to_t else (0.35 * w_aff if (near2 >> ta) & 1 else w_aff)
                ds += new_c - old_c

        side = prob.fam_side[f]
        old_sp = self._table_side_penalty(from_t) + self._table_side_penalty(to_t)
        self.table_side_counts[from_t][side] -= 1
        self.table_side_counts[to_t][side] += 1
        new_sp = self._table_side_penalty(from_t) + self._table_side_penalty(to_t)
        self.table_side_counts[from_t][side] += 1
        self.table_side_counts[to_t][side] -= 1
        ds += new_sp - old_sp

        return dh, ds

    def delta_swap_1_1(self, f1: int, f2: int) -> tuple[int, float]:
        """Exact O(1) delta for swapping f1@t1 and f2@t2."""
        prob = self.prob
        t1 = self.fam_table[f1]
        t2 = self.fam_table[f2]
        if t1 == t2:
            return 0, 0.0

        s1 = prob.fam_slots[f1]
        s2 = prob.fam_slots[f2]
        u1 = self.table_used[t1]
        u2 = self.table_used[t2]
        c1 = prob.table_cap[t1]
        c2 = prob.table_cap[t2]

        dh = 0
        old_o1 = u1 - c1 if u1 > c1 else 0
        new_o1 = (u1 - s1 + s2) - c1 if (u1 - s1 + s2) > c1 else 0
        old_o2 = u2 - c2 if u2 > c2 else 0
        new_o2 = (u2 - s2 + s1) - c2 if (u2 - s2 + s1) > c2 else 0
        dh += (new_o1 - old_o1) + (new_o2 - old_o2)

        if prob.fam_wc[f1] >= 1:
            dh += (0 if prob.table_aisle[t2] else 1) - (0 if prob.table_aisle[t1] else 1)
        if prob.fam_wc[f2] >= 1:
            dh += (0 if prob.table_aisle[t1] else 1) - (0 if prob.table_aisle[t2] else 1)
        if prob.fam_cold[f1] == 3:
            dh += (1 if prob.table_high_draught[t2] else 0) - (1 if prob.table_high_draught[t1] else 0)
        if prob.fam_cold[f2] == 3:
            dh += (1 if prob.table_high_draught[t1] else 0) - (1 if prob.table_high_draught[t2] else 0)

        # Conflict delta: ignore mutual pair (f1, f2) when comparing old vs new since
        # symmetric adjacency means mutual pair status is identical before & after swap!
        pair_mask = (1 << f1) | (1 << f2)
        if prob.fam_conflict_mask[f1]:
            dh += self.count_family_conflicts(f1, t2, pair_mask) - self.count_family_conflicts(f1, t1, pair_mask)
        if prob.fam_conflict_mask[f2]:
            dh += self.count_family_conflicts(f2, t1, pair_mask) - self.count_family_conflicts(f2, t2, pair_mask)

        ds = (
            self.thermal_cost[f1][t2]
            - self.thermal_cost[f1][t1]
            + self.thermal_cost[f2][t1]
            - self.thermal_cost[f2][t2]
        )

        # Affinity delta (handle direct affinity between f1 and f2 cleanly)
        w_aff = self.cfg.w_affinity
        near1 = prob.table_near_mask[t1]
        near2 = prob.table_near_mask[t2]
        for a in prob.fam_affinities[f1]:
            if a == f2:
                continue  # mutual distance between t1 and t2 doesn't change on direct swap
            ta = self.fam_table[a]
            if ta < 0:
                continue
            old_c = 0.0 if ta == t1 else (0.35 * w_aff if (near1 >> ta) & 1 else w_aff)
            new_c = 0.0 if ta == t2 else (0.35 * w_aff if (near2 >> ta) & 1 else w_aff)
            ds += new_c - old_c
        for a in prob.fam_affinities[f2]:
            if a == f1:
                continue
            ta = self.fam_table[a]
            if ta < 0:
                continue
            old_c = 0.0 if ta == t2 else (0.35 * w_aff if (near2 >> ta) & 1 else w_aff)
            new_c = 0.0 if ta == t1 else (0.35 * w_aff if (near1 >> ta) & 1 else w_aff)
            ds += new_c - old_c

        side1 = prob.fam_side[f1]
        side2 = prob.fam_side[f2]
        if side1 != side2:
            old_sp = self._table_side_penalty(t1) + self._table_side_penalty(t2)
            self.table_side_counts[t1][side1] -= 1
            self.table_side_counts[t1][side2] += 1
            self.table_side_counts[t2][side2] -= 1
            self.table_side_counts[t2][side1] += 1
            new_sp = self._table_side_penalty(t1) + self._table_side_penalty(t2)
            self.table_side_counts[t1][side1] += 1
            self.table_side_counts[t1][side2] -= 1
            self.table_side_counts[t2][side2] += 1
            self.table_side_counts[t2][side1] -= 1
            ds += new_sp - old_sp

        return dh, ds

    def try_swap_1_2(
        self,
        f1: int,
        f2: int,
        f3: int,
        hard_locked: bool,
        temp: float,
        rng: random.Random,
        hv_weight: float = 100.0,
        soft_scale: float = 1.0,
    ) -> bool:
        """Exact O(1) evaluation & Metropolis step for swapping f1@t1 with (f2, f3)@t2."""
        prob = self.prob
        t1 = self.fam_table[f1]
        t2 = self.fam_table[f2]
        if t1 == t2:
            return False

        s1 = prob.fam_slots[f1]
        s23 = prob.fam_slots[f2] + prob.fam_slots[f3]
        u1 = self.table_used[t1]
        u2 = self.table_used[t2]
        c1 = prob.table_cap[t1]
        c2 = prob.table_cap[t2]

        if hard_locked:
            if (u1 - s1 + s23 > c1) or (u2 - s23 + s1 > c2):
                return False
            if (
                not ((prob.fam_legal_mask[f1] >> t2) & 1)
                or not ((prob.fam_legal_mask[f2] >> t1) & 1)
                or not ((prob.fam_legal_mask[f3] >> t1) & 1)
            ):
                return False

        # Capacity + aisle + draught delta
        dh = 0
        old_o1 = u1 - c1 if u1 > c1 else 0
        new_o1 = (u1 - s1 + s23) - c1 if (u1 - s1 + s23) > c1 else 0
        old_o2 = u2 - c2 if u2 > c2 else 0
        new_o2 = (u2 - s23 + s1) - c2 if (u2 - s23 + s1) > c2 else 0
        dh += (new_o1 - old_o1) + (new_o2 - old_o2)

        if not hard_locked:
            if prob.fam_wc[f1] >= 1:
                dh += (0 if prob.table_aisle[t2] else 1) - (0 if prob.table_aisle[t1] else 1)
            if prob.fam_wc[f2] >= 1:
                dh += (0 if prob.table_aisle[t1] else 1) - (0 if prob.table_aisle[t2] else 1)
            if prob.fam_wc[f3] >= 1:
                dh += (0 if prob.table_aisle[t1] else 1) - (0 if prob.table_aisle[t2] else 1)
            if prob.fam_cold[f1] == 3:
                dh += (1 if prob.table_high_draught[t2] else 0) - (1 if prob.table_high_draught[t1] else 0)
            if prob.fam_cold[f2] == 3:
                dh += (1 if prob.table_high_draught[t1] else 0) - (1 if prob.table_high_draught[t2] else 0)
            if prob.fam_cold[f3] == 3:
                dh += (1 if prob.table_high_draught[t1] else 0) - (1 if prob.table_high_draught[t2] else 0)
            if dh > 0 and hv_weight * dh > 40.0 * temp:
                pass  # still evaluate conflicts accurately

        # Compute old conflict count touching {f1, f2, f3} (each pair counted once)
        has_conf = (
            prob.fam_conflict_mask[f1]
            or prob.fam_conflict_mask[f2]
            or prob.fam_conflict_mask[f3]
        )
        old_conf = 0
        if has_conf:
            # Subtract internal conflicts inside {f1,f2,f3} counted twice
            old_conf = (
                self.count_family_conflicts(f1, t1)
                + self.count_family_conflicts(f2, t2)
                + self.count_family_conflicts(f3, t2)
            )
            # Check pairwise overlap inside {f1, f2, f3} so each internal pair is counted once
            adj_12 = (prob.table_adj_mask[t1] >> t2) & 1
            if adj_12 and ((prob.fam_conflict_mask[f1] >> f2) & 1):
                old_conf -= 1
            if adj_12 and ((prob.fam_conflict_mask[f1] >> f3) & 1):
                old_conf -= 1
            if (prob.fam_conflict_mask[f2] >> f3) & 1:
                old_conf -= 1

        # Compute old affinity cost for unique pairs touching {f1, f2, f3}
        w_aff = self.cfg.w_affinity
        aff_pairs: list[tuple[int, int]] = []
        if prob.fam_affinities[f1] or prob.fam_affinities[f2] or prob.fam_affinities[f3]:
            seen_p: set[tuple[int, int]] = set()
            for fx in (f1, f2, f3):
                for a in prob.fam_affinities[fx]:
                    pair = (fx, a) if fx < a else (a, fx)
                    if pair not in seen_p:
                        seen_p.add(pair)
                        aff_pairs.append(pair)

        old_aff = 0.0
        for p1, p2 in aff_pairs:
            tp1 = self.fam_table[p1]
            tp2 = self.fam_table[p2]
            if tp1 >= 0 and tp2 >= 0 and tp1 != tp2:
                old_aff += (0.35 * w_aff) if ((prob.table_near_mask[tp1] >> tp2) & 1) else w_aff

        old_side = self._table_side_penalty(t1) + self._table_side_penalty(t2)
        old_therm = self.thermal_cost[f1][t1] + self.thermal_cost[f2][t2] + self.thermal_cost[f3][t2]

        # Tentatively apply the 3 moves
        self.move_family(f1, t2)
        self.move_family(f2, t1)
        self.move_family(f3, t1)

        new_conf = 0
        if has_conf:
            new_conf = (
                self.count_family_conflicts(f1, t2)
                + self.count_family_conflicts(f2, t1)
                + self.count_family_conflicts(f3, t1)
            )
            adj_12 = (prob.table_adj_mask[t1] >> t2) & 1
            if adj_12 and ((prob.fam_conflict_mask[f1] >> f2) & 1):
                new_conf -= 1
            if adj_12 and ((prob.fam_conflict_mask[f1] >> f3) & 1):
                new_conf -= 1
            if (prob.fam_conflict_mask[f2] >> f3) & 1:
                new_conf -= 1

        dh += new_conf - old_conf
        if hard_locked and dh > 0:
            self.move_family(f1, t1)
            self.move_family(f2, t2)
            self.move_family(f3, t2)
            return False

        new_aff = 0.0
        for p1, p2 in aff_pairs:
            tp1 = self.fam_table[p1]
            tp2 = self.fam_table[p2]
            if tp1 >= 0 and tp2 >= 0 and tp1 != tp2:
                new_aff += (0.35 * w_aff) if ((prob.table_near_mask[tp1] >> tp2) & 1) else w_aff

        new_side = self._table_side_penalty(t1) + self._table_side_penalty(t2)
        new_therm = self.thermal_cost[f1][t2] + self.thermal_cost[f2][t1] + self.thermal_cost[f3][t1]
        ds = (new_therm - old_therm) + (new_aff - old_aff) + (new_side - old_side)

        cost_d = dh * hv_weight + ds * soft_scale
        if cost_d <= 0.0 or rng.random() < math.exp(-cost_d / temp):
            self.hard_viol += dh
            self.soft_cost += ds
            return True

        self.move_family(f1, t1)
        self.move_family(f2, t2)
        self.move_family(f3, t2)
        return False


def _greedy_seed(state: _SolverState, rng: random.Random) -> None:
    """Place most-constrained families first into best legal (or min-violation) tables."""
    prob = state.prob
    mode = state.cfg.seed_mode

    def _order_key(f: int) -> tuple:
        wc = 1 if prob.fam_wc[f] >= 1 else 0
        c3 = 1 if prob.fam_cold[f] == 3 else 0
        cdeg = len(prob.fam_conflicts[f])
        slots = prob.fam_slots[f]
        if mode == "elders_first":
            return (-c3, -wc, -prob.fam_cold[f], -cdeg, -slots)
        if mode == "conflict_breaker":
            return (-(1 if cdeg > 0 else 0), -cdeg, -wc, -c3, -slots)
        if mode == "side_cohesion":
            return (-wc, -c3, -cdeg, -slots, prob.fam_side[f])
        return (-wc, -c3, -cdeg, -slots, -prob.fam_locked[f])

    order = sorted(range(prob.num_families), key=_order_key)
    for f in order:
        slots = prob.fam_slots[f]
        best_t = -1
        best_score = (10**9, 1e18)

        candidates = prob.fam_legal_tables[f]
        for t in candidates:
            used_after = state.table_used[t] + slots
            over = max(0, used_after - prob.table_cap[t])
            conf = state.count_family_conflicts(f, t)
            hv = over + conf
            remaining = prob.table_cap[t] - used_after
            # Strongly discourage leaving a 1-seat orphan gap (min family size is 2)
            gap_pen = 3.0 if remaining == 1 else (0.04 * max(0, remaining))
            soft = state.thermal_cost[f][t] + gap_pen
            sc = state.table_side_counts[t]
            if sum(sc) > 0 and sc[prob.fam_side[f]] == 0:
                soft += state.cfg.w_side * 0.4
            for a in prob.fam_affinities[f]:
                ta = state.fam_table[a]
                if ta >= 0 and ta != t:
                    soft += state.cfg.w_affinity * (0.35 if (prob.table_near_mask[t] >> ta) & 1 else 1.0)
            score = (hv, soft + rng.random() * 0.01)
            if score < best_score:
                best_score = score
                best_t = t

        if best_t < 0:
            best_t = rng.randrange(prob.num_tables)
        state.move_family(f, best_t)

    state.recompute_objectives()


def _deadlock_reset_4_families(state: _SolverState, rng: random.Random, hard_locked: bool) -> None:
    """Pull out the 4 worst families and greedily re-seat them to break deadlocks."""
    prob = state.prob
    if state.hard_viol > 0:
        # Pick worst hard-violating family + 3 families from tables with open seats or random
        scored = [
            (state.family_hard_penalty(f), state.family_soft_penalty(f), f)
            for f in range(prob.num_families)
        ]
        scored.sort(reverse=True)
        worst4 = [scored[0][2]]
        slack_fams = [
            f for f in range(prob.num_families)
            if f != worst4[0] and state.table_used[state.fam_table[f]] < prob.table_cap[state.fam_table[f]]
        ]
        rng.shuffle(slack_fams)
        for f in slack_fams:
            if len(worst4) >= 4:
                break
            worst4.append(f)
        while len(worst4) < 4:
            cand = rng.randrange(prob.num_families)
            if cand not in worst4:
                worst4.append(cand)
    else:
        scored = [
            (0, state.family_soft_penalty(f) + rng.random() * 0.5, f)
            for f in range(prob.num_families)
        ]
        scored.sort(reverse=True)
        worst4 = [item[2] for item in scored[:4]]

    for f in worst4:
        state.move_family(f, -1)

    # Re-insert largest / most-constrained first
    worst4.sort(key=lambda f: (-prob.fam_wc[f], -prob.fam_cold[f], -len(prob.fam_conflicts[f]), -prob.fam_slots[f]))
    for f in worst4:
        slots = prob.fam_slots[f]
        best_t = -1
        best_score = (10**9, 1e18)
        pool = prob.fam_legal_tables[f] if hard_locked else prob.all_tables
        for t in pool:
            used_after = state.table_used[t] + slots
            over = max(0, used_after - prob.table_cap[t])
            if hard_locked and over > 0:
                continue
            conf = state.count_family_conflicts(f, t)
            if hard_locked and conf > 0:
                continue
            hv = over + conf
            if not hard_locked:
                if prob.fam_wc[f] >= 1 and not prob.table_aisle[t]:
                    hv += 1
                if prob.fam_cold[f] == 3 and prob.table_high_draught[t]:
                    hv += 1
            remaining = prob.table_cap[t] - used_after
            gap_pen = 2.0 if (not hard_locked and remaining == 1) else 0.0
            soft = state.thermal_cost[f][t] + gap_pen
            for a in prob.fam_affinities[f]:
                ta = state.fam_table[a]
                if ta >= 0 and ta != t:
                    soft += state.cfg.w_affinity * (0.35 if (prob.table_near_mask[t] >> ta) & 1 else 1.0)
            score = (hv, soft + rng.random() * 0.1)
            if score < best_score:
                best_score = score
                best_t = t

        if best_t < 0:
            best_t = rng.choice(prob.fam_legal_tables[f])
        state.move_family(f, best_t)

    state.recompute_objectives()


def solve_seating(
    dataset: dict[str, Any],
    tactic: str = "elders_first",
    seed: int = 42,
    compiled: CompiledProblem | None = None,
) -> dict[str, Any]:
    """Run fail-fast validation, greedy seed, and two-stage simulated annealing."""
    if tactic not in TACTIC_PRESETS:
        raise ValueError(f"Unknown tactic '{tactic}'. Choose from {TACTIC_NAMES}.")

    t0 = time.perf_counter()
    prob = compiled if compiled is not None else validate_and_prep(dataset)
    cfg = TACTIC_PRESETS[tactic]
    rng = random.Random(seed + cfg.rng_offset)

    state = _SolverState(prob, cfg)
    _greedy_seed(state, rng)

    best_hv = state.hard_viol
    best_soft = state.soft_cost
    best_assign = state.clone_assignment()

    F = prob.num_families
    T = prob.num_tables
    p_reloc = cfg.p_relocate
    p_1_1_end = p_reloc + cfg.p_swap_1_1
    table_fams = state.table_fams
    fam_table = state.fam_table
    fam_legal_tables = prob.fam_legal_tables
    table_used = state.table_used
    table_cap = prob.table_cap
    fam_slots = prob.fam_slots

    # Stage 1 (if needed): drive hard violations to 0
    if state.hard_viol > 0:
        stage1_iters = 8000
        temp = 2.0
        cool = (0.15 / 2.0) ** (1.0 / stage1_iters)
        iters_since_best = 0
        s1_patience = min(cfg.reset_patience, 600)

        for _ in range(stage1_iters):
            if state.hard_viol == 0:
                break

            # 70% targeted at violating families, 30% random
            if rng.random() < 0.70:
                viol_fams = [f for f in range(F) if state.family_hard_penalty(f) > 0]
                f1 = rng.choice(viol_fams) if viol_fams else rng.randrange(F)
            else:
                f1 = rng.randrange(F)

            t1 = fam_table[f1]
            r_mv = rng.random()
            if r_mv < 0.35:
                t2 = rng.choice(fam_legal_tables[f1]) if rng.random() < 0.90 else rng.randrange(T)
                if t2 != t1:
                    dh, ds = state.delta_relocate(f1, t2)
                    cost_d = dh * 25.0 + ds * 0.005
                    if cost_d <= 0.0 or rng.random() < math.exp(-cost_d / temp):
                        state.move_family(f1, t2)
                        state.hard_viol += dh
                        state.soft_cost += ds
            elif r_mv < 0.70:
                f2 = rng.randrange(F)
                t2 = fam_table[f2]
                if t2 != t1:
                    dh, ds = state.delta_swap_1_1(f1, f2)
                    cost_d = dh * 25.0 + ds * 0.005
                    if cost_d <= 0.0 or rng.random() < math.exp(-cost_d / temp):
                        state.move_family(f1, t2)
                        state.move_family(f2, t1)
                        state.hard_viol += dh
                        state.soft_cost += ds
            else:
                t2 = rng.randrange(T)
                t2_list = table_fams[t2]
                if t2 != t1 and len(t2_list) >= 2:
                    idx2 = rng.randrange(len(t2_list))
                    idx3 = rng.randrange(len(t2_list) - 1)
                    if idx3 >= idx2:
                        idx3 += 1
                    state.try_swap_1_2(
                        f1,
                        t2_list[idx2],
                        t2_list[idx3],
                        hard_locked=False,
                        temp=temp,
                        rng=rng,
                        hv_weight=25.0,
                        soft_scale=0.005,
                    )

            if (state.hard_viol, state.soft_cost) < (best_hv, best_soft):
                best_hv = state.hard_viol
                best_soft = state.soft_cost
                best_assign = state.clone_assignment()
                iters_since_best = 0
            else:
                iters_since_best += 1

            if iters_since_best >= s1_patience:
                _deadlock_reset_4_families(state, rng, hard_locked=False)
                iters_since_best = 0
                temp = max(temp, 1.0)
                if (state.hard_viol, state.soft_cost) < (best_hv, best_soft):
                    best_hv = state.hard_viol
                    best_soft = state.soft_cost
                    best_assign = state.clone_assignment()

            temp *= cool

        state.load_assignment(best_assign)

    # Stage 2: lock hard_viol == 0 and minimize soft penalties
    hard_locked = (state.hard_viol == 0)
    temp = cfg.t_start
    cool = (cfg.t_end / cfg.t_start) ** (1.0 / cfg.sa_iters)
    iters_since_best = 0
    thermal_cost = state.thermal_cost

    for _ in range(cfg.sa_iters):
        # 70% targeted at high-penalty families (pick worst of 4 random samples in O(1)), 30% random
        if rng.random() < 0.70:
            a = rng.randrange(F)
            b = rng.randrange(F)
            c = rng.randrange(F)
            d = rng.randrange(F)
            f1 = a
            worst_p = thermal_cost[a][fam_table[a]]
            for cand in (b, c, d):
                p = thermal_cost[cand][fam_table[cand]]
                if p > worst_p:
                    worst_p = p
                    f1 = cand
            if worst_p == 0.0:
                f1 = rng.randrange(F)
        else:
            f1 = rng.randrange(F)

        t1 = fam_table[f1]
        r_mv = rng.random()

        if r_mv < p_reloc:
            # 1-for-0 relocation
            legal = fam_legal_tables[f1]
            t2 = legal[rng.randrange(len(legal))]
            if t2 == t1:
                temp *= cool
                iters_since_best += 1
                continue
            if hard_locked and table_used[t2] + fam_slots[f1] > table_cap[t2]:
                temp *= cool
                iters_since_best += 1
                continue
            dh, ds = state.delta_relocate(f1, t2)
            if hard_locked and dh > 0:
                temp *= cool
                iters_since_best += 1
                continue
            cost_d = dh * 100.0 + ds
            if cost_d <= 0.0 or rng.random() < math.exp(-cost_d / temp):
                state.move_family(f1, t2)
                state.hard_viol += dh
                state.soft_cost += ds

        elif r_mv < p_1_1_end:
            # 1-for-1 swap
            f2 = rng.randrange(F)
            t2 = fam_table[f2]
            if t2 == t1:
                temp *= cool
                iters_since_best += 1
                continue
            if hard_locked:
                if not ((prob.fam_legal_mask[f1] >> t2) & 1) or not ((prob.fam_legal_mask[f2] >> t1) & 1):
                    temp *= cool
                    iters_since_best += 1
                    continue
                if (table_used[t1] - fam_slots[f1] + fam_slots[f2] > table_cap[t1]) or (
                    table_used[t2] - fam_slots[f2] + fam_slots[f1] > table_cap[t2]
                ):
                    temp *= cool
                    iters_since_best += 1
                    continue
            dh, ds = state.delta_swap_1_1(f1, f2)
            if hard_locked and dh > 0:
                temp *= cool
                iters_since_best += 1
                continue
            cost_d = dh * 100.0 + ds
            if cost_d <= 0.0 or rng.random() < math.exp(-cost_d / temp):
                state.move_family(f1, t2)
                state.move_family(f2, t1)
                state.hard_viol += dh
                state.soft_cost += ds

        else:
            # 1-for-2 swap: f1@t1 swapped with (f2, f3)@t2
            t2 = rng.randrange(T)
            t2_list = table_fams[t2]
            if t2 == t1 or len(t2_list) < 2:
                temp *= cool
                iters_since_best += 1
                continue
            idx2 = rng.randrange(len(t2_list))
            idx3 = rng.randrange(len(t2_list) - 1)
            if idx3 >= idx2:
                idx3 += 1
            state.try_swap_1_2(
                f1,
                t2_list[idx2],
                t2_list[idx3],
                hard_locked=hard_locked,
                temp=temp,
                rng=rng,
                hv_weight=100.0,
                soft_scale=1.0,
            )

        if (state.hard_viol, state.soft_cost) < (best_hv, best_soft):
            best_hv = state.hard_viol
            best_soft = state.soft_cost
            best_assign = state.clone_assignment()
            iters_since_best = 0
            if not hard_locked and best_hv == 0:
                hard_locked = True
        else:
            iters_since_best += 1

        if iters_since_best >= cfg.reset_patience:
            _deadlock_reset_4_families(state, rng, hard_locked=hard_locked)
            iters_since_best = 0
            temp = max(temp, cfg.t_start * 0.25)
            if (state.hard_viol, state.soft_cost) < (best_hv, best_soft):
                best_hv = state.hard_viol
                best_soft = state.soft_cost
                best_assign = state.clone_assignment()

        temp *= cool

    state.load_assignment(best_assign)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assignment_by_id = {prob.fam_ids[i]: prob.table_ids[best_assign[i]] for i in range(F)}
    return {
        "tactic": tactic,
        "assignment": assignment_by_id,
        "hard_violations": state.hard_viol,
        "soft_penalty": round(state.soft_cost, 3),
        "runtime_ms": round(elapsed_ms, 2),
        "tables_used": sum(1 for u in state.table_used if u > 0),
        "total_guests": sum(prob.fam_size),
    }


def repair_late_rsvp(
    dataset: dict[str, Any],
    current_assignment: dict[int, int],
    late_family: dict[str, Any],
) -> dict[str, Any]:
    """Minimal-disruption Late RSVP repair (Tier 0 -> Tier 1 -> Tier 2).

    Returns updated assignment and explicit diff:
      - tier (0, 1, or 2)
      - late_family placement
      - moved_families list with from_table -> to_table
      - guests_moved and guests_untouched
      - hard_violations (guaranteed 0 if feasible)
    """
    t0 = time.perf_counter()
    augmented = {
        "tables": dataset["tables"],
        "heaters": dataset.get("heaters"),
        "entrances": dataset.get("entrances"),
        "families": list(dataset["families"]) + [late_family],
    }
    prob = validate_and_prep(augmented)
    cfg = TACTIC_PRESETS["elders_first"]
    state = _SolverState(prob, cfg)

    F_orig = len(dataset["families"])
    L = F_orig  # Late family index
    table_id_to_idx = {prob.table_ids[t]: t for t in range(prob.num_tables)}

    init_assign = [-1] * prob.num_families
    for f in range(F_orig):
        ext_fid = prob.fam_ids[f]
        init_assign[f] = table_id_to_idx[int(current_assignment[ext_fid])]
    state.load_assignment(init_assign)
    base_soft = state.soft_cost
    total_existing_guests = sum(prob.fam_size[f] for f in range(F_orig))

    def _is_legal_placement(f: int, t: int) -> bool:
        if not ((prob.fam_legal_mask[f] >> t) & 1):
            return False
        if state.table_used[t] + prob.fam_slots[f] > prob.table_cap[t]:
            return False
        return state.count_family_conflicts(f, t) == 0

    def _build_result(tier: int, moved_ops: list[tuple[int, int, int]], late_t: int) -> dict[str, Any]:
        # Apply final checks
        hv, sc = state.recompute_objectives()
        moved_families = [
            {
                "family_id": prob.fam_ids[f],
                "family_name": prob.fam_names[f],
                "size": prob.fam_size[f],
                "from_table": prob.table_ids[ft],
                "to_table": prob.table_ids[tt],
            }
            for f, ft, tt in moved_ops
        ]
        guests_moved = sum(prob.fam_size[f] for f, _, _ in moved_ops)
        guests_untouched = total_existing_guests - guests_moved
        new_assign = {prob.fam_ids[i]: prob.table_ids[state.fam_table[i]] for i in range(prob.num_families)}
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "tier": tier,
            "hard_violations": hv,
            "soft_penalty": round(sc, 3),
            "runtime_ms": round(elapsed_ms, 2),
            "assignment": new_assign,
            "diff": {
                "tier": tier,
                "late_family": {
                    "family_id": prob.fam_ids[L],
                    "family_name": prob.fam_names[L],
                    "size": prob.fam_size[L],
                    "wheelchair_count": prob.fam_wc[L],
                    "to_table": prob.table_ids[late_t],
                },
                "moved_families": moved_families,
                "guests_moved": guests_moved,
                "guests_untouched": guests_untouched,
            },
        }

    # --- Tier 0: Direct fit into an open legal table (0 guests moved) ---
    best_t0 = -1
    best_t0_soft = 1e18
    for t in prob.fam_legal_tables[L]:
        if _is_legal_placement(L, t):
            state.move_family(L, t)
            hv, sc = state.recompute_objectives()
            if hv == 0 and sc < best_t0_soft:
                best_t0_soft = sc
                best_t0 = t
            state.move_family(L, -1)

    if best_t0 >= 0:
        state.move_family(L, best_t0)
        return _build_result(0, [], best_t0)

    # --- Tier 1: Move 1 flexible family f1 (t_target -> t_dest), seat L in t_target ---
    best_t1: tuple[tuple[int, int, int, float], int, int, int] | None = None
    for t_target in prob.fam_legal_tables[L]:
        # Cannot place L at t_target if an unmoved conflict exists in adjacent tables
        for f1 in list(state.table_fams[t_target]):
            # Temporarily lift f1
            state.move_family(f1, -1)
            if _is_legal_placement(L, t_target):
                state.move_family(L, t_target)
                for t_dest in prob.fam_legal_tables[f1]:
                    if t_dest == t_target:
                        continue
                    if _is_legal_placement(f1, t_dest):
                        state.move_family(f1, t_dest)
                        hv, sc = state.recompute_objectives()
                        if hv == 0:
                            key = (
                                prob.fam_size[f1],
                                prob.fam_locked[f1],
                                prob.fam_cold[f1],
                                sc - base_soft,
                            )
                            if best_t1 is None or key < best_t1[0]:
                                best_t1 = (key, t_target, f1, t_dest)
                        state.move_family(f1, -1)
                state.move_family(L, -1)
            state.move_family(f1, t_target)

    if best_t1 is not None:
        _, t_target, f1, t_dest = best_t1
        state.move_family(f1, t_dest)
        state.move_family(L, t_target)
        return _build_result(1, [(f1, t_target, t_dest)], t_target)

    # --- Tier 2: 2-hop ejection chain OR 2 small families ejected from t_target ---
    best_t2: tuple[tuple[int, int, int, float], int, list[tuple[int, int, int]]] | None = None

    for t_target in prob.fam_legal_tables[L]:
        target_members = list(state.table_fams[t_target])

        # Pattern 2A: 2-hop ejection chain (f1: t_target -> t_mid, f2: t_mid -> t_dest, L -> t_target)
        for f1 in target_members:
            state.move_family(f1, -1)
            if _is_legal_placement(L, t_target):
                state.move_family(L, t_target)
                for t_mid in prob.fam_legal_tables[f1]:
                    if t_mid == t_target:
                        continue
                    for f2 in list(state.table_fams[t_mid]):
                        state.move_family(f2, -1)
                        if _is_legal_placement(f1, t_mid):
                            state.move_family(f1, t_mid)
                            for t_dest in prob.fam_legal_tables[f2]:
                                if t_dest == t_mid or t_dest == t_target:
                                    continue
                                if _is_legal_placement(f2, t_dest):
                                    state.move_family(f2, t_dest)
                                    hv, sc = state.recompute_objectives()
                                    if hv == 0:
                                        guests = prob.fam_size[f1] + prob.fam_size[f2]
                                        locked = prob.fam_locked[f1] + prob.fam_locked[f2]
                                        cold = prob.fam_cold[f1] + prob.fam_cold[f2]
                                        key = (guests, locked, cold, sc - base_soft)
                                        if best_t2 is None or key < best_t2[0]:
                                            best_t2 = (key, t_target, [(f1, t_target, t_mid), (f2, t_mid, t_dest)])
                                    state.move_family(f2, -1)
                            state.move_family(f1, -1)
                        state.move_family(f2, t_mid)
                state.move_family(L, -1)
            state.move_family(f1, t_target)

        # Pattern 2B: Move 2 small families (f1, f2) out of t_target to open legal tables
        n_mem = len(target_members)
        for i in range(n_mem):
            f1 = target_members[i]
            for j in range(i + 1, n_mem):
                f2 = target_members[j]
                state.move_family(f1, -1)
                state.move_family(f2, -1)
                if _is_legal_placement(L, t_target):
                    state.move_family(L, t_target)
                    for td1 in prob.fam_legal_tables[f1]:
                        if td1 == t_target or not _is_legal_placement(f1, td1):
                            continue
                        state.move_family(f1, td1)
                        for td2 in prob.fam_legal_tables[f2]:
                            if td2 == t_target or not _is_legal_placement(f2, td2):
                                continue
                            state.move_family(f2, td2)
                            hv, sc = state.recompute_objectives()
                            if hv == 0:
                                guests = prob.fam_size[f1] + prob.fam_size[f2]
                                locked = prob.fam_locked[f1] + prob.fam_locked[f2]
                                cold = prob.fam_cold[f1] + prob.fam_cold[f2]
                                key = (guests, locked, cold, sc - base_soft)
                                if best_t2 is None or key < best_t2[0]:
                                    best_t2 = (key, t_target, [(f1, t_target, td1), (f2, t_target, td2)])
                            state.move_family(f2, -1)
                        state.move_family(f1, -1)
                    state.move_family(L, -1)
                state.move_family(f2, t_target)
                state.move_family(f1, t_target)

    if best_t2 is not None:
        _, t_target, ops = best_t2
        for f_mv, _, to_t in ops:
            state.move_family(f_mv, to_t)
        state.move_family(L, t_target)
        return _build_result(2, ops, t_target)

    # --- Tier 2 Extended: Bounded branch-and-bound ejection chain (depth 3..4) ---
    # Finds minimal-guest-displacement chain when fragmented 1-3 seat slack prevents 2-hop.
    best_chain_key: tuple[int, int, int, float] | None = None
    best_chain_ops: list[tuple[int, int, int]] | None = None
    best_chain_late_t = -1
    best_guests_limit = 10**9
    visited_fams = [False] * prob.num_families
    chain_ops: list[tuple[int, int, int]] = []
    node_budget = 25000

    def _search_chain(
        floating_f: int,
        orig_from_t: int,
        depth: int,
        max_depth: int,
        cur_guests: int,
        cur_locked: int,
        cur_cold: int,
        late_t_chosen: int,
    ) -> None:
        nonlocal best_chain_key, best_chain_ops, best_chain_late_t, best_guests_limit, node_budget
        if node_budget <= 0:
            return
        node_budget -= 1

        # 1. Try placing floating_f directly without ejecting anyone
        for t in prob.fam_legal_tables[floating_f]:
            if t == orig_from_t:
                continue
            if _is_legal_placement(floating_f, t):
                state.move_family(floating_f, t)
                hv, sc = state.recompute_objectives()
                if hv == 0:
                    lt = t if floating_f == L else late_t_chosen
                    ops = list(chain_ops)
                    if floating_f != L:
                        ops.append((floating_f, orig_from_t, t))
                    key = (cur_guests, cur_locked, cur_cold, sc - base_soft)
                    if best_chain_key is None or key < best_chain_key:
                        best_chain_key = key
                        best_chain_ops = ops
                        best_chain_late_t = lt
                        best_guests_limit = cur_guests
                state.move_family(floating_f, -1)

        if depth >= max_depth:
            return

        # 2. Eject 1 family from a legal table t to make room for floating_f
        candidates: list[tuple[tuple[int, int, int], int, int]] = []
        f_slots = prob.fam_slots[floating_f]
        for t in prob.fam_legal_tables[floating_f]:
            if t == orig_from_t:
                continue
            for ej in state.table_fams[t]:
                if visited_fams[ej]:
                    continue
                if cur_guests + prob.fam_size[ej] > best_guests_limit:
                    continue
                if state.table_used[t] - prob.fam_slots[ej] + f_slots > prob.table_cap[t]:
                    continue
                candidates.append(
                    (
                        (prob.fam_size[ej], prob.fam_locked[ej], prob.fam_cold[ej]),
                        t,
                        ej,
                    )
                )

        candidates.sort(key=lambda item: item[0])
        for _, t, ej in candidates:
            if node_budget <= 0:
                break
            if cur_guests + prob.fam_size[ej] > best_guests_limit:
                break
            state.move_family(ej, -1)
            if _is_legal_placement(floating_f, t):
                visited_fams[ej] = True
                state.move_family(floating_f, t)
                lt = t if floating_f == L else late_t_chosen
                if floating_f != L:
                    chain_ops.append((floating_f, orig_from_t, t))
                _search_chain(
                    ej,
                    t,
                    depth + 1,
                    max_depth,
                    cur_guests + prob.fam_size[ej],
                    cur_locked + prob.fam_locked[ej],
                    cur_cold + prob.fam_cold[ej],
                    lt,
                )
                if floating_f != L:
                    chain_ops.pop()
                state.move_family(floating_f, -1)
                visited_fams[ej] = False
            state.move_family(ej, t)

    for max_d in (3, 4):
        node_budget = 25000
        _search_chain(L, -1, 0, max_d, 0, 0, 0, -1)
        if best_chain_ops is not None:
            for f_mv, _, to_t in best_chain_ops:
                state.move_family(f_mv, to_t)
            state.move_family(L, best_chain_late_t)
            return _build_result(2, best_chain_ops, best_chain_late_t)

    # --- Tier 2 Branching: Vacate 2 families (f1, f2) from t_target where f1 relocates directly and f2 chains 1-2 hops ---
    best_split: tuple[tuple[int, int, int, float], int, list[tuple[int, int, int]]] | None = None
    best_split_guests = 10**9
    for t_target in prob.fam_legal_tables[L]:
        mems = list(state.table_fams[t_target])
        n_mem = len(mems)
        for i in range(n_mem):
            for j in range(i + 1, n_mem):
                f1, f2 = mems[i], mems[j]
                if prob.fam_size[f1] + prob.fam_size[f2] >= best_split_guests:
                    continue
                state.move_family(f1, -1)
                state.move_family(f2, -1)
                if _is_legal_placement(L, t_target):
                    state.move_family(L, t_target)
                    # Try relocating one directly and chaining the other (both orders)
                    for fa, fb in ((f1, f2), (f2, f1)):
                        for td_a in prob.fam_legal_tables[fa]:
                            if td_a == t_target or not _is_legal_placement(fa, td_a):
                                continue
                            state.move_family(fa, td_a)
                            # Direct placement for fb (covered by 2B, check anyway) or 1-hop ejection for fb
                            for t_mid in prob.fam_legal_tables[fb]:
                                if t_mid == t_target or t_mid == td_a:
                                    continue
                                for ej in list(state.table_fams[t_mid]):
                                    g_sum = prob.fam_size[fa] + prob.fam_size[fb] + prob.fam_size[ej]
                                    if g_sum >= best_split_guests:
                                        continue
                                    state.move_family(ej, -1)
                                    if _is_legal_placement(fb, t_mid):
                                        state.move_family(fb, t_mid)
                                        for td_ej in prob.fam_legal_tables[ej]:
                                            if td_ej in (t_target, t_mid) or not _is_legal_placement(ej, td_ej):
                                                continue
                                            state.move_family(ej, td_ej)
                                            hv, sc = state.recompute_objectives()
                                            if hv == 0:
                                                l_sum = prob.fam_locked[fa] + prob.fam_locked[fb] + prob.fam_locked[ej]
                                                c_sum = prob.fam_cold[fa] + prob.fam_cold[fb] + prob.fam_cold[ej]
                                                key = (g_sum, l_sum, c_sum, sc - base_soft)
                                                if best_split is None or key < best_split[0]:
                                                    best_split = (
                                                        key,
                                                        t_target,
                                                        [(fa, t_target, td_a), (fb, t_target, t_mid), (ej, t_mid, td_ej)],
                                                    )
                                                    best_split_guests = g_sum
                                            state.move_family(ej, -1)
                                        state.move_family(fb, -1)
                                    state.move_family(ej, t_mid)
                            state.move_family(fa, -1)
                    state.move_family(L, -1)
                state.move_family(f2, t_target)
                state.move_family(f1, t_target)

    if best_split is not None:
        _, t_target, ops = best_split
        for f_mv, _, to_t in ops:
            state.move_family(f_mv, to_t)
        state.move_family(L, t_target)
        return _build_result(2, ops, t_target)

    # Last-resort churn-minimized local repair seeded from current_assignment (never wipe board)
    rng = random.Random(99)
    best_hv = 10**9
    best_churn = 10**9
    best_assign_list: list[int] | None = None

    for seed_t in prob.fam_legal_tables[L]:
        trial = list(init_assign)
        trial[L] = seed_t
        state.load_assignment(trial)

        def _churn_guests() -> int:
            return sum(prob.fam_size[f] for f in range(F_orig) if state.fam_table[f] != init_assign[f])

        temp = 4.0
        for _ in range(1500):
            hv = state.hard_viol
            ch = _churn_guests()
            if hv == 0 and (best_hv > 0 or ch < best_churn):
                best_hv = 0
                best_churn = ch
                best_assign_list = state.clone_assignment()
            if best_hv == 0 and best_churn <= 16:
                break

            if hv > 0 and rng.random() < 0.75:
                viol = [f for f in range(prob.num_families) if state.family_hard_penalty(f) > 0]
                f1 = rng.choice(viol) if viol else rng.randrange(prob.num_families)
            else:
                f1 = rng.randrange(prob.num_families)
            t1 = state.fam_table[f1]
            if rng.random() < 0.5:
                t2 = rng.choice(prob.fam_legal_tables[f1])
                if t2 != t1:
                    dh, _ = state.delta_relocate(f1, t2)
                    dch = 0 if f1 == L else (
                        (prob.fam_size[f1] if t1 == init_assign[f1] else (-prob.fam_size[f1] if t2 == init_assign[f1] else 0))
                    )
                    cost_d = dh * 40.0 + dch * 2.0
                    if cost_d <= 0 or rng.random() < math.exp(-cost_d / temp):
                        state.move_family(f1, t2)
                        state.hard_viol += dh
            else:
                f2 = rng.randrange(prob.num_families)
                t2 = state.fam_table[f2]
                if t2 != t1:
                    dh, _ = state.delta_swap_1_1(f1, f2)
                    dch = 0
                    if f1 != L:
                        dch += prob.fam_size[f1] if t1 == init_assign[f1] else (-prob.fam_size[f1] if t2 == init_assign[f1] else 0)
                    if f2 != L:
                        dch += prob.fam_size[f2] if t2 == init_assign[f2] else (-prob.fam_size[f2] if t1 == init_assign[f2] else 0)
                    cost_d = dh * 40.0 + dch * 2.0
                    if cost_d <= 0 or rng.random() < math.exp(-cost_d / temp):
                        state.move_family(f1, t2)
                        state.move_family(f2, t1)
                        state.hard_viol += dh
            temp = max(0.2, temp * 0.997)
        if best_hv == 0 and best_churn <= 16:
            break

    if best_assign_list is None:
        raise InfeasibleLayoutError("Late RSVP repair could not find a 0-violation placement.")

    state.load_assignment(best_assign_list)
    moved_ops = [(f, init_assign[f], best_assign_list[f]) for f in range(F_orig) if best_assign_list[f] != init_assign[f]]
    return _build_result(2, moved_ops, best_assign_list[L])


def validate_rsvp_candidate(
    dataset: dict[str, Any],
    late_family: dict[str, Any],
) -> dict[str, Any]:
    """Fail-fast physical feasibility check before running search for a late RSVP."""
    tables = ensure_thermal_scores(
        dataset["tables"],
        dataset.get("heaters") if "warmth_score" not in dataset["tables"][0] else None,
        dataset.get("entrances") if "draught_score" not in dataset["tables"][0] else None,
    )
    families = list(dataset["families"]) + [late_family]
    max_cap = max((int(t["capacity"]) for t in tables), default=10)
    late_size = int(late_family["size"])
    late_wc = int(late_family.get("wheelchair_count", 0))
    late_slots = late_size + late_wc
    late_name = str(late_family.get("name", "Late Party"))

    if late_slots > max_cap:
        wc_note = f" ({late_size} + {late_wc} wheelchair)" if late_wc > 0 else ""
        half_a = late_size // 2
        half_b = late_size - half_a
        return {
            "feasible": False,
            "code": "INFEASIBLE_TABLE_CAPACITY",
            "reason": (
                f"Infeasible: {late_size}-guest undivided party '{late_name}' requires {late_slots} arc-slots"
                f"{wc_note}, exceeding the {max_cap}-slot round-table limit."
            ),
            "suggestion": (
                f"Split into two {half_a}- and {half_b}-guest tables or add a larger banquet table."
                if half_a != half_b
                else f"Split into two {half_a}-guest tables or add a larger banquet table."
            ),
        }

    total_cap = sum(int(t["capacity"]) for t in tables)
    total_slots = sum(int(f["size"]) + int(f.get("wheelchair_count", 0)) for f in families)
    if total_slots > total_cap:
        return {
            "feasible": False,
            "code": "INFEASIBLE_TENT_CAPACITY",
            "reason": (
                f"Infeasible: Adding {late_slots} arc-slots brings demand to {total_slots} slots, "
                f"exceeding {total_cap} total tent seats (short by {total_slots - total_cap} slots)."
            ),
            "suggestion": "Add 1–2 overflow round tables or remove unconfirmed reservations.",
        }

    aisle_tables = [t for t in tables if t["is_aisle_accessible"]]
    aisle_cap = sum(int(t["capacity"]) for t in aisle_tables)
    wc_slots = sum(
        int(f["size"]) + int(f.get("wheelchair_count", 0))
        for f in families
        if int(f.get("wheelchair_count", 0)) >= 1
    )
    if wc_slots > aisle_cap:
        return {
            "feasible": False,
            "code": "INFEASIBLE_WHEELCHAIR_AISLES",
            "reason": (
                f"Infeasible: Wheelchair families require {wc_slots} arc-slots, "
                f"exceeding {aisle_cap} seats across {len(aisle_tables)} aisle-accessible tables."
            ),
            "suggestion": "Widen an interior row into an aisle corridor to unlock more wheelchair tables.",
        }

    try:
        validate_and_prep(
            {
                "tables": tables,
                "heaters": dataset.get("heaters"),
                "entrances": dataset.get("entrances"),
                "families": families,
            }
        )
    except InfeasibleLayoutError as exc:
        return {
            "feasible": False,
            "code": "INFEASIBLE_CONSTRAINTS",
            "reason": str(exc),
            "suggestion": "Relax conflicting table constraints or increase eligible table capacity.",
        }

    return {
        "feasible": True,
        "code": "FEASIBLE",
        "reason": "All physical capacity, aisle, thermal, and conflict bounds satisfied.",
        "suggestion": None,
    }


def rescue_chilled_elders(
    dataset: dict[str, Any],
    current_assignment: dict[int, int],
    safe_warmth_threshold: float = 0.34,
) -> dict[str, Any]:
    """Minimal-disruption relocation of cold-sensitive/elder families chilled by heater outages.

    Targets families with cold_sensitivity >= 3 (and cold_sensitivity == 2 if needed)
    whose assigned table dropped below safe_warmth_threshold, using minimal swaps /
    relocations with non-elder families on warm tables while preserving 0 hard violations.
    """
    t0 = time.perf_counter()
    prob = validate_and_prep(dataset)
    cfg = TACTIC_PRESETS["elders_first"]
    state = _SolverState(prob, cfg)

    table_id_to_idx = {prob.table_ids[t]: t for t in range(prob.num_tables)}
    orig_assign = [-1] * prob.num_families
    for f in range(prob.num_families):
        orig_assign[f] = table_id_to_idx[int(current_assignment[prob.fam_ids[f]])]
    state.load_assignment(orig_assign)

    def _is_legal(f: int, t: int) -> bool:
        if not ((prob.fam_legal_mask[f] >> t) & 1):
            return False
        if state.table_used[t] + prob.fam_slots[f] > prob.table_cap[t]:
            return False
        return state.count_family_conflicts(f, t) == 0

    # Identify chilled elder/cold-sensitive families (prioritize cold_sensitivity == 3, then 2)
    chilled_fams = [
        f
        for f in range(prob.num_families)
        if prob.fam_cold[f] == 3 and prob.table_warmth[state.fam_table[f]] < safe_warmth_threshold
    ]
    if not chilled_fams:
        chilled_fams = [
            f
            for f in range(prob.num_families)
            if prob.fam_cold[f] >= 2 and prob.table_warmth[state.fam_table[f]] < safe_warmth_threshold
        ]
    chilled_fams.sort(
        key=lambda f: (-prob.fam_cold[f], prob.table_warmth[state.fam_table[f]], -prob.fam_size[f])
    )
    chilled_before = len(chilled_fams)

    # Order warm tables warmest-first
    warm_tables = sorted(
        [t for t in range(prob.num_tables) if prob.table_warmth[t] >= safe_warmth_threshold],
        key=lambda t: -prob.table_warmth[t],
    )
    if not warm_tables:
        # All heaters off: fall back to the warmest available tables above median
        warm_tables = sorted(range(prob.num_tables), key=lambda t: -prob.table_warmth[t])[:16]

    for f in chilled_fams:
        cur_t = state.fam_table[f]
        cur_w = prob.table_warmth[cur_t]

        # Option A: Direct move into an open warm legal table (0 extra guests displaced)
        best_reloc: tuple[tuple[int, float], int] | None = None
        for wt in warm_tables:
            if wt == cur_t or prob.table_warmth[wt] <= cur_w + 1e-4:
                continue
            if _is_legal(f, wt):
                # Prefer warmest table with least soft cost impact
                key = (prob.fam_size[f], -prob.table_warmth[wt])
                if best_reloc is None or key < best_reloc[0]:
                    best_reloc = (key, wt)

        if best_reloc is not None:
            state.move_family(f, best_reloc[1])
            continue

        # Option B: 1-for-1 swap with a non-elder family on a warm table
        best_swap: tuple[tuple[int, int, int, float], int, int] | None = None
        s_f = prob.fam_slots[f]
        state.move_family(f, -1)
        for wt in warm_tables:
            if wt == cur_t or prob.table_warmth[wt] <= cur_w + 1e-4:
                continue
            if not ((prob.fam_legal_mask[f] >> wt) & 1):
                continue
            for g in list(state.table_fams[wt]):
                if prob.fam_cold[g] >= 3:
                    continue  # Never push another cold-3 elder into the cold
                if not ((prob.fam_legal_mask[g] >> cur_t) & 1):
                    continue
                s_g = prob.fam_slots[g]
                if state.table_used[cur_t] + s_g > prob.table_cap[cur_t]:
                    continue
                if state.table_used[wt] - s_g + s_f > prob.table_cap[wt]:
                    continue
                state.move_family(g, -1)
                ok_f = _is_legal(f, wt)
                if ok_f:
                    state.move_family(f, wt)
                    ok_g = _is_legal(g, cur_t)
                    if ok_g:
                        # Minimize total guests moved, prefer moving low-cold & unlocked partner
                        key = (
                            prob.fam_size[f] + prob.fam_size[g],
                            prob.fam_cold[g],
                            prob.fam_locked[g],
                            -prob.table_warmth[wt],
                        )
                        if best_swap is None or key < best_swap[0]:
                            best_swap = (key, wt, g)
                    state.move_family(f, -1)
                state.move_family(g, wt)

        if best_swap is not None:
            _, wt, g = best_swap
            state.move_family(g, cur_t)
            state.move_family(f, wt)
            continue

        # Option C: 1-for-2 swap (swap chilled elder f with 2 smaller non-elder families on wt)
        best_1_2: tuple[tuple[int, int, int, float], int, int, int] | None = None
        for wt in warm_tables:
            if wt == cur_t or prob.table_warmth[wt] <= cur_w + 1e-4:
                continue
            if not ((prob.fam_legal_mask[f] >> wt) & 1):
                continue
            mems = list(state.table_fams[wt])
            for i in range(len(mems)):
                g1 = mems[i]
                if prob.fam_cold[g1] >= 3 or not ((prob.fam_legal_mask[g1] >> cur_t) & 1):
                    continue
                for j in range(i + 1, len(mems)):
                    g2 = mems[j]
                    if prob.fam_cold[g2] >= 3 or not ((prob.fam_legal_mask[g2] >> cur_t) & 1):
                        continue
                    s_12 = prob.fam_slots[g1] + prob.fam_slots[g2]
                    if state.table_used[cur_t] + s_12 > prob.table_cap[cur_t]:
                        continue
                    if state.table_used[wt] - s_12 + s_f > prob.table_cap[wt]:
                        continue
                    state.move_family(g1, -1)
                    state.move_family(g2, -1)
                    if _is_legal(f, wt):
                        state.move_family(f, wt)
                        if _is_legal(g1, cur_t):
                            state.move_family(g1, cur_t)
                            if _is_legal(g2, cur_t):
                                key = (
                                    prob.fam_size[f] + prob.fam_size[g1] + prob.fam_size[g2],
                                    prob.fam_cold[g1] + prob.fam_cold[g2],
                                    prob.fam_locked[g1] + prob.fam_locked[g2],
                                    -prob.table_warmth[wt],
                                )
                                if best_1_2 is None or key < best_1_2[0]:
                                    best_1_2 = (key, wt, g1, g2)
                            state.move_family(g1, -1)
                        state.move_family(f, -1)
                    state.move_family(g2, wt)
                    state.move_family(g1, wt)

        if best_1_2 is not None:
            _, wt, g1, g2 = best_1_2
            state.move_family(g1, cur_t)
            state.move_family(g2, cur_t)
            state.move_family(f, wt)
            continue

        # Restore f if no strictly warmer legal move was possible
        state.move_family(f, cur_t)

    hv, sc = state.recompute_objectives()
    moved_families = []
    for f in range(prob.num_families):
        if state.fam_table[f] != orig_assign[f]:
            moved_families.append(
                {
                    "family_id": prob.fam_ids[f],
                    "family_name": prob.fam_names[f],
                    "size": prob.fam_size[f],
                    "from_table": prob.table_ids[orig_assign[f]],
                    "to_table": prob.table_ids[state.fam_table[f]],
                }
            )
    total_guests = sum(prob.fam_size)
    guests_moved = sum(m["size"] for m in moved_families)
    guests_untouched = total_guests - guests_moved
    chilled_after = sum(
        1
        for f in range(prob.num_families)
        if prob.fam_cold[f] == 3 and prob.table_warmth[state.fam_table[f]] < safe_warmth_threshold
    )
    new_assign = {prob.fam_ids[i]: prob.table_ids[state.fam_table[i]] for i in range(prob.num_families)}
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "hard_violations": hv,
        "soft_penalty": round(sc, 3),
        "runtime_ms": round(elapsed_ms, 2),
        "assignment": new_assign,
        "diff": {
            "mode": "heater_rescue",
            "tier": 1,
            "tier_used": 1,
            "chilled_before": chilled_before,
            "chilled_after": chilled_after,
            "moved_families": moved_families,
            "moves": moved_families,
            "guests_moved": guests_moved,
            "moved_guests": guests_moved,
            "guests_untouched": guests_untouched,
            "untouched_guests": guests_untouched,
        },
    }
