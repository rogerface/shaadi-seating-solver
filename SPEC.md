# Shaadi Seating Solver — Project Spec

## Goal
Seat ~400 guests at an Indian winter wedding across 42 round tables (10 seats each,
~5% slack for late RSVPs) with zero hard-rule violations, then adjust cleanly when
a late family RSVPs without reshuffling the whole tent.

## Strict Constraints (Do NOT violate)
- Pure Python standard library only inside `backend/solver.py` (no OR-Tools, numpy,
  ML/MLP, or LLM calls inside the solver).
- Never split a family across tables. Each family is an atomic unit.
- No chatbot UI. The product is a visual constraint-optimization floorplan.

## Data Model (Use plain integer arrays inside the hot optimization loop)
- Tables (42): id, x, y, capacity (10), is_aisle_accessible (bool), warmth_score,
  draught_score.
  - Warmth computed from placed patio heaters/bonfires (inverse-square falloff).
  - Draught computed from open tent entrances (directional cone falloff).
- Families (~88–95, ~400 guests total): id, name, size, wheelchair_count
  (each wheelchair consumes 1 extra arc-slot of capacity), cold_sensitivity (0–3;
  3 = grandparents/infants), family_side (bride/groom/vip/friends), is_locked
  (high churn penalty for VIPs/elders), hard_conflict_ids (same table OR adjacent
  table within 4m forbidden), soft_affinity_ids.

## Hard Rules (Must reach 0 violations)
1. Seats used + extra wheelchair arc-slots less than or equal to table capacity.
2. Any family with wheelchair_count >= 1 must sit at an aisle-accessible table.
3. Any family with cold_sensitivity == 3 cannot sit in a high-draught table.
4. Hard conflict pairs cannot share a table or sit at tables within 4.0 meters.

## Solver Architecture
1. **Fail-fast validator** (pre-solve): check seat count, wheelchair-accessible
   table count, and conflict impossibility before searching. Return actionable
   error text if infeasible.
2. **Greedy seed**: place most-constrained families first (wheelchairs, then
   cold_sensitivity == 3, then largest conflict count + size).
3. **Two-stage Guided Swaps (Simulated Annealing)**:
   - Stage 1: minimize hard violations to 0 first.
   - Stage 2: lock hard violations at 0; minimize soft penalties (warmth fairness,
     group affinity, side cohesion).
   - Moves: 70% targeted at currently violating families, 30% random; include
     both 1-for-1 swaps, single-family relocations, and 1-for-2 swaps.
   - Deadlock breaker: pull out the 4 worst families and re-seat them if stuck
     for ~3,000 iterations.
   - Always track and return the best solution ever seen.
4. **5 Tactic Presets** (for AWS Step Functions Parallel workers):
   `elders_first`, `conflict_breaker`, `slow_cool`, `frequent_reset`,
   `side_cohesion`.
5. **Minimal-Disruption Late RSVP Repair**:
   - Tier 0: Direct fit into a legal table with open seats (0 guests moved).
   - Tier 1: Move 1 small flexible family to open seats, place late family in the
     freed slot (prefer moving low cold_sensitivity, unlocked families).
   - Tier 2 (if needed): 2-hop ejection chain minimizing total guests displaced.
   - Output an explicit `diff` listing every moved family (`from_table` -> `to_table`),
     total guests moved, and total guests untouched.

## Target AWS Open-Source Stack (100% Local — NO AWS Account Required)
- `backend/`: pure Python Lambda handlers (`validate_and_prep`, `solve_worker`,
  `pick_best`, `repair_rsvp`), plus optional **Cedar** authorization policies
  (governing who can unlock VIP/elder tables or override hard conflicts).
- `infra/`: **AWS SAM CLI** `template.yaml` + Step Functions ASL (Parallel 5
  solver tactics + Choice branch for late-RSVP repair) configured to deploy and
  run locally against **LocalStack** (`http://localhost:4566`).
- `frontend/`: Vite + React + SVG interactive floorplan connecting to the
  local API Gateway endpoint on LocalStack (with a fallback local dev runner).
- Include a clear `docker-compose.yml` + 1-command local setup in `README.md`
  so judges can run everything without AWS credentials.