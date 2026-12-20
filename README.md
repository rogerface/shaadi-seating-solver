<div align="center">

# Shaadi Seating Solver

**Deterministic constraint engine & live thermal floorplan for seating 400 guests at a 7°C Indian winter wedding — in under a second, with zero broken rules and live AWS Cedar governance.**

*Winter Hacks (WeMakeDevs × AWS Builder Center) · Built for the **Shaadi Seating Solver** brief*

[![Python 3.12](https://img.shields.io/badge/Solver-Python%203.12%20Pure%20Stdlib-252338?style=for-the-badge)](backend/solver.py)
[![AWS Cedar](https://img.shields.io/badge/AWS%20Cedar-cedarpy%204.12.2%20(Live)-146C43?style=for-the-badge)](backend/policies/seating.cedar)
[![AWS Step Functions & SAM](https://img.shields.io/badge/AWS-SAM%20%7C%20Step%20Functions%20%7C%20LocalStack-D97706?style=for-the-badge)](infra/)
[![React 18 + Vite](https://img.shields.io/badge/UI-React%2018%20%2B%20Live%20SVG-0284C7?style=for-the-badge)](frontend/src/App.jsx)

### 🎥 **Demo Video:** [Watch the Demo Video ](https://www.youtube.com/watch?v=2aZGNAWQzb4)

</div>

---

## Why This Matters

Every Indian winter wedding faces the same real-world nightmare: **400 guests, 90 undivided families, 42 round tables, icy tent entrances, limited heaters, wheelchairs, and feuding uncles** — and then one VIP family RSVPs at the last minute.

Asking an LLM to solve this fails immediately: it hallucinates seat counts, splits families, drops wheelchairs onto tight interior tables, and forces a full reshuffle whenever one detail changes. **ShaadiSolver replaces guesswork with exact math, physical thermal modeling, minimal-disruption repair, and live policy enforcement.**

| Hard Operational Result | Verified Live Output |
| :--- | :---: |
| **Hard Constraint Violations** | **`0`** (across initial solve, Late RSVP & heater rescue) |
| **Total Capacity Packed** | **`414 / 420` arc-slots** (`91` families · `406` guests · `6` spare slots) |
| **Elder Thermal & Draught Safety** | **`11 / 11`** cold-sensitive families warm & clear of icy gates |
| **Wheelchair Aisle Access** | **`7 / 7`** wheelchair families on aisle tables (`+1` arc-slot each) |
| **Feud Separation (`> 4.0m` rule)** | **`7 / 7`** rival pairs separated (**min `5.00m`** achieved) |
| **Warmth Fairness Score** | **`96.1%`** weighted elder & cold-sensitivity comfort |
| **Late RSVP Disruption (`+6 Sharma`)** | **`17 / 400` moved · `383` untouched (`95.8%` stable)** |
| **Heater Outage Rescue (`H2 OFF`)** | **`3 → 0` chilled elder tables · `373` untouched · `0` violations** |
| **Impossible Request (`+12` + WC)** | **Rejected in `O(1)`** (`13 > 10` slots) · **0 edits to live plan** |

---

## Screenshots

| Solved Thermal Floorplan, Late RSVP Ripple & KPI Dashboard | Live AWS Cedar RBAC (`VenueUsher` → HTTP `403 CEDAR DENY`) |
| :---: | :---: |
| ![Solved Thermal Floorplan & Late RSVP Diff](docs/floorplan.png) | ![Live AWS Cedar Policy Enforcement](docs/cedar-deny.png) |

---

## Architecture — Local-First, Cloud-Ready

Everything runs locally with **zero AWS bill or account required**, while mirroring a production serverless fan-out topology in `infra/`.

```mermaid
flowchart LR
    UI["React 18 + SVG Command Center<br/>(Live heaters, inspector, diff, CSV)"]
    API["HTTP API Server (:8000)<br/>or AWS ShaadiHttpApi"]
    CEDAR{"Live AWS Cedar Gate<br/>cedarpy.is_authorized()<br/>backend/policies/seating.cedar"}
    DENY["HTTP 403 CEDAR DENY<br/>Exact forbid-* Policy ID"]
    FAST{"O(1) Fail-Fast<br/>Pre-Flight Validator"}
    INF["INFEASIBLE_TABLE_CAPACITY<br/>+ Split Suggestion (Plan Untouched)"]

    subgraph ENGINE ["Pure-Python Deterministic Engine (backend/solver.py)"]
        RACE["5-Tactic Parallel Race<br/>(ThreadPoolExecutor / Step Functions Parallel)"]
        RSVP["Minimal-Disruption Repair<br/>(Tier 0 → Tier 1 → Tier 2 Ejection Chain)"]
        RESCUE["Targeted Heater-Outage Rescue<br/>(Swap Chilled Elders Only)"]
    end

    UI -->|"X-User-Role header"| API
    API -->|"Mutating routes"| CEDAR
    CEDAR -->|"DENY"| DENY
    CEDAR -->|"ALLOW"| FAST
    FAST -->|"Violates physical limits"| INF
    FAST -->|"Feasible"| RACE
    FAST -->|"Late RSVP"| RSVP
    CEDAR -->|"Heater OFF"| RESCUE
    RACE --> AUDIT["Independent Hard-Rule Auditor<br/>(0 Violations Verified)"]
    RSVP --> AUDIT
    RESCUE --> AUDIT
    AUDIT -->|"Layout + Diff + Leaderboard"| UI
```

---

## The 4 Hard Rules (Zero Tolerance)

Every layout is independently checked by a separate auditor after solving and after every repair:

1. **Undivided Families & Wheelchair Geometry:** Every round table has **10 arc-slots** (`420` total). Families are atomic (never split), and each wheelchair guest reserves **+1 extra arc-slot** (`size + wheelchair_count`).
2. **Wheelchair Aisle Access:** Every wheelchair family must sit at one of the **16 aisle-accessible tables** bordering the `MAIN WHEELCHAIR AISLE`.
3. **Elder Thermal & Draught Safety:** Cold-sensitive families (`cold_sensitivity = 3`) are warmed via inverse-square heater falloff and barred from high-draught zones near `Main West Gate` and `North-East Garden Flap` (`draught_score >= 0.50`).
4. **Feud Separation (`> 4.0m`):** Active rival pairs (6 base + late-RSVP rivalries) can never share a table or sit within **4.0 meters**. Toggle **`Conflict Links`** in the sidebar to inspect every pair visually, or click any table to see live rival clearances (e.g., `T-11 · Feud vs. Singhania · 8.0m safe`).

---

## Core Optimizations & Engineering Decisions

### 1. Why Race 5 Parallel Tactics? (Measured Proof)
A single heuristic frequently gets stuck in local optima. `backend/api_server.py` runs **5 simulated-annealing presets concurrently** via `ThreadPoolExecutor` (mirrored by a 5-branch `Parallel` state in `infra/statemachine.asl.json`) and selects the zero-violation winner with the **lowest soft-penalty score**:

| Rank | Tactic | Strategy Focus | Soft Penalty | Live Runtime | Hard Violations |
| :---: | :--- | :--- | :---: | :---: | :---: |
| **1** | **`conflict_breaker`** *(Winner)* | Untangles tight rival pairs early | **`189.0 pts`** | `465 ms` | `0` |
| 2 | `slow_cool` | Gentler cooling for deeper refinement | `206.5 pts` | `453 ms` | `0` |
| 3 | `frequent_reset` | Periodic restarts to escape traps | `210.6 pts` | `420 ms` | `0` |
| 4 | `side_cohesion` | Keeps bride & groom sides naturally grouped | `229.7 pts` | `350 ms` | `0` |
| 5 | `elders_first` | Locks elder warmth earliest | `269.3 pts` | `245 ms` | `0` |

> **Impact:** Running 5 tactics in parallel cut soft penalty by **80.3 points (`29.8%` better)** compared to running `elders_first` alone — in under half a second.

### 2. Zero-Dependency Pure-Python Core
`backend/solver.py` uses **zero third-party math/ML packages** — just Python 3.12 stdlib with **flat integer arrays and bitmasks** for fast incremental constraint checks, clean cold starts on AWS Lambda, and zero dependency bloat.

### 3. Escalating Minimal-Disruption Repair (Tier 0 → Tier 2)
When a late VIP RSVP arrives (`POST /api/rsvp`), ShaadiSolver protects the existing wedding floorplan instead of re-solving 400 guests from scratch:
- **Tier 0:** Seat directly into an open aisle table.
- **Tier 1:** Single 1-to-1 family swap.
- **Tier 2:** Short ejection chain across nearby tables.

**Verified trace — `+6 Sharma Family` (1 WC + Feud vs. Singhania):**
- Placed **`Sharma` → `T-11`** (`10/10`, Aisle OK, `8.0m` safe from Singhania).
- **6 cascading moves (`17` guests moved, `383` untouched):** `Shah` (`T-11 → T-18`), `Bajaj` (`T-11 → T-20`), `Brar` (`T-20 → T-11`), `Sabharwal` (`T-03 → T-07`), `Sethi` (`T-18 → T-03`), `Tandon` (`T-11 → T-34`).

### 4. Targeted Heater-Outage Rescue (Winter Failure Mode)
Clicking any patio heater (`H1`–`H4`) toggles *"Out of Gas"*, instantly recalculating inverse-square warmth across all 42 tables. When cold-sensitive elders drop below safe warmth (`warmth_score < 0.34`), an alert banner triggers one-click **`Rescue Elders`** (`POST /api/rescue-elders`), swapping **only** affected elder tables with non-elder families on warm tables (`3 → 0` chilled tables, **`373` untouched**, `0` violations).

### 5. `O(1)` Pre-Flight Fail-Fast Validation
Before spending compute, `POST /api/validate-rsvp` checks mathematical feasibility (single-family arc-slot limit, total tent capacity, accessible table supply). Impossible requests fail cleanly without disturbing the seated floorplan.

---

## Real-World Edge Cases Handled

| Edge Case | Naive Failure Mode | ShaadiSolver Behavior |
| :--- | :--- | :--- |
| **Last-minute VIP RSVP (`+6 Sharma`, WC + feud)** | Breaks aisle rule or scrambles 400 guests | Tier 2 ejection chain moves **`17`**, leaves **`383` untouched** |
| **Heater dies mid-wedding (`H1`–`H4` OFF)** | Elders silently freeze near dark corners | Thermal map flags chilled tables live; **`Rescue Elders`** repairs them in isolation |
| **Heater dragged to a new spot** | Warmth ratings go stale | Drag-and-drop updates all 42 table warmth scores live |
| **Impossible party (`+12` undivided + WC)** | Solver hangs or crams 13 slots into 10 seats | Returns `INFEASIBLE_TABLE_CAPACITY` + suggests splitting into two tables of 6 |
| **Cold drafts at entrances** | Grandparents placed by icy gates | `draught_score >= 0.50` hard-blocks `cold_sensitivity = 3` families |
| **Feuding uncles too close** | Rivals share a table or brush past each other | Enforces `> 4.0m` (`min 5.00m` verified) + **`Conflict Links`** overlay |
| **Unauthorized staff edits plan** | Usher triggers full re-solve or shuts heaters | Live **AWS Cedar** returns HTTP `403` with exact `forbid-*` policy ID |
| **Day-of catering & usher handoff** | Locked inside a dev screen | One-click **`Export CSV`** downloads `shaadi-seating-plan.csv` (comma-escaped) |

---

## Where AWS Fits (Honest Breakdown)

| Component | Status | How It's Used |
| :--- | :---: | :--- |
| **AWS Cedar** (`cedarpy==4.12.2`) | **Live in App** | Evaluates every mutating request (`X-User-Role`) against `Floorplan::"wedding-tent"` in `backend/policies/seating.cedar` **before** calling the solver |
| **AWS Step Functions** (`infra/statemachine.asl.json`) | **Cloud-Ready IaC** | `Choice` (`RouteRequestMode`) routes late RSVPs to `RepairLateRsvp` and full solves through `ValidateAndPrep` → 5-branch `Parallel` (`RunFiveTacticsParallel`) → `PickBestLayout` |
| **AWS SAM CLI** (`infra/template.yaml`) | **Cloud-Ready IaC** | Provisions 6 Python 3.12 Lambdas sized at **`1769 MB` RAM** (`1` full vCPU each for consistent parallel latency), `ShaadiHttpApi` (CORS), and `SeatingSolverStateMachine` (`EXPRESS`) |
| **LocalStack** (`infra/docker-compose.yml`) | **Local Emulation** | Emulates `lambda,apigateway,stepfunctions,iam,s3` on `localhost:4566` with zero AWS credentials |

### Live AWS Cedar Policy Matrix (`backend/policies/seating.cedar`)

| Role | `solve_layout` | `repair_rsvp` / `rescue-elders` | `toggle_heater` | `unlock_elder_table` | Enforcing Policy IDs |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`LeadPlanner`** | `ALLOW` | `ALLOW` | `ALLOW` | `ALLOW` | `permit-lead-planner-all` |
| **`FamilyHost`** | `DENY` (403) | `ALLOW` | `DENY` (403) | `DENY` (403) | `permit-family-host-rsvp`, `forbid-family-host-toggle-heater`, `forbid-family-host-full-solve`, `forbid-family-host-unlock-elder` |
| **`VenueUsher`** | `DENY` (403) | `DENY` (403) | `DENY` (403) | `DENY` (403) | `forbid-venue-usher-mutations` |

---

## Judge's 60-Second Interactive Walkthrough

1. Keep role on **`Lead Planner`** → click **`Solve (5 Parallel Tactics) ↗`** → confirm **`0` Hard Violations**, **`11/11`** elders, **`6/6`** wheelchairs, **`6/6`** feuds, **`96.1%`** warmth fairness, and the live 5-tactic leaderboard.
2. Toggle **`Conflict Links`** in the left sidebar to visually inspect every separated rival pair.
3. Click **`🔥 H2: ON`** off → click **`Rescue Elders`** inside the alert banner to save chilled elders without reshuffling the tent (then toggle `H2` back ON).
4. Click **`+ Late RSVP (+6 Sharma, WC + Conflict)`** → inspect the gold ripple arrows, **`Table Inspector · T-11`** (`Feud vs. Singhania · 8.0m safe`), and **`Only 17 of 400 guests moved · 383 untouched`**.
5. Click **`Test Impossible (+12)`** → see the instant **`FAIL-FAST · INFEASIBLE`** diagnostic card with split recommendation (live plan untouched).
6. Switch role to **`Venue Usher`** → click **`Solve`** → verify the live HTTP `403` **`CEDAR DENY`** card (`forbid-venue-usher-mutations`), and open **`Cedar Policies`** in the sidebar.
7. Click **`Export CSV`** to download `shaadi-seating-plan.csv`.

---

## Quick Start & Tests

### Run Locally (2 Terminals)

**Terminal 1 — Backend API & Live AWS Cedar (`http://localhost:8000`):**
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

### Verify Solver Rules & Cedar RBAC
```bash
python backend/test_solver.py   # Independent rule auditor, 5-tactic benchmarks, Tier 2 repair, elder rescue, +12 fail-fast
python backend/test_cedar.py    # ALLOW/DENY assertions across LeadPlanner, FamilyHost & VenueUsher
```

### Optional: Emulate AWS Locally with LocalStack
```bash
docker compose -f infra/docker-compose.yml up -d
```

---

## Repository Structure

```text
shaadi-seating-solver/
├── backend/
│   ├── api_server.py           # Pure-stdlib HTTP + CORS server (:8000) & ThreadPoolExecutor race
│   ├── authz.py                # Live AWS Cedar evaluator (cedarpy)
│   ├── dataset.py              # Deterministic 400-guest winter wedding & Sharma late-RSVP data
│   ├── lambda_handlers.py      # AWS Lambda entrypoints mapped by infra/template.yaml
│   ├── policies/seating.cedar  # Cedar RBAC policies (LeadPlanner, FamilyHost, VenueUsher)
│   ├── requirements.txt        # cedarpy==4.12.2 (solver.py remains pure stdlib)
│   ├── solver.py               # Core optimizer, 5 tactics, Tier 0–2 repair, elder rescue, fail-fast
│   ├── test_cedar.py           # Cedar ALLOW/DENY test suite
│   └── test_solver.py          # Independent auditor, benchmarks, rescue & fail-fast tests
├── frontend/
│   ├── index.html              # Plus Jakarta Sans typography
│   ├── package.json            # Vite 5 + React 18
│   ├── vite.config.js          # Dev server (:5173)
│   └── src/
│       ├── App.jsx             # Single-screen command center, SVG floorplan, Cedar card & CSV export
│       ├── index.css           # Editorial light-canvas theme (#F4F4F1 / #252338 / pastel accents)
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

---

## What's Next
- Deploy `infra/template.yaml` directly to AWS API Gateway + Lambda + Express Step Functions with DynamoDB persistence for multi-day wedding schedules (Haldi → Sangeet → Reception).
- Generate printable QR table cards linked from the exported CSV so guests scan their name at the tent gate and get routed straight to their table.