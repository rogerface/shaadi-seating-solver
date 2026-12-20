# Shaadi Seating Solver

**Zero-violation constraint optimization, thermal floorplan simulation, minimal-disruption late RSVP repair, and live AWS Cedar policy governance for a 400-guest Indian winter wedding.**

> Built for **WeMakeDevs AWS Winter Hacks** · [Watch the Demo Video](YOUR_VIDEO_LINK_HERE)

---

## 1. The Winter Problem

Seating a **400-guest Indian winter wedding** across **42 round tables** (10 seats each, 420 total seats) is a tightly coupled spatial, thermal, and social constraint puzzle—not a simple list-sorting task:

- **Thermal Comfort & Heater Outages:** 11 grandparent/infant families (`cold_sensitivity = 3`) must stay clear of icy open tent entrances (`draught_score >= 0.50`) and sit near active patio heaters (`warmth_score` modeled via inverse-square falloff). If a heater runs out of gas mid-event, cold-sensitive elders must be re-balanced toward remaining warm zones.
- **Accessibility & Exact Arc-Slot Geometry:** 6 families include 7 wheelchair guests. Every wheelchair family requires one of the **16 aisle-accessible tables**, and each wheelchair consumes **1 extra arc-slot** (`effective_slots = size + wheelchair_count`), leaving 407 of 420 slots occupied before late additions.
- **Atomic Families & Social Conflicts:** Every family is an indivisible unit (never split across tables), and **6 pairs of feuding uncles** cannot share a table or sit at neighboring tables within **4.0 meters**.
- **Late RSVPs Without Chaos:** When a late VIP group arrives—such as the **+6 Sharma Family** (with 1 wheelchair = 7 arc-slots and an active feud with an existing uncle)—naive re-solving reshuffles nearly the entire tent. Venue planners need a surgical ejection chain that seats the late family with **0 hard violations** while leaving almost every existing guest untouched.

---

## 2. Why Deterministic Optimization (Not an LLM)

An LLM cannot reliably count 407 arc-slots across 42 tables, verify Euclidean distances `> 4.0m` on a 2D floorplan, or guarantee `0` constraint violations on every run.

`backend/solver.py` uses **100% pure Python standard library** deterministic optimization (zero OR-Tools, numpy, ML, or LLM calls in the solver):
- **Guaranteed Feasibility & Verifiable `0` Hard Violations:** A fail-fast validator (`validate_and_prep`) catches impossible capacity, wheelchair-aisle, thermal-safety, and conflict-clique scenarios in ~2–3 ms before search begins.
- **Sub-Second Performance:** Precompiled integer arrays and arbitrary-precision integer bitmasks make conflict and adjacency checks $O(1)$, solving all 5 tactics in **~90–125 ms** each.
- **Auditable Minimal-Disruption Diffs:** Late RSVP repair runs a Tier 0–2 ejection-chain search minimizing displaced guests, returning an exact `from_table -> to_table` diff (e.g., **16 of 400 guests moved · 384 untouched** for the +6 Sharma family).

---

## 3. How It Works & Architecture

```mermaid
flowchart LR
    UI["frontend/ (Vite + React + SVG Thermal Floorplan)<br/>Drag/Toggle Heaters · Role Switcher · Diff Arrows"]
    API["backend/api_server.py<br/>HTTP + CORS Bridge (:8000)"]
    CEDAR["backend/authz.py + seating.cedar<br/>AWS Cedar (cedarpy) Policy Engine"]
    SOLVER["backend/solver.py (Pure Python Stdlib)<br/>5 Parallel Tactics · Tier 0-2 RSVP Repair"]
    INFRA["infra/ (AWS SAM + Step Functions ASL + LocalStack)<br/>1769 MB Lambdas · Choice + Parallel Workflow"]

    UI -- "X-User-Role + JSON" --> API
    API -- "is_authorized()" --> CEDAR
    CEDAR -- "ALLOW / DENY + policy_ids" --> API
    API -- "ThreadPoolExecutor (5 workers)" --> SOLVER
    SOLVER -. "Mirrors cloud workflow" .-> INFRA
```

