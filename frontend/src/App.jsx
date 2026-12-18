import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";

const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

// SVG coordinate mapping for 32m x 26m tent floorplan
const SVG_W = 960;
const SVG_H = 650;
const PAD_X = 52;
const PAD_Y = 44;
const WORLD_W = 31.0;
const WORLD_H = 25.0;
const TABLE_R = 25;

const toSvgX = (x) => PAD_X + (x / WORLD_W) * (SVG_W - PAD_X * 2);
const toSvgY = (y) => PAD_Y + (y / WORLD_H) * (SVG_H - PAD_Y * 2);
const toWorldX = (sx) => Math.max(1.0, Math.min(29.8, ((sx - PAD_X) / (SVG_W - PAD_X * 2)) * WORLD_W));
const toWorldY = (sy) => Math.max(1.2, Math.min(24.0, ((sy - PAD_Y) / (SVG_H - PAD_Y * 2)) * WORLD_H));

function computeClientWarmth(tables, heaters, baselineMaxWarmth) {
  const rawW = tables.map((tbl) => {
    let w = 0;
    for (const h of heaters) {
      if (!h.enabled || (h.power ?? 1) <= 0) continue;
      const dx = tbl.x - h.x;
      const dy = tbl.y - h.y;
      w += (h.power ?? 1.0) / (dx * dx + dy * dy + 4.0);
    }
    return w;
  });
  const maxW = Math.max(baselineMaxWarmth || 0.25, ...rawW, 0.0001);
  return tables.map((tbl, idx) => ({
    ...tbl,
    warmth_score: Number(Math.min(1.0, rawW[idx] / maxW).toFixed(4)),
  }));
}

function computeClientWarmthFairness(tables, families, assignment) {
  if (!assignment) return null;
  const tblById = new Map(tables.map((t) => [t.id, t]));
  let num = 0;
  let den = 0;
  for (const fam of families) {
    const cold = fam.cold_sensitivity || 0;
    if (cold <= 0) continue;
    const tid = assignment[String(fam.id)] ?? assignment[fam.id];
    const tbl = tblById.get(tid);
    if (!tbl) continue;
    const target = 0.22 + 0.11 * cold;
    const sat = Math.min(1.0, tbl.warmth_score / target);
    const weight = cold * fam.size;
    num += weight * sat;
    den += weight;
  }
  return den > 0 ? Number(((100 * num) / den).toFixed(1)) : 100.0;
}

function lerp(a, b, t) {
  return Math.round(a + (b - a) * Math.max(0, Math.min(1, t)));
}

function tableThermalColors(warmth, draught, isHighDraught) {
  // Cold draughty zone -> icy cyan-blue; warm heater zone -> amber-gold; neutral -> slate
  if (isHighDraught && warmth < 0.34) {
    const cMix = Math.min(1, draught);
    const r = lerp(22, 14, cMix);
    const g = lerp(42, 82, cMix);
    const b = lerp(74, 128, cMix);
    return {
      fill: `rgb(${r}, ${g}, ${b})`,
      stroke: "#38bdf8",
    };
  }
  if (warmth >= 0.34) {
    const wMix = Math.min(1, (warmth - 0.34) / 0.42);
    const r = lerp(44, 152, wMix);
    const g = lerp(42, 82, wMix);
    const b = lerp(48, 16, wMix);
    return {
      fill: `rgb(${r}, ${g}, ${b})`,
      stroke: wMix > 0.35 ? "#f59e0b" : "#94a3b8",
    };
  }
  const coolT = Math.max(0, (0.34 - warmth) / 0.34);
  const r = lerp(32, 18, coolT);
  const g = lerp(43, 56, coolT);
  const b = lerp(64, 92, coolT);
  return {
    fill: `rgb(${r}, ${g}, ${b})`,
    stroke: coolT > 0.55 ? "#60a5fa" : "#475569",
  };
}

const ROLES = [
  { id: "LeadPlanner", label: "Lead Planner" },
  { id: "FamilyHost", label: "Family Host" },
  { id: "VenueUsher", label: "Venue Usher" },
];

export default function App() {
  const [tables, setTables] = useState([]);
  const [heaters, setHeaters] = useState([]);
  const [entrances, setEntrances] = useState([]);
  const [families, setFamilies] = useState([]);
  const [lateRsvpDefault, setLateRsvpDefault] = useState(null);
  const [assignment, setAssignment] = useState(null);
  const [tactics, setTactics] = useState([]);
  const [conflictLines, setConflictLines] = useState([]);
  const [auditLog, setAuditLog] = useState([]);
  const [kpis, setKpis] = useState({
    hard_violations: null,
    warmth_fairness: null,
    runtime_ms: 0,
    seats_free: 420,
  });
  const [runtimeMode, setRuntimeMode] = useState(null); // "solve" | "rsvp" | null
  const [rsvpDiff, setRsvpDiff] = useState(null);
  const [selectedTableId, setSelectedTableId] = useState(null);
  const [showConflictLinks, setShowConflictLinks] = useState(true);
  const [heaterDirty, setHeaterDirty] = useState(false);
  const [busyMode, setBusyMode] = useState(null); // "solve" | "rsvp" | "load" | null
  const [errorMsg, setErrorMsg] = useState(null);

  // AWS Cedar governance state
  const [userRole, setUserRole] = useState("LeadPlanner");
  const [cedarDecision, setCedarDecision] = useState(null);
  const [policyModalOpen, setPolicyModalOpen] = useState(false);
  const [policyText, setPolicyText] = useState("");

  const baselineMaxWarmthRef = useRef(0.25);
  const lastSolvedAssignRef = useRef(null);
  const svgRef = useRef(null);
  const dragStateRef = useRef(null);

  const loadScenario = useCallback(async () => {
    setBusyMode("load");
    setErrorMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/scenario`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load scenario");

      // Compute exact raw baseline max warmth for consistent client thermal previews
      const rawMax = Math.max(
        ...data.tables.map((t) =>
          data.heaters.reduce((acc, h) => {
            const dx = t.x - h.x;
            const dy = t.y - h.y;
            return acc + (h.power ?? 1.0) / (dx * dx + dy * dy + 4.0);
          }, 0)
        ),
        0.0001
      );
      baselineMaxWarmthRef.current = rawMax;

      setTables(data.tables);
      setHeaters(data.heaters);
      setEntrances(data.entrances);
      setFamilies(data.families);
      setLateRsvpDefault(data.late_rsvp_family);
      setAssignment(null);
      lastSolvedAssignRef.current = null;
      setTactics([]);
      setConflictLines(data.conflict_lines || []);
      setAuditLog(data.audit_log || []);
      setKpis(data.kpis);
      setRuntimeMode(null);
      setRsvpDiff(null);
      setHeaterDirty(false);
      setCedarDecision(null);
      setSelectedTableId(data.tables[0]?.id ?? null);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  }, []);

  useEffect(() => {
    loadScenario();
  }, [loadScenario]);

  const handleOpenPolicies = async () => {
    setPolicyModalOpen(true);
    if (policyText) return;
    try {
      const res = await fetch(`${API_BASE}/api/policies`);
      const data = await res.json();
      if (res.ok && data.policies) {
        setPolicyText(data.policies);
      }
    } catch (err) {
      setPolicyText(`// Failed to fetch policies: ${err.message}`);
    }
  };

  const handleSolve = async () => {
    setBusyMode("solve");
    setErrorMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/solve`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-User-Role": userRole,
        },
        body: JSON.stringify({
          heaters,
          families,
          entrances,
          previous_assignment: assignment,
        }),
      });
      const data = await res.json();
      if (data.cedar) setCedarDecision(data.cedar);
      if (res.status === 403) return;
      if (!res.ok) throw new Error(data.error || "Solve failed");

      setTables(data.tables);
      setHeaters(data.heaters);
      setFamilies(data.families);
      setAssignment(data.assignment);
      lastSolvedAssignRef.current = data.assignment;
      setTactics(data.tactics || []);
      setConflictLines(data.conflict_lines || []);
      setAuditLog(data.audit_log || []);
      setKpis(data.kpis);
      setRuntimeMode("solve");
      setRsvpDiff(null);
      setHeaterDirty(false);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  };

  const handleAddLateRsvp = async () => {
    if (!assignment || rsvpDiff) return;
    setBusyMode("rsvp");
    setErrorMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/rsvp`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-User-Role": userRole,
        },
        body: JSON.stringify({
          heaters,
          entrances,
          families,
          assignment,
          late_family: lateRsvpDefault,
        }),
      });
      const data = await res.json();
      if (data.cedar) setCedarDecision(data.cedar);
      if (res.status === 403) return;
      if (!res.ok) throw new Error(data.error || "Late RSVP repair failed");

      setTables(data.tables);
      setFamilies(data.families);
      setAssignment(data.assignment);
      setConflictLines(data.conflict_lines || []);
      setAuditLog(data.audit_log || []);
      setKpis(data.kpis);
      setRuntimeMode("rsvp");
      setRsvpDiff(data.diff);
      setSelectedTableId(data.diff?.late_family?.to_table ?? selectedTableId);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  };

  const applyHeaterChange = useCallback(
    (nextHeaters) => {
      setHeaters(nextHeaters);
      const updatedTables = computeClientWarmth(tables, nextHeaters, baselineMaxWarmthRef.current);
      setTables(updatedTables);
      if (assignment) {
        const nextFairness = computeClientWarmthFairness(updatedTables, families, assignment);
        setKpis((prev) => ({ ...prev, warmth_fairness: nextFairness }));
        setHeaterDirty(true);
      }
    },
    [tables, families, assignment]
  );

  const toggleHeater = async (heaterId) => {
    setErrorMsg(null);
    const next = heaters.map((h) => (h.id === heaterId ? { ...h, enabled: !h.enabled } : h));
    try {
      const res = await fetch(`${API_BASE}/api/heaters/toggle`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-User-Role": userRole,
        },
        body: JSON.stringify({ heaters: next, entrances, tables }),
      });
      const data = await res.json();
      if (data.cedar) setCedarDecision(data.cedar);
      if (res.status === 403) return;
      if (!res.ok) {
        setErrorMsg(data.error || "Heater toggle denied");
        return;
      }
      applyHeaterChange(next);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  // Drag handlers for SVG heaters
  const getSvgCoords = (clientX, clientY) => {
    const svg = svgRef.current;
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    const sx = ((clientX - rect.left) / rect.width) * SVG_W;
    const sy = ((clientY - rect.top) / rect.height) * SVG_H;
    return { wx: toWorldX(sx), wy: toWorldY(sy) };
  };

  const handleHeaterPointerDown = (e, heaterId) => {
    e.stopPropagation();
    if (userRole !== "LeadPlanner") {
      // Non-LeadPlanner roles cannot move/toggle heaters; trigger live Cedar check on release/click
      dragStateRef.current = {
        heaterId,
        startX: e.clientX,
        startY: e.clientY,
        moved: false,
        blockedRole: true,
      };
      return;
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStateRef.current = {
      heaterId,
      startX: e.clientX,
      startY: e.clientY,
      moved: false,
      blockedRole: false,
    };
  };

  const handleHeaterPointerMove = (e, heaterId) => {
    const drag = dragStateRef.current;
    if (!drag || drag.heaterId !== heaterId || drag.blockedRole) return;
    if (Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) > 4) {
      drag.moved = true;
    }
    if (!drag.moved) return;
    const coords = getSvgCoords(e.clientX, e.clientY);
    if (!coords) return;
    const next = heaters.map((h) =>
      h.id === heaterId ? { ...h, x: Number(coords.wx.toFixed(2)), y: Number(coords.wy.toFixed(2)) } : h
    );
    applyHeaterChange(next);
  };

  const handleHeaterPointerUp = (e, heaterId) => {
    const drag = dragStateRef.current;
    if (!drag || drag.heaterId !== heaterId) return;
    const wasClick = !drag.moved || drag.blockedRole;
    dragStateRef.current = null;
    if (wasClick) {
      toggleHeater(heaterId);
    }
  };

  // Derived per-table occupancy & family lists
  const { tableFamsMap, tableStatsMap, tableById, famById } = useMemo(() => {
    const tMap = new Map(tables.map((t) => [t.id, t]));
    const fById = new Map(families.map((f) => [f.id, f]));
    const fMap = new Map(tables.map((t) => [t.id, []]));
    const sMap = new Map(
      tables.map((t) => [t.id, { guests: 0, wcSlots: 0, totalSlots: 0, hasElder: false }])
    );

    if (assignment) {
      for (const fam of families) {
        const tid = assignment[String(fam.id)] ?? assignment[fam.id];
        if (tid === undefined || !fMap.has(tid)) continue;
        fMap.get(tid).push(fam);
        const st = sMap.get(tid);
        st.guests += fam.size;
        st.wcSlots += fam.wheelchair_count || 0;
        st.totalSlots += fam.size + (fam.wheelchair_count || 0);
        if (fam.cold_sensitivity === 3) st.hasElder = true;
      }
    }
    return { tableFamsMap: fMap, tableStatsMap: sMap, tableById: tMap, famById: fById };
  }, [tables, families, assignment]);

  // Late RSVP highlighted tables & arrows
  const { goldTableIds, movedFamilyIds, rsvpArrows } = useMemo(() => {
    const gIds = new Set();
    const mFams = new Set();
    const arrows = [];
    if (rsvpDiff) {
      if (rsvpDiff.late_family?.to_table !== undefined) {
        gIds.add(rsvpDiff.late_family.to_table);
        mFams.add(rsvpDiff.late_family.family_id);
      }
      for (const mv of rsvpDiff.moved_families || []) {
        gIds.add(mv.from_table);
        gIds.add(mv.to_table);
        mFams.add(mv.family_id);
        const tb1 = tableById.get(mv.from_table);
        const tb2 = tableById.get(mv.to_table);
        if (tb1 && tb2) {
          arrows.push({ ...mv, x1: toSvgX(tb1.x), y1: toSvgY(tb1.y), x2: toSvgX(tb2.x), y2: toSvgY(tb2.y) });
        }
      }
    }
    return { goldTableIds: gIds, movedFamilyIds: mFams, rsvpArrows: arrows };
  }, [rsvpDiff, tableById]);

  const selectedTable = tableById.get(selectedTableId) || tables[0] || null;
  const selectedFams = selectedTable ? tableFamsMap.get(selectedTable.id) || [] : [];
  const selectedStats = selectedTable ? tableStatsMap.get(selectedTable.id) : null;
  const disabledCount = heaters.filter((h) => !h.enabled).length;
  const lateAlreadyAdded = Boolean(rsvpDiff) || families.length > 90;

  return (
    <div className="app-shell">
      {/* Top Bar */}
      <header className="top-bar">
        <div className="brand-group">
          <div className="brand-badge">S</div>
          <div>
            <div className="brand-title">Shaadi Seating Solver — Winter Tent Command Center</div>
            <div className="brand-subtitle">
              42 Round Tables · 400+ Guests · Pure-Python 5-Tactic Parallel Optimizer &amp; Minimal-Disruption Repair
            </div>
          </div>
        </div>
        <div className="header-pills">
          <div className="role-switcher" role="group" aria-label="AWS Cedar User Role">
            {ROLES.map((r) => (
              <button
                key={r.id}
                type="button"
                className={`role-btn ${userRole === r.id ? "active" : ""}`}
                onClick={() => {
                  setUserRole(r.id);
                  setErrorMsg(null);
                }}
              >
                {r.label}
              </button>
            ))}
          </div>

          {cedarDecision && (
            <div className={`cedar-pill ${cedarDecision.allowed ? "allow" : "deny"}`}>
              <span>AWS Cedar: {cedarDecision.decision}</span>
            </div>
          )}

          <button
            type="button"
            className="pill pill-btn"
            onClick={handleOpenPolicies}
            title="Inspect live Cedar policy source"
          >
            <span>View Cedar Policies</span>
          </button>

          <button
            type="button"
            className="pill pill-btn"
            onClick={() => setShowConflictLinks((v) => !v)}
            title="Toggle dashed conflict lines on floorplan"
          >
            <span>{showConflictLinks ? "Hide" : "Show"} Conflict Links ({conflictLines.length})</span>
          </button>
          <div className={`pill ${disabledCount > 0 ? "warn" : "live"}`}>
            <span>
              {disabledCount > 0
                ? `${disabledCount} Heater${disabledCount > 1 ? "s" : ""} Out of Gas`
                : "4/4 Heaters Active"}
            </span>
          </div>
        </div>
      </header>

      {/* Main 2-column command grid */}
      <main className="command-grid">
        {/* Left: Interactive SVG Tent Floorplan */}
        <section className="floorplan-card">
          <div className="floorplan-toolbar">
            <div className="legend-row">
              <span className="legend-item">
                <span className="swatch" style={{ background: "#f59e0b" }} /> Warm Zone
              </span>
              <span className="legend-item">
                <span className="swatch" style={{ background: "#38bdf8" }} /> Cold / Draught
              </span>
              <span className="legend-item">
                <span className="swatch" style={{ background: "#10b981" }} /> Safe Seat Ring
              </span>
              <span className="legend-item">
                <span className="swatch" style={{ background: "#fbbf24" }} /> Late RSVP Ripple
              </span>
              <span className="legend-item">
                <span className="swatch" style={{ background: "#ef4444" }} /> Conflict ≤ 4.0m
              </span>
            </div>

            <div className="heater-bar">
              {heaters.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  className={`heater-chip ${h.enabled ? "" : "off"}`}
                  onClick={() => toggleHeater(h.id)}
                  title="Click to toggle heater On / Out of Gas"
                >
                  <span>{h.enabled ? "🔥" : "❄️"}</span>
                  <span>H{h.id + 1}: {h.enabled ? "ON" : "OUT OF GAS"}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="svg-stage">
            <svg
              ref={svgRef}
              viewBox={`0 0 ${SVG_W} ${SVG_H}`}
              className="floorplan-svg"
              role="img"
              aria-label="42-table Indian winter wedding tent floorplan"
            >
              <defs>
                <radialGradient id="heaterGlow" cx="50%" cy="50%" r="50%">
                  <stop offset="0%" stopColor="#f59e0b" stopOpacity="0.42" />
                  <stop offset="55%" stopColor="#f59e0b" stopOpacity="0.14" />
                  <stop offset="100%" stopColor="#f59e0b" stopOpacity="0" />
                </radialGradient>
                <linearGradient id="draughtWest" x1="0%" y1="50%" x2="100%" y2="50%">
                  <stop offset="0%" stopColor="#38bdf8" stopOpacity="0.34" />
                  <stop offset="100%" stopColor="#38bdf8" stopOpacity="0" />
                </linearGradient>
                <linearGradient id="draughtNE" x1="80%" y1="0%" x2="20%" y2="100%">
                  <stop offset="0%" stopColor="#38bdf8" stopOpacity="0.30" />
                  <stop offset="100%" stopColor="#38bdf8" stopOpacity="0" />
                </linearGradient>
                <marker
                  id="goldArrow"
                  viewBox="0 0 10 10"
                  refX="8"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
                </marker>
              </defs>

              {/* Tent perimeter */}
              <rect
                x="26"
                y="20"
                width={SVG_W - 52}
                height={SVG_H - 40}
                rx="16"
                fill="none"
                stroke="#25344f"
                strokeWidth="2"
                strokeDasharray="8 6"
              />

              {/* Main Cross Aisles (Wheelchair Accessible Corridors) */}
              <rect
                x={toSvgX(13.8) - 24}
                y="26"
                width="48"
                height={SVG_H - 52}
                fill="rgba(56, 189, 248, 0.045)"
                stroke="rgba(56, 189, 248, 0.14)"
                strokeDasharray="4 4"
              />
              <rect
                x="32"
                y={toSvgY(13.0) - 20}
                width={SVG_W - 64}
                height="40"
                fill="rgba(56, 189, 248, 0.045)"
                stroke="rgba(56, 189, 248, 0.14)"
                strokeDasharray="4 4"
              />
              <text
                x={toSvgX(13.8)}
                y="37"
                textAnchor="middle"
                fill="#475569"
                fontSize="10"
                fontWeight="700"
                letterSpacing="1.5"
              >
                MAIN WHEELCHAIR AISLE
              </text>

              {/* Open Tent Entrances + Draught Cones */}
              {entrances.map((ent) => {
                const ex = toSvgX(ent.x);
                const ey = toSvgY(ent.y);
                const isWest = ent.dir_x > 0.5;
                if (isWest) {
                  return (
                    <g key={ent.id}>
                      <polygon
                        points={`${ex},${ey - 22} ${ex + 255},${ey - 125} ${ex + 255},${ey + 125} ${ex},${ey + 22}`}
                        fill="url(#draughtWest)"
                        pointerEvents="none"
                      />
                      <rect x={ex - 16} y={ey - 26} width="14" height="52" rx="4" fill="#0ea5e9" opacity="0.85" />
                      <text x={ex + 6} y={ey - 32} fill="#7dd3fc" fontSize="10.5" fontWeight="700">
                        ❄️ {ent.name}
                      </text>
                    </g>
                  );
                }
                return (
                  <g key={ent.id}>
                    <polygon
                      points={`${ex - 20},${ey} ${ex + 20},${ey} ${ex - 175},${ey + 240} ${ex + 30},${ey + 240}`}
                      fill="url(#draughtNE)"
                      pointerEvents="none"
                    />
                    <rect x={ex - 26} y={ey - 8} width="52" height="12" rx="4" fill="#0ea5e9" opacity="0.85" />
                    <text x={ex - 12} y={ey - 14} textAnchor="end" fill="#7dd3fc" fontSize="10.5" fontWeight="700">
                      ❄️ {ent.name}
                    </text>
                  </g>
                );
              })}

              {/* Heater Glow Layer (behind tables) */}
              {heaters.map((h) =>
                h.enabled ? (
                  <circle
                    key={`glow-${h.id}`}
                    cx={toSvgX(h.x)}
                    cy={toSvgY(h.y)}
                    r="165"
                    fill="url(#heaterGlow)"
                    pointerEvents="none"
                  />
                ) : null
              )}

              {/* Conflict Lines (between seated feuding uncle pairs) */}
              {showConflictLinks &&
                assignment &&
                conflictLines.map((cl) => {
                  const tb1 = tableById.get(cl.table1_id);
                  const tb2 = tableById.get(cl.table2_id);
                  if (!tb1 || !tb2) return null;
                  const x1 = toSvgX(tb1.x);
                  const y1 = toSvgY(tb1.y);
                  const x2 = toSvgX(tb2.x);
                  const y2 = toSvgY(tb2.y);
                  return (
                    <g key={`conf-${cl.id}`} pointerEvents="none">
                      <line
                        x1={x1}
                        y1={y1}
                        x2={x2}
                        y2={y2}
                        stroke={cl.violated ? "#ef4444" : "#10b981"}
                        strokeWidth={cl.violated ? 2.5 : 1.2}
                        strokeOpacity={cl.violated ? 0.95 : 0.32}
                        strokeDasharray={cl.violated ? "6 4" : "4 5"}
                      />
                    </g>
                  );
                })}

              {/* 42 Round Tables */}
              {tables.map((tbl) => {
                const cx = toSvgX(tbl.x);
                const cy = toSvgY(tbl.y);
                const stats = tableStatsMap.get(tbl.id) || {
                  guests: 0,
                  wcSlots: 0,
                  totalSlots: 0,
                  hasElder: false,
                };
                const { fill, stroke } = tableThermalColors(
                  tbl.warmth_score,
                  tbl.draught_score,
                  tbl.is_high_draught
                );
                const isSelected = selectedTable?.id === tbl.id;
                const isGold = goldTableIds.has(tbl.id);

                // Occupancy arc math (radius = TABLE_R + 4)
                const ringR = TABLE_R + 3.5;
                const circ = 2 * Math.PI * ringR;
                const cap = tbl.capacity || 10;
                const guestFrac = Math.min(1, stats.guests / cap);
                const wcFrac = Math.min(Math.max(0, 1 - guestFrac), stats.wcSlots / cap);
                const overCap = stats.totalSlots > cap;

                const guestDash = guestFrac * circ;
                const wcDash = wcFrac * circ;

                return (
                  <g
                    key={tbl.id}
                    style={{ cursor: "pointer" }}
                    onClick={() => setSelectedTableId(tbl.id)}
                  >
                    {/* Gold ripple for Late RSVP moved / added tables */}
                    {isGold && (
                      <circle
                        cx={cx}
                        cy={cy}
                        r={TABLE_R + 5}
                        fill="none"
                        stroke="#fbbf24"
                        className="gold-ripple"
                      />
                    )}

                    {/* Selection ring */}
                    {isSelected && (
                      <circle
                        cx={cx}
                        cy={cy}
                        r={TABLE_R + 8}
                        fill="none"
                        stroke="#f8fafc"
                        strokeWidth="1.6"
                        strokeDasharray="3 3"
                      />
                    )}

                    {/* Base occupancy ring track */}
                    <circle
                      cx={cx}
                      cy={cy}
                      r={ringR}
                      fill="none"
                      stroke="#1e293b"
                      strokeWidth="3.2"
                    />

                    {/* Guest seats arc */}
                    {stats.guests > 0 && (
                      <circle
                        cx={cx}
                        cy={cy}
                        r={ringR}
                        fill="none"
                        stroke={overCap ? "#ef4444" : isGold ? "#fbbf24" : "#10b981"}
                        strokeWidth="3.4"
                        strokeDasharray={`${guestDash} ${circ}`}
                        transform={`rotate(-90 ${cx} ${cy})`}
                        strokeLinecap="round"
                      />
                    )}

                    {/* Extra wheelchair arc-slots segment */}
                    {stats.wcSlots > 0 && (
                      <circle
                        cx={cx}
                        cy={cy}
                        r={ringR}
                        fill="none"
                        stroke="#38bdf8"
                        strokeWidth="3.6"
                        strokeDasharray={`${wcDash} ${circ}`}
                        strokeDashoffset={-guestDash}
                        transform={`rotate(-90 ${cx} ${cy})`}
                        strokeLinecap="round"
                      />
                    )}

                    {/* Main table disc */}
                    <circle
                      cx={cx}
                      cy={cy}
                      r={TABLE_R}
                      fill={fill}
                      stroke={isGold ? "#fbbf24" : stroke}
                      strokeWidth={isGold ? 2.4 : 1.5}
                    />

                    {/* Table ID & seat count */}
                    <text
                      x={cx}
                      y={cy - 3}
                      textAnchor="middle"
                      fill="#f8fafc"
                      fontSize="10.5"
                      fontWeight="700"
                    >
                      {tbl.name}
                    </text>
                    <text
                      x={cx}
                      y={cy + 11}
                      textAnchor="middle"
                      fill={assignment ? (overCap ? "#fca5a5" : "#cbd5e1") : "#64748b"}
                      fontSize="9.5"
                      fontFamily="monospace"
                      fontWeight="700"
                    >
                      {assignment ? `${stats.totalSlots}/${cap}` : "0/10"}
                    </text>

                    {/* Wheelchair aisle badge */}
                    {tbl.is_aisle_accessible && (
                      <g transform={`translate(${cx + TABLE_R - 3}, ${cy - TABLE_R + 3})`}>
                        <circle r="8" fill="#0c4a6e" stroke="#38bdf8" strokeWidth="1.2" />
                        <text
                          y="3"
                          textAnchor="middle"
                          fill="#e0f2fe"
                          fontSize="9"
                          fontWeight="700"
                        >
                          ♿
                        </text>
                      </g>
                    )}

                    {/* Elder seated indicator */}
                    {stats.hasElder && (
                      <g transform={`translate(${cx - TABLE_R + 3}, ${cy - TABLE_R + 3})`}>
                        <circle r="7" fill="#78350f" stroke="#fbbf24" strokeWidth="1" />
                        <text y="3" textAnchor="middle" fill="#fef3c7" fontSize="8" fontWeight="800">
                          E
                        </text>
                      </g>
                    )}
                  </g>
                );
              })}

              {/* Animated Gold Arrows for Late RSVP Ejection Chain */}
              {rsvpArrows.map((arr, idx) => {
                const mx = (arr.x1 + arr.x2) / 2;
                const my = (arr.y1 + arr.y2) / 2 - 28;
                return (
                  <path
                    key={`arrow-${idx}`}
                    d={`M ${arr.x1} ${arr.y1} Q ${mx} ${my} ${arr.x2} ${arr.y2}`}
                    fill="none"
                    stroke="#fbbf24"
                    strokeWidth="2.4"
                    className="animated-arrow"
                    markerEnd="url(#goldArrow)"
                    pointerEvents="none"
                  />
                );
              })}

              {/* Interactive Draggable / Toggleable Patio Heaters */}
              {heaters.map((h) => {
                const hx = toSvgX(h.x);
                const hy = toSvgY(h.y);
                return (
                  <g
                    key={h.id}
                    transform={`translate(${hx}, ${hy})`}
                    style={{ cursor: "grab" }}
                    onPointerDown={(e) => handleHeaterPointerDown(e, h.id)}
                    onPointerMove={(e) => handleHeaterPointerMove(e, h.id)}
                    onPointerUp={(e) => handleHeaterPointerUp(e, h.id)}
                  >
                    <circle
                      r="17"
                      fill={h.enabled ? "rgba(245, 158, 11, 0.25)" : "rgba(15, 23, 42, 0.92)"}
                      stroke={h.enabled ? "#fbbf24" : "#38bdf8"}
                      strokeWidth="2"
                      strokeDasharray={h.enabled ? undefined : "4 3"}
                    />
                    <text y="4" textAnchor="middle" fontSize="13">
                      {h.enabled ? "🔥" : "❄️"}
                    </text>
                    <rect
                      x="-26"
                      y="20"
                      width="52"
                      height="14"
                      rx="4"
                      fill="#090e1a"
                      fillOpacity="0.88"
                      stroke={h.enabled ? "#f59e0b" : "#38bdf8"}
                      strokeWidth="0.9"
                    />
                    <text
                      y="30"
                      textAnchor="middle"
                      fill={h.enabled ? "#fde68a" : "#7dd3fc"}
                      fontSize="8.5"
                      fontWeight="700"
                    >
                      {h.enabled ? `H${h.id + 1} ON` : `H${h.id + 1} OFF`}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>

          <div className="svg-hint">
            <span>Tip: Drag any 🔥 heater to shift warmth live, or click a heater to toggle "Out of Gas".</span>
            <span>Click any table to inspect families, wheelchairs &amp; cold sensitivity.</span>
          </div>
        </section>

        {/* Right: Clean Judge-Friendly Command Side Panel */}
        <aside className="side-panel">
          {/* 4 Status KPIs */}
          <div className="kpi-grid">
            <div className="kpi-box">
              <span className="kpi-label">Hard Violations</span>
              <span
                className={`kpi-val ${
                  kpis.hard_violations === null
                    ? ""
                    : kpis.hard_violations === 0
                    ? "good"
                    : "bad"
                }`}
              >
                {kpis.hard_violations === null ? "—" : kpis.hard_violations}
              </span>
            </div>
            <div className="kpi-box">
              <span className="kpi-label">Warmth Fairness</span>
              <span
                className={`kpi-val ${
                  kpis.warmth_fairness === null
                    ? ""
                    : kpis.warmth_fairness >= 85
                    ? "warm"
                    : "cool"
                }`}
              >
                {kpis.warmth_fairness === null ? "—" : `${kpis.warmth_fairness}%`}
              </span>
            </div>
            <div className="kpi-box">
              <span className="kpi-label">
                {runtimeMode === "rsvp"
                  ? "Repair Runtime (ms)"
                  : runtimeMode === "solve"
                  ? "Solve Runtime (ms)"
                  : "Runtime (ms)"}
              </span>
              <span className="kpi-val">{kpis.runtime_ms ? Math.round(kpis.runtime_ms) : "—"}</span>
            </div>
            <div className="kpi-box">
              <span className="kpi-label">Seats Free</span>
              <span className="kpi-val cool">{kpis.seats_free}</span>
            </div>
          </div>

          {/* 3 Primary Action Buttons */}
          <div className="panel-card">
            <div className="action-stack">
              <button
                type="button"
                className="btn btn-primary"
                onClick={handleSolve}
                disabled={busyMode !== null || tables.length === 0}
              >
                {busyMode === "solve"
                  ? "Running 5 Parallel Tactics..."
                  : heaterDirty
                  ? "Re-Solve & Rescue Cold Zones (5 Tactics)"
                  : "Solve (5 Parallel Tactics)"}
              </button>

              <div className="action-row">
                <button
                  type="button"
                  className="btn btn-rsvp"
                  onClick={handleAddLateRsvp}
                  disabled={busyMode !== null || !assignment || lateAlreadyAdded}
                  title={!assignment ? "Run Solve first" : "Add Sharma family (6 guests, 1 wheelchair, uncle feud)"}
                >
                  {busyMode === "rsvp"
                    ? "Repairing..."
                    : lateAlreadyAdded
                    ? "Late RSVP Seated (+6 Sharma)"
                    : "Add Late RSVP (+6 Sharma, WC + Conflict)"}
                </button>
                <button
                  type="button"
                  className="btn btn-reset"
                  onClick={loadScenario}
                  disabled={busyMode !== null}
                >
                  Reset
                </button>
              </div>
            </div>

            {cedarDecision && (
              <div className={`cedar-banner ${cedarDecision.allowed ? "allow" : "deny"}`}>
                <div>
                  <strong>CEDAR {cedarDecision.decision}</strong> · Role{" "}
                  <code>{cedarDecision.role}</code> · Action <code>{cedarDecision.action}</code>
                </div>
                <div>
                  {(cedarDecision.policy_ids || []).map((pid) => (
                    <span key={pid} className="policy-id-chip">
                      {pid}
                    </span>
                  ))}
                  <span>{cedarDecision.reason}</span>
                </div>
              </div>
            )}
            {heaterDirty && (
              <div className="alert-banner warn">
                <span>Heater layout changed — table warmth updated. Re-solve to rescue cooled elders.</span>
              </div>
            )}
            {errorMsg && (
              <div className="alert-banner error">
                <span>{errorMsg}</span>
              </div>
            )}
          </div>

          {/* Compact 5-Tactic Leaderboard */}
          <div className="panel-card">
            <div className="card-header">
              <span className="card-title">5-Tactic Parallel Leaderboard</span>
              <span style={{ fontSize: "11px", color: "#64748b" }}>
                {tactics.length ? "Best 0-violation picked" : "Ready"}
              </span>
            </div>
            {tactics.length > 0 ? (
              <table className="tactic-table">
                <thead>
                  <tr>
                    <th>Tactic</th>
                    <th>Time</th>
                    <th>Viol</th>
                    <th>Soft</th>
                  </tr>
                </thead>
                <tbody>
                  {tactics.map((t) => (
                    <tr key={t.tactic} className={`tactic-row ${t.is_winner ? "winner" : ""}`}>
                      <td>
                        {t.tactic}
                        {t.is_winner && <span className="winner-tag">WINNER</span>}
                      </td>
                      <td>{t.runtime_ms.toFixed(0)} ms</td>
                      <td style={{ color: t.hard_violations === 0 ? "#34d399" : "#f87171" }}>
                        {t.hard_violations}
                      </td>
                      <td>{t.soft_penalty.toFixed(1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div style={{ fontSize: "12px", color: "#64748b" }}>
                Click <strong>Solve (5 Parallel Tactics)</strong> to race all 5 simulated-annealing workers.
              </div>
            )}
          </div>

          {/* Crisp Diff / Audit Card */}
          <div className="panel-card">
            <div className="card-header">
              <span className="card-title">{rsvpDiff ? "Late RSVP Minimal-Disruption Diff" : "Constraint Audit"}</span>
              {rsvpDiff && (
                <span className="winner-tag">TIER {rsvpDiff.tier_used ?? rsvpDiff.tier}</span>
              )}
            </div>

            {rsvpDiff && (
              <>
                <div className="diff-banner">
                  Only {rsvpDiff.guests_moved} of {rsvpDiff.guests_moved + rsvpDiff.guests_untouched} guests moved ·{" "}
                  {rsvpDiff.guests_untouched} untouched
                </div>
                <div className="diff-list">
                  <div className="diff-item">
                    <span>
                      <strong>+ {rsvpDiff.late_family.family_name}</strong> ({rsvpDiff.late_family.size}g,{" "}
                      {rsvpDiff.late_family.wheelchair_count} WC)
                    </span>
                    <span className="diff-route">→ T-{String(rsvpDiff.late_family.to_table + 1).padStart(2, "0")}</span>
                  </div>
                  {rsvpDiff.moved_families.map((mv) => (
                    <div key={mv.family_id} className="diff-item">
                      <span>
                        {mv.family_name} ({mv.size}g)
                      </span>
                      <span className="diff-route">
                        T-{String(mv.from_table + 1).padStart(2, "0")} → T-{String(mv.to_table + 1).padStart(2, "0")}
                      </span>
                    </div>
                  ))}
                </div>
              </>
            )}

            <div className="audit-list">
              {auditLog.map((item) => (
                <div key={item.id} className="audit-item">
                  <span className={`status-dot ${item.status}`} />
                  <div>
                    <strong style={{ color: "#e2e8f0" }}>{item.label}:</strong>{" "}
                    <span style={{ color: "#94a3b8" }}>{item.detail}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Table Inspector */}
          {selectedTable && (
            <div className="panel-card">
              <div className="card-header">
                <span className="card-title">Table Inspector · {selectedTable.name}</span>
                <span style={{ fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#cbd5e1" }}>
                  {assignment
                    ? `${selectedStats?.totalSlots || 0}/${selectedTable.capacity} slots`
                    : `0/${selectedTable.capacity} slots`}
                </span>
              </div>

              <div className="inspector-meta">
                <span className="mini-tag warm">
                  Warmth {(selectedTable.warmth_score * 100).toFixed(0)}%
                </span>
                <span className={`mini-tag ${selectedTable.is_high_draught ? "draught" : ""}`}>
                  Draught {(selectedTable.draught_score * 100).toFixed(0)}%
                  {selectedTable.is_high_draught ? " (High)" : ""}
                </span>
                <span className={`mini-tag ${selectedTable.is_aisle_accessible ? "aisle" : ""}`}>
                  {selectedTable.is_aisle_accessible ? "♿ Aisle OK" : "Interior"}
                </span>
              </div>

              {assignment ? (
                selectedFams.length > 0 ? (
                  <div className="fam-list">
                    {selectedFams.map((fam) => (
                      <div
                        key={fam.id}
                        className={`fam-row ${movedFamilyIds.has(fam.id) ? "highlighted" : ""}`}
                      >
                        <div>
                          <div style={{ fontWeight: 600 }}>{fam.name}</div>
                          <div style={{ fontSize: "10.5px", color: "#94a3b8" }}>
                            {fam.size} guests · {fam.family_side.toUpperCase()}
                            {fam.is_locked ? " · Locked" : ""}
                          </div>
                        </div>
                        <div className="fam-badges">
                          {fam.wheelchair_count > 0 && (
                            <span className="f-badge wc">♿+{fam.wheelchair_count}</span>
                          )}
                          {fam.cold_sensitivity > 0 && (
                            <span className="f-badge cold">Cold {fam.cold_sensitivity}</span>
                          )}
                          {(fam.hard_conflict_ids || []).map((cid) => {
                            const rival = famById.get(cid);
                            if (!rival) return null;
                            const rivalShort = rival.name
                              .replace(" Uncle Family", "")
                              .replace(" (Late RSVP)", "")
                              .replace(" Family", "");
                            const rivalTid = assignment[String(cid)] ?? assignment[cid];
                            const rivalTbl = tableById.get(rivalTid);
                            if (!rivalTbl || !selectedTable) {
                              return (
                                <span key={cid} className="f-badge conflict-near">
                                  Feud vs. {rivalShort}
                                </span>
                              );
                            }
                            const dist = Math.hypot(
                              selectedTable.x - rivalTbl.x,
                              selectedTable.y - rivalTbl.y
                            );
                            const isViolated = dist <= 4.0001;
                            const cls = isViolated
                              ? "conflict"
                              : dist >= 6.0
                              ? "conflict-safe"
                              : "conflict-near";
                            return (
                              <span key={cid} className={`f-badge ${cls}`}>
                                Feud vs. {rivalShort} · {dist.toFixed(1)}m{" "}
                                {isViolated ? "VIOLATION" : "safe"}
                              </span>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: "12px", color: "#64748b" }}>No families seated at this table.</div>
                )
              ) : (
                <div style={{ fontSize: "12px", color: "#64748b" }}>
                  Run <strong>Solve</strong> to inspect assigned families at {selectedTable.name}.
                </div>
              )}
            </div>
          )}
        </aside>
      </main>

      {/* View Cedar Policies Modal */}
      {policyModalOpen && (
        <div
          className="modal-backdrop"
          onClick={() => setPolicyModalOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="AWS Cedar Policies"
        >
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="card-header">
              <div>
                <div className="brand-title">AWS Cedar Policy Source (seating.cedar)</div>
                <div className="brand-subtitle">
                  Evaluated live on every Solve, Late RSVP, and Heater Toggle via cedarpy
                </div>
              </div>
              <button
                type="button"
                className="btn btn-reset"
                onClick={() => setPolicyModalOpen(false)}
              >
                Close
              </button>
            </div>
            <pre className="cedar-code">{policyText || "// Loading policies..."}</pre>
          </div>
        </div>
      )}
    </div>
  );
}
