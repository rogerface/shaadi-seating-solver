# ShaadiSolver — Winter Tent Seating Command Center

> **Winter Hacks (WeMakeDevs × AWS Builder Center)** submission for **Shaadi Seating Solver**

![Python 3.12](https://img.shields.io/badge/Python-3.12%20Pure%20Stdlib%20Solver-252338?style=flat-square)
![AWS Cedar](https://img.shields.io/badge/AWS%20Cedar-cedarpy%204.12.2-146C43?style=flat-square)
![AWS SAM + Step Functions](https://img.shields.io/badge/AWS-SAM%20%7C%20Step%20Functions%20%7C%20LocalStack-D97706?style=flat-square)
![React + Vite](https://img.shields.io/badge/Frontend-React%2018%20%2B%20Vite%20SVG-0284C7?style=flat-square)

A deterministic constraint-optimization engine and live thermal floorplan command center that seats **400 guests (90 undivided families)** across **42 round tables** in a 7°C Indian winter wedding shamiyana with **0 hard violations**. Supports minimal-disruption live repair for late RSVPs and heater outages, backed by real-time **AWS Cedar** role-based policy enforcement.

🎥 **Demo Video (< 3 min):** [Add Unlisted YouTube Link Here]

---

## Screenshots

| Solved Thermal Floorplan, Late RSVP Ripple & KPI Dashboard | Live AWS Cedar Enforcement (`VenueUsher` → `CEDAR DENY`) |
| :---: | :---: |
| ![Interactive Thermal Floorplan & Late RSVP Diff](docs/floorplan.png) | ![Live AWS Cedar Policy Enforcement](docs/cedar-deny.png) |

---

## The Hard Problem & What It Solves

LLM text generation hallucinates seat counts and breaks spatial math. **ShaadiSolver** replaces probabilistic guessing with a pure Python standard-library optimizer (`backend/solver.py`) using flat integer arrays and bitmasks to enforce **4 hard constraints at 0 violations**:

1. **Capacity & Undivided Families:** 10 arc-slots per round table (420 total seats). Families are atomic units and never split; each wheelchair guest reserves **1 extra arc-slot** (`size + wheelchair_count`).
2. **Wheelchair Accessibility:** All wheelchair families must sit at the 16 aisle-accessible tables bordering the `MAIN WHEELCHAIR AISLE`.
3. **Elder Thermal & Draught Safety:** Cold-sensitive elder/infant families (`cold_sensitivity = 3`) are kept warm (`warmth_score` via inverse-square heater falloff) and barred from high-draught zones near `Main West Gate` and `North-East Garden Flap` (`draught_score >= 0.50`).
4. **Feud Separation (`> 4.0m`):** Active conflict pairs (6 feuding uncle pairs + late-RSVP rivalries) cannot share a table or sit within **4.0 meters**, visually inspectable via the **`Conflict Links`** overlay and per-table rival distances.

---

## Key Features

- **5-Tactic Parallel Solver Leaderboard:** `backend/api_server.py` races all 5 simulated-annealing presets (`conflict_breaker`, `slow_cool`, `frequent_reset`, `side_cohesion`, `elders_first`) concurrently via `ThreadPoolExecutor` in **~90–150 ms** each and picks the lowest soft-penalty layout with `0` hard violations.
- **Minimal-Disruption Late RSVP Repair (`+6 Sharma, WC + Conflict`):** Seats a late 6-guest, 1-wheelchair, conflict-bearing family via Tier 0–2 ejection chains (`POST /api/rsvp`), moving only **17 of 400 guests** and leaving **383 (~95.8%) untouched**.
- **Live Thermal Floorplan & Heater Outage Rescue:** Drag patio heaters (`H1`–`H4`) to recalculate warmth live or click any heater for *"Out of Gas"*. If elders drop into a chilled zone (`warmth_score < 0.34`), one-click **`Rescue Elders`** (`POST /api/rescue-elders`) swaps only affected elder tables back to warmth (`chilled 3 → 0`, **373 untouched**, `0` hard violations) without reshuffling the tent.
- **Fail-Fast Infeasibility Validation (`Test Impossible (+12)`):** Pre-flight checks (`POST /api/validate-rsvp`) deterministically reject impossible requests—such as a 12-guest undivided party with a wheelchair (`13` arc-slots > `10`-slot table limit)—returning `INFEASIBLE_TABLE_CAPACITY` with an exact split suggestion.
- **Wedding-Day Export (`Export CSV`) & Table Inspector:** One-click `shaadi-seating-plan.csv` download plus per-table inspection (warmth %, draught %, aisle access, seated families, wheelchair arc-slots, and live rival distances like `Feud vs. Verma · 8.4m safe`).

---

## Where AWS Fits (Open-Source Local First, Cloud-Ready)

### 1. Live AWS Cedar (`cedarpy` + `backend/policies/seating.cedar`)
Every mutating endpoint (`POST /api/solve`, `POST /api/rsvp`, `POST /api/rescue-elders`, `POST /api/heaters/toggle`) evaluates the `X-User-Role` header against `Floorplan::"wedding-tent"` via `cedarpy.is_authorized()` before touching the solver—returning HTTP `403` with the exact Cedar policy ID on `DENY`:

| Role | `solve_layout` | `repair_rsvp` / `rescue-elders` | `toggle_heater` | `unlock_elder_table` | Enforcing Policy IDs |
| --- | :---: | :---: | :---: | :---: | --- |
| **`LeadPlanner`** | `ALLOW` | `ALLOW` | `ALLOW` | `ALLOW` | `permit-lead-planner-all` |
| **`FamilyHost`** | `DENY` (403) | `ALLOW` | `DENY` (403) | `DENY` (403) | `permit-family-host-rsvp`, `forbid-family-host-toggle-heater`, `forbid-family-host-full-solve`, `forbid-family-host-unlock-elder` |
| **`VenueUsher`** | `DENY` (403) | `DENY` (403) | `DENY` (403) | `DENY` (403) | `forbid-venue-usher-mutations` |

### 2. AWS Step Functions, SAM CLI & LocalStack (`infra/`)
- **Step Functions (`infra/statemachine.asl.json`):** `Choice` state (`RouteRequestMode`) routes `mode == "rsvp"` to `RepairLateRsvp` and full solves through `ValidateAndPrep` → 5-branch `Parallel` tactic fan-out (`RunFiveTacticsParallel`) → `PickBestLayout`.
- **AWS SAM (`infra/template.yaml`):** Provisions 6 Python 3.12 Lambdas sized at `1769` MB RAM (`ScenarioFunction`, `PoliciesFunction`, `ValidateAndPrepFunction`, `SolveWorkerFunction`, `PickBestFunction`, `RepairRsvpFunction`), `ShaadiHttpApi` (`HTTP API` + CORS), and `SeatingSolverStateMachine` (`EXPRESS`).
- **LocalStack (`infra/docker-compose.yml`):** Emulates `lambda,apigateway,stepfunctions,iam,s3` on `localhost:4566` with zero AWS account required.

---

## Architecture & Quick Start

### Project Structure
```text
shaadi-seating-solver/
├── backend/
│   ├── api_server.py           # Pure-stdlib HTTP + CORS server (:8000) & ThreadPoolExecutor race
│   ├── authz.py                # AWS Cedar authorization evaluator (cedarpy)
│   ├── dataset.py              # Deterministic 400-guest winter wedding & Sharma late-RSVP data
│   ├── lambda_handlers.py      # AWS Lambda entrypoints mapped by infra/template.yaml
│   ├── policies/seating.cedar  # Cedar RBAC policies (LeadPlanner, FamilyHost, VenueUsher)
│   ├── requirements.txt        # cedarpy==4.12.2 (solver.py remains pure stdlib)
│   ├── solver.py               # Pure-Python solver, 5 tactics, Tier 0–2 repair, elder rescue, fail-fast
│   ├── test_cedar.py           # Cedar ALLOW/DENY verification suite
│   └── test_solver.py          # Independent hard-rule auditor, benchmarks, rescue & fail-fast tests
├── frontend/
│   ├── index.html              # Loads Plus Jakarta Sans
│   ├── package.json            # Vite 5 + React 18
│   ├── vite.config.js          # Dev server on :5173
│   └── src/
│       ├── App.jsx             # Light-canvas command center, SVG floorplan, Cedar strip & CSV export
│       ├── index.css           # #F4F4F1 / #252338 / pastel editorial theme & SVG animations
│       └── main.jsx
├── infra/
│   ├── docker-compose.yml      # LocalStack (:4566)
│   ├── statemachine.asl.json   # Step Functions Choice + 5-branch Parallel ASL
│   └── template.yaml           # AWS SAM template (1769 MB Lambdas, HttpApi, StateMachine)
├── docs/
│   ├── floorplan.png           # Solved floorplan & Late RSVP diff screenshot
│   └── cedar-deny.png          # Live VenueUsher CEDAR DENY screenshot
├── SPEC.md
└── README.md
```

### Run Locally (2 Terminals)

**Terminal 1 — Backend API & Cedar Policy Engine (`http://localhost:8000`):**
```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
pip install -r backend/requirements.txt
python backend/api_server.py
```

**Terminal 2 — Interactive SVG Command Center (`http://localhost:5173`):**
```bash
cd frontend
npm install
npm run dev
```

### Run Automated Test Suites
```bash
python backend/test_solver.py   # 5 tactics (< 150 ms), Sharma Tier 2, elder rescue, +12 fail-fast
python backend/test_cedar.py    # Cedar ALLOW/DENY assertions across LeadPlanner, FamilyHost, VenueUsher
```

### Optional: LocalStack Emulation
```bash
docker compose -f infra/docker-compose.yml up -d
```