### 5 Parallel Solver Tactics
`api_server.py` races all 5 simulated-annealing tactic presets in parallel (`concurrent.futures.ThreadPoolExecutor`), mirroring the 5-branch `Parallel` state in `infra/statemachine.asl.json`, and picks the lowest soft-penalty layout with `0` hard violations:

| Tactic Preset | Strategy Focus | Hard Violations | Typical Runtime |
| --- | --- | :---: | :---: |
| `elders_first` | Seeds `cold_sensitivity == 3` & wheelchairs first with boosted thermal fairness weights | `0` | ~95–105 ms |
| `conflict_breaker` | Seeds highest conflict-degree families first with elevated 1-for-2 swap rate | `0` | ~90–110 ms |
| `slow_cool` | Higher initial temperature & slower cooling curve for broader soft-penalty search | `0` | ~114–126 ms |
| `frequent_reset` | Triggers 4-family pull-out deadlock resets every 1,200 iterations | `0` | ~120–142 ms |
| `side_cohesion` | Boosts bride/groom/VIP/friends table cohesion & soft affinity clustering | `0` | ~94–108 ms |

### Minimal-Disruption Late RSVP Repair (`repair_late_rsvp`)
- **Tier 0:** Direct placement into a legal open table (`0` guests moved).
- **Tier 1:** Move 1 small, unlocked, low-`cold_sensitivity` family to open seats to free space for the late family.
- **Tier 2:** Bounded ejection chain (2-hop / multi-hop branch-and-bound minimizing displaced guests). On the 400-guest scenario, seating the **+6 Sharma Family (1 wheelchair, uncle feud)** moves only **4 families (16 guests moved, 384 guests untouched)** in **~103–106 ms** with `0` hard violations across all 406 guests.

---

## 4. Where AWS Open-Source Tools Fit (Zero Cloud Lock-In)

- **AWS Cedar (`cedarpy` + `backend/policies/seating.cedar`):**
  Real policy-as-code authorization evaluated live on every `POST /api/solve`, `POST /api/rsvp`, and `POST /api/heaters/toggle` request via `X-User-Role`, returning `ALLOW`/`DENY` with exact policy IDs:
  - `LeadPlanner` (`permit-lead-planner-all`): permitted for `solve_layout`, `repair_rsvp`, `toggle_heater`, and `unlock_elder_table`.
  - `FamilyHost`: permitted for `repair_rsvp` (`permit-family-host-rsvp`), explicitly forbidden on `toggle_heater` (`forbid-family-host-toggle-heater`, protecting elders from cold), `solve_layout` (`forbid-family-host-full-solve`), and `unlock_elder_table` (`forbid-family-host-unlock-elder`).
  - `VenueUsher`: view-only; explicitly forbidden on all mutating actions (`forbid-venue-usher-mutations`).

- **AWS SAM CLI + Step Functions + LocalStack (`infra/`):**
  - `infra/template.yaml`: Defines 6 `python3.12` Lambda functions (`ScenarioFunction`, `PoliciesFunction`, `ValidateAndPrepFunction`, `SolveWorkerFunction`, `PickBestFunction`, `RepairRsvpFunction`) sized at `1769` MB RAM, `ShaadiHttpApi` (`AWS::Serverless::HttpApi` with CORS), and `SeatingSolverStateMachine` (`EXPRESS`).
  - `infra/statemachine.asl.json`: `Choice` state (`RouteRequestMode`) routing `mode == "rsvp"` to `RepairLateRsvp` and full solves through `ValidateAndPrep` → `RunFiveTacticsParallel` (5 branches) → `PickBestLayout`.
  - `infra/docker-compose.yml`: Optional LocalStack container (`localhost:4566`, `SERVICES=lambda,apigateway,stepfunctions,iam,s3`) to emulate the cloud stack locally with zero AWS account required.

---

## 5. Screenshots

![Interactive Thermal Floorplan & Late RSVP Diff](docs/floorplan.png)

![Live AWS Cedar Policy Enforcement](docs/cedar-deny.png)

---

## 6. Quick Start (Run Locally in 2 Terminals)

### Terminal 1 — Backend API & Cedar Policy Engine (`http://localhost:8000`)
```bash
# Create and activate a virtual environment, then install cedarpy
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
pip install -r backend/requirements.txt

# Start the HTTP + CORS API server
python backend/api_server.py
```

### Terminal 2 — Interactive SVG Floorplan UI (`http://localhost:5173`)
```bash
cd frontend
npm install
npm run dev
```
Open **`http://localhost:5173`** in your browser (`VITE_API_URL` defaults to `http://localhost:8000`).

### Run Automated Verification Suites
```bash
# 1. Solver verification: all 5 tactics (< 1.5s), fail-fast checks, Sharma Tier 2 diff
python backend/test_solver.py

# 2. AWS Cedar authorization verification across LeadPlanner, FamilyHost, VenueUsher
python backend/test_cedar.py
```

### Optional: LocalStack Cloud Emulation
```bash
docker compose -f infra/docker-compose.yml up -d
```

---

## 7. Project Structure

```text
shaadi-seating-solver/
├── backend/
│   ├── api_server.py          # Pure-stdlib HTTP + CORS server (:8000), ThreadPoolExecutor 5-tactic race
│   ├── authz.py               # AWS Cedar authorization evaluator using cedarpy
│   ├── dataset.py             # Deterministic 400-guest winter wedding & Sharma late-RSVP generator
│   ├── lambda_handlers.py     # AWS Lambda entrypoints for SAM / Step Functions
│   ├── policies/
│   │   └── seating.cedar      # Cedar RBAC policies (LeadPlanner, FamilyHost, VenueUsher)
│   ├── requirements.txt       # cedarpy==4.12.2 (solver.py itself remains pure stdlib)
│   ├── solver.py              # Pure-Python integer/bitmask solver, 5 tactics, Tier 0-2 repair
│   ├── test_cedar.py          # Cedar ALLOW/DENY verification suite
│   └── test_solver.py         # Solver hard-rule auditor, runtime benchmark & RSVP diff tests
├── frontend/
│   ├── index.html
│   ├── package.json           # Vite + React 18
│   ├── vite.config.js
│   └── src/
│       ├── App.jsx            # Interactive 42-table SVG floorplan, Cedar role strip & table inspector
│       ├── index.css          # Dark-slate command-center theme & SVG ripple/arrow animations
│       └── main.jsx
├── infra/
│   ├── docker-compose.yml     # LocalStack (localhost:4566) configuration
│   ├── statemachine.asl.json  # Step Functions ASL (Choice + 5-branch Parallel workflow)
│   └── template.yaml          # AWS SAM template (1769 MB Lambdas, HttpApi, StateMachine)
├── docs/                      # Demo screenshots (floorplan.png, cedar-deny.png)
├── SPEC.md
└── README.md
```

---

## 8. Future Roadmap

- **Manual VIP Table Pinning (`unlock_elder_table`):** Expose UI lock/pin toggles on elder and VIP tables enforced directly by the `unlock_elder_table` Cedar action already defined in `backend/policies/seating.cedar`.
- **Targeted Guest Notifications (Amazon SNS / WhatsApp):** Trigger automated table-change alerts exclusively to the families listed in `diff.moved_families` after a Late RSVP repair.
- **Exact CP-SAT Optimality Benchmarking:** Benchmark the sub-150 ms simulated annealing soft-penalty scores against an offline OR-Tools CP-SAT solver across synthetic wedding seeds.
- **One-Command Cloud Deployment (`sam deploy`):** Deploy `infra/template.yaml` to live AWS Lambda, HTTP API Gateway, and Step Functions Express, pointing `VITE_API_URL` at the provisioned `HttpApiUrl` output.
