import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";

const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

// SVG coordinate mapping for 32m x 26m tent floorplan
const SVG_W = 960;
const SVG_H = 650;
const PAD_X = 64;
const PAD_Y = 46;
const WORLD_W = 31.0;
const WORLD_H = 25.0;
const TABLE_R = 24.5;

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
  // Light-canvas editorial thermal palette
  if (isHighDraught && warmth < 0.34) {
    const cMix = Math.min(1, draught);
    const r = lerp(230, 207, cMix);
    const g = lerp(244, 236, cMix);
    const b = lerp(253, 254, cMix);
    return {
      fill: `rgb(${r}, ${g}, ${b})`,
      stroke: "#0284C7",
    };
  }
  if (warmth >= 0.34) {
    const wMix = Math.min(1, (warmth - 0.34) / 0.42);
    const r = lerp(252, 253, wMix);
    const g = lerp(243, 224, wMix);
    const b = lerp(225, 168, wMix);
    return {
      fill: `rgb(${r}, ${g}, ${b})`,
      stroke: wMix > 0.35 ? "#D97706" : "#B8A99A",
    };
  }
  const coolT = Math.max(0, (0.34 - warmth) / 0.34);
  const r = lerp(245, 226, coolT);
  const g = lerp(244, 234, coolT);
  const b = lerp(239, 248, coolT);
  return {
    fill: `rgb(${r}, ${g}, ${b})`,
    stroke: coolT > 0.55 ? "#64748B" : "#C4C2CC",
  };
}

const ROLES = [
  { id: "LeadPlanner", label: "Lead Planner" },
  { id: "FamilyHost", label: "Family Host" },
  { id: "VenueUsher", label: "Venue Usher" },
];

const PASTEL_CYCLE = ["lavender", "peach", "lime"];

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
  const [hoveredTableId, setHoveredTableId] = useState(null);
  const [showConflictLinks, setShowConflictLinks] = useState(true);
  const [heaterDirty, setHeaterDirty] = useState(false);
  const [infeasibleResult, setInfeasibleResult] = useState(null);
  const [busyMode, setBusyMode] = useState(null); // "solve" | "rsvp" | "rescue" | "validate" | "load" | null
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
      setInfeasibleResult(null);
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
      setInfeasibleResult(null);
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
      setInfeasibleResult(null);
      setSelectedTableId(data.diff?.late_family?.to_table ?? selectedTableId);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  };

  const handleRescueElders = async () => {
    if (!assignment) return;
    setBusyMode("rescue");
    setErrorMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/rescue-elders`, {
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
        }),
      });
      const data = await res.json();
      if (data.cedar) setCedarDecision(data.cedar);
      if (res.status === 403) return;
      if (!res.ok) throw new Error(data.error || "Elder rescue failed");

      setTables(data.tables);
      setFamilies(data.families);
      setAssignment(data.assignment);
      setConflictLines(data.conflict_lines || []);
      setAuditLog(data.audit_log || []);
      setKpis(data.kpis);
      setRuntimeMode("rsvp");
      setRsvpDiff(data.diff);
      setHeaterDirty(false);
      if (data.diff?.moved_families?.[0]?.to_table !== undefined) {
        setSelectedTableId(data.diff.moved_families[0].to_table);
      }
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  };

  const handleTestImpossibleRsvp = async () => {
    setBusyMode("validate");
    setErrorMsg(null);
    try {
      const impossibleParty = {
        id: families.length,
        name: "Baraat VIP Party (+12)",
        size: 12,
        wheelchair_count: 1,
        cold_sensitivity: 2,
        family_side: "vip",
        is_locked: true,
        hard_conflict_ids: [],
        soft_affinity_ids: [],
      };
      const res = await fetch(`${API_BASE}/api/validate-rsvp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          heaters,
          entrances,
          families,
          late_family: impossibleParty,
        }),
      });
      const data = await res.json();
      if (!res.ok && data.feasible !== false) {
        throw new Error(data.error || "Validation request failed");
      }
      setInfeasibleResult(data);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setBusyMode(null);
    }
  };

  const handleExportCsv = () => {
    if (!assignment) return;
    const csvEscape = (val) => {
      const s = String(val ?? "");
      return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const headers = [
      "Table",
      "Aisle_Accessible",
      "Warmth_Pct",
      "Draught_Pct",
      "Slots_Used",
      "Slots_Max",
      "Families",
      "Total_Guests",
      "Has_Wheelchair",
      "Has_Elder",
      "Min_Rival_Distance_m",
    ];
    const rows = tables.map((tbl) => {
      const fams = tableFamsMap.get(tbl.id) || [];
      const st = tableStatsMap.get(tbl.id) || { guests: 0, wcSlots: 0, totalSlots: 0, hasElder: false };
      let minRivalDist = null;
      for (const fam of fams) {
        for (const cid of fam.hard_conflict_ids || []) {
          const rivalTid = assignment[String(cid)] ?? assignment[cid];
          const rivalTbl = tableById.get(rivalTid);
          if (rivalTbl) {
            const d = Math.hypot(tbl.x - rivalTbl.x, tbl.y - rivalTbl.y);
            if (minRivalDist === null || d < minRivalDist) minRivalDist = d;
          }
        }
      }
      return [
        tbl.name,
        tbl.is_aisle_accessible ? "Yes" : "No",
        Math.round(tbl.warmth_score * 100),
        Math.round(tbl.draught_score * 100),
        st.totalSlots,
        tbl.capacity,
        fams.map((f) => `${f.name} (${f.size})`).join("; "),
        st.guests,
        st.wcSlots > 0 ? "Yes" : "No",
        st.hasElder ? "Yes" : "No",
        minRivalDist === null ? "" : minRivalDist.toFixed(2),
      ]
        .map(csvEscape)
        .join(",");
    });
    const csv = [headers.join(","), ...rows].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "shaadi-seating-plan.csv";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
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

  // Derived per-table occupancy, family lists, & hero pastel metrics
  const {
    tableFamsMap,
    tableStatsMap,
    tableById,
    famById,
    chilledElderTableCount,
    eldersSafe,
    eldersTotal,
    wcSafe,
    wcTotal,
    feudsSafe,
    feudsTotal,
  } = useMemo(() => {
    const tMap = new Map(tables.map((t) => [t.id, t]));
    const fById = new Map(families.map((f) => [f.id, f]));
    const fMap = new Map(tables.map((t) => [t.id, []]));
    const sMap = new Map(
      tables.map((t) => [t.id, { guests: 0, wcSlots: 0, totalSlots: 0, hasElder: false }])
    );

    let eTotal = 0;
    let eSafe = 0;
    let wTotal = 0;
    let wSafe = 0;

    for (const fam of families) {
      if (fam.cold_sensitivity === 3) eTotal += 1;
      if ((fam.wheelchair_count || 0) >= 1) wTotal += 1;
    }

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

        const tbl = tMap.get(tid);
        if (tbl) {
          if (fam.cold_sensitivity === 3 && !tbl.is_high_draught && tbl.warmth_score >= 0.34) {
            eSafe += 1;
          }
          if ((fam.wheelchair_count || 0) >= 1 && tbl.is_aisle_accessible) {
            wSafe += 1;
          }
        }
      }
    }

    let chilledCount = 0;
    if (assignment) {
      for (const tbl of tables) {
        const st = sMap.get(tbl.id);
        if (st?.hasElder && tbl.warmth_score < 0.34) chilledCount += 1;
      }
    }

    const fTotal = conflictLines.length;
    const fSafe = assignment ? conflictLines.filter((c) => !c.violated).length : 0;

    return {
      tableFamsMap: fMap,
      tableStatsMap: sMap,
      tableById: tMap,
      famById: fById,
      chilledElderTableCount: chilledCount,
      eldersSafe: eSafe,
      eldersTotal: eTotal,
      wcSafe: wSafe,
      wcTotal: wTotal,
      feudsSafe: fSafe,
      feudsTotal: fTotal,
    };
  }, [tables, families, assignment, conflictLines]);

  // Late RSVP / Rescue highlighted tables & arrows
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

  // Lavender SVG area sparkline for 5 parallel tactic scores
  const sparklineGeometry = useMemo(() => {
    const w = 170;
    const h = 52;
    const pad = 4;
    if (!tactics.length) {
      const pts = [
        [4, 38],
        [44, 31],
        [85, 35],
        [126, 22],
        [166, 26],
      ];
      const line = `M ${pts.map((p) => p.join(" ")).join(" L ")}`;
      const area = `${line} L ${w - pad} ${h} L ${pad} ${h} Z`;
      return { line, area, pts, active: false };
    }
    const maxSoft = Math.max(...tactics.map((t) => t.soft_penalty), 1);
    const minSoft = Math.min(...tactics.map((t) => t.soft_penalty), 0);
    const span = Math.max(1, maxSoft - minSoft);
    const pts = tactics.map((t, i) => {
      const x = pad + (i / Math.max(1, tactics.length - 1)) * (w - pad * 2);
      // Higher curve = better (lower soft penalty)
      const norm = 1 - (t.soft_penalty - minSoft) / span;
      const y = h - 8 - norm * (h - 18);
      return [Number(x.toFixed(1)), Number(y.toFixed(1))];
    });
    let line = `M ${pts[0][0]} ${pts[0][1]}`;
    for (let i = 1; i < pts.length; i += 1) {
      const prev = pts[i - 1];
      const curr = pts[i];
      const cx = ((prev[0] + curr[0]) / 2).toFixed(1);
      line += ` C ${cx} ${prev[1]}, ${cx} ${curr[1]}, ${curr[0]} ${curr[1]}`;
    }
    const area = `${line} L ${pts[pts.length - 1][0]} ${h} L ${pts[0][0]} ${h} Z`;
    return { line, area, pts, active: true };
  }, [tactics]);

  const selectedTable = tableById.get(selectedTableId) || tables[0] || null;
  const selectedFams = selectedTable ? tableFamsMap.get(selectedTable.id) || [] : [];
  const selectedStats = selectedTable ? tableStatsMap.get(selectedTable.id) : null;
  const hoveredTable = hoveredTableId !== null ? tableById.get(hoveredTableId) : null;
  const hoveredFams = hoveredTable ? tableFamsMap.get(hoveredTable.id) || [] : [];
  const hoveredStats = hoveredTable ? tableStatsMap.get(hoveredTable.id) : null;

  const disabledCount = heaters.filter((h) => !h.enabled).length;
  const lateAlreadyAdded = Boolean(rsvpDiff?.late_family) || families.length > 90;
  const totalGuestsDisplay = kpis.total_guests || families.reduce((acc, f) => acc + f.size, 0) || 400;
  const activeRoleLabel = ROLES.find((r) => r.id === userRole)?.label || "Lead Planner";

  const maxTacticSoft = tactics.length ? Math.max(...tactics.map((t) => t.soft_penalty), 1) : 1;
  const minTacticSoft = tactics.length ? Math.min(...tactics.map((t) => t.soft_penalty), 0) : 0;

  return (
    <div className="dashboard-frame">
      {/* A. Slim Left Sidebar */}
      <aside className="sidebar">
        <div className="sidebar-top">
          <div className="logo-block">
            <div className="logo-mark">S</div>
            <div>
              <div className="logo-title">ShaadiSolver</div>
              <div className="logo-sub">Winter Hacks</div>
            </div>
          </div>

          <nav className="sidebar-nav" aria-label="Workspace navigation">
            <button
              type="button"
              className="nav-item active"
              onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
            >
              <span>Dashboard</span>
            </button>
            <button type="button" className="nav-item" onClick={handleOpenPolicies}>
              <span>Cedar Policies</span>
            </button>
            <button
              type="button"
              className="nav-item"
              onClick={() => setShowConflictLinks((v) => !v)}
              title="Toggle dashed conflict lines overlay"
            >
              <span>Conflict Links</span>
              <span className="nav-count">{conflictLines.length}</span>
            </button>
            <button
              type="button"
              className="nav-item"
              onClick={handleExportCsv}
              disabled={!assignment}
              title={assignment ? "Download shaadi-seating-plan.csv" : "Solve layout first to export CSV"}
            >
              <span>Export CSV</span>
            </button>
          </nav>
        </div>

        <div className="sidebar-bottom">
          <div className="aws-stack-caption">
            <strong>AWS Stack</strong>
            AWS Cedar · SAM CLI · Step Functions · LocalStack
          </div>

          <button
            type="button"
            className="reset-dock-btn"
            onClick={loadScenario}
            disabled={busyMode !== null}
            title="Reset tent floorplan to initial 400-guest scenario"
          >
            <span className="reset-dock-circle">↺</span>
            <span>Reset</span>
          </button>
        </div>
      </aside>

      {/* Main Content Canvas */}
      <div className="main-content">
        {/* B. Minimal Top Utility Bar */}
        <header className="top-utility-bar">
          <div className="context-pill-bar">
            <span>
              {tables.length || 42} Round Tables · {families.length || 90} Families · {totalGuestsDisplay} Guests · 7°C
            </span>
            <span className={`heater-status-chip ${disabledCount > 0 ? "warn" : "ok"}`}>
              {disabledCount > 0
                ? `${disabledCount} Heater${disabledCount > 1 ? "s" : ""} Out of Gas`
                : "4/4 Heaters Active"}
            </span>
          </div>

          <div className="utility-right">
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

            <div
              className={`cedar-status-pill ${
                cedarDecision ? (cedarDecision.allowed ? "allow" : "deny") : "idle"
              }`}
            >
              <span>
                {cedarDecision ? `AWS Cedar: ${cedarDecision.decision}` : "AWS Cedar: Guarded"}
              </span>
            </div>
          </div>
        </header>

        {/* C. Signature Midnight Hero Card */}
        <section className="hero-card">
          <div className="hero-left">
            <div className="hero-kicker">
              <span className="hero-kicker-dot" />
              <span>
                {activeRoleLabel} · Live AWS Cedar Policy Guard
                {cedarDecision ? ` · ${cedarDecision.decision}` : ""}
              </span>
            </div>

            <h1 className="hero-headline">
              {kpis.hard_violations === null
                ? `Ready to seat ${totalGuestsDisplay} guests`
                : `${kpis.hard_violations} Hard Violations`}
            </h1>

            <div className="hero-actions">
              <button
                type="button"
                className="hero-btn hero-btn-solid"
                onClick={handleSolve}
                disabled={busyMode !== null || tables.length === 0}
              >
                {busyMode === "solve"
                  ? "Running 5 Parallel Tactics..."
                  : heaterDirty
                  ? "Re-Solve Cold Zones ↗"
                  : "Solve (5 Parallel Tactics) ↗"}
              </button>

              <button
                type="button"
                className="hero-btn hero-btn-glass"
                onClick={handleAddLateRsvp}
                disabled={busyMode !== null || !assignment || lateAlreadyAdded}
                title={!assignment ? "Run Solve first" : "Add Sharma family (6 guests, 1 wheelchair, uncle feud)"}
              >
                {busyMode === "rsvp"
                  ? "Repairing..."
                  : lateAlreadyAdded
                  ? "Late RSVP Seated (+6 Sharma)"
                  : "+ Late RSVP (+6 Sharma, WC + Conflict)"}
              </button>

              <button
                type="button"
                className="hero-btn hero-btn-outline"
                onClick={handleTestImpossibleRsvp}
                disabled={busyMode !== null || !assignment}
                title="Test fail-fast physical validation on an undivided 12-guest party"
              >
                {busyMode === "validate" ? "Validating..." : "Test Impossible (+12)"}
              </button>
            </div>
          </div>

          {/* 3 Floating Pastel Cards */}
          <div className="pastel-trio">
            <div className="pastel-card lavender">
              <div className="pastel-top">
                <span>01</span>
                <span>THERMAL</span>
              </div>
              <div>
                <div className="pastel-val">
                  {assignment ? `${eldersSafe}/${eldersTotal}` : `0/${eldersTotal || 11}`}
                </div>
                <div className="pastel-label">Elders Safe</div>
              </div>
              <div className="pastel-bar-track">
                <div
                  className="pastel-bar-fill"
                  style={{
                    width: `${assignment && eldersTotal ? (eldersSafe / eldersTotal) * 100 : 0}%`,
                  }}
                />
              </div>
            </div>

            <div className="pastel-card peach">
              <div className="pastel-top">
                <span>02</span>
                <span>ACCESS</span>
              </div>
              <div>
                <div className="pastel-val">
                  {assignment ? `${wcSafe}/${wcTotal}` : `0/${wcTotal || 6}`}
                </div>
                <div className="pastel-label">Wheelchair Aisles</div>
              </div>
              <div className="pastel-bar-track">
                <div
                  className="pastel-bar-fill"
                  style={{
                    width: `${assignment && wcTotal ? (wcSafe / wcTotal) * 100 : 0}%`,
                  }}
                />
              </div>
            </div>

            <div className="pastel-card lime">
              <div className="pastel-top">
                <span>03</span>
                <span>&gt; 4.0M</span>
              </div>
              <div>
                <div className="pastel-val">
                  {assignment ? `${feudsSafe}/${feudsTotal}` : `0/${feudsTotal || 6}`}
                </div>
                <div className="pastel-label">Feuds Separated</div>
              </div>
              <div className="pastel-bar-track">
                <div
                  className="pastel-bar-fill"
                  style={{
                    width: `${assignment && feudsTotal ? (feudsSafe / feudsTotal) * 100 : 0}%`,
                  }}
                />
              </div>
            </div>
          </div>
        </section>

        {/* D. Full 4-Card Statistics Row */}
        <section className="stats-row" aria-label="Solver Statistics">
          <div className="stat-card">
            <div className="stat-label">
              <span
                className={`stat-dot ${
                  kpis.hard_violations === null
                    ? "idle"
                    : kpis.hard_violations === 0
                    ? "mint"
                    : "rose"
                }`}
              />
              <span>Hard Violations</span>
            </div>
            <div className="stat-value">
              {kpis.hard_violations === null ? "—" : kpis.hard_violations}
            </div>
            <div className="stat-sub">
              {kpis.hard_violations === 0 ? "All 4 hard rules verified" : "Awaiting solve"}
            </div>
          </div>

          <div className="stat-card">
            <div className="stat-label">Warmth Fairness</div>
            <div className="stat-value">
              {kpis.warmth_fairness === null ? "—" : `${kpis.warmth_fairness}%`}
            </div>
            <div className="stat-sub">Weighted elder &amp; cold comfort</div>
          </div>

          <div className="stat-card">
            <div className="stat-label">Seats Free</div>
            <div className="stat-value">{kpis.seats_free}</div>
            <div className="stat-sub">Out of {tables.length * 10 || 420} arc-slots</div>
          </div>

          <div className="stat-card stat-card-wide">
            <div>
              <div className="stat-label">
                {runtimeMode === "rsvp"
                  ? "Repair Runtime (ms)"
                  : runtimeMode === "solve"
                  ? "Solve Runtime (ms)"
                  : "Runtime (ms)"}
              </div>
              <div className="stat-value">
                {kpis.runtime_ms ? Math.round(kpis.runtime_ms) : "—"}
              </div>
              <div className="stat-sub">
                {tactics.length ? "5 parallel tactic scores" : "Parallel SA workers"}
              </div>
            </div>

            <div className="sparkline-wrap" title="5 Parallel Tactic Optimization Curve">
              <svg viewBox="0 0 170 52" width="170" height="52">
                <defs>
                  <linearGradient id="lavenderSpark" x1="0%" y1="0%" x2="0%" y2="100%">
                    <stop offset="0%" stopColor="#BFB0F8" stopOpacity="0.65" />
                    <stop offset="100%" stopColor="#BFB0F8" stopOpacity="0.04" />
                  </linearGradient>
                </defs>
                <path d={sparklineGeometry.area} fill="url(#lavenderSpark)" />
                <path
                  d={sparklineGeometry.line}
                  fill="none"
                  stroke={sparklineGeometry.active ? "#252338" : "#BFB0F8"}
                  strokeWidth="2.2"
                  strokeLinecap="round"
                />
                {sparklineGeometry.pts.map(([px, py], i) => (
                  <circle
                    key={i}
                    cx={px}
                    cy={py}
                    r={sparklineGeometry.active ? 2.6 : 2}
                    fill={sparklineGeometry.active ? "#252338" : "#BFB0F8"}
                  />
                ))}
              </svg>
            </div>
          </div>
        </section>

        {/* E. Main 2-Column Workspace */}
        <section className="workspace-grid">
          {/* Left: Interactive Thermal Floorplan Card */}
          <div className="white-card">
            <div className="floorplan-toolbar">
              <div className="legend-row">
                <span className="legend-item">
                  <span className="swatch" style={{ background: "#F59E0B" }} /> Warm Zone
                </span>
                <span className="legend-item">
                  <span className="swatch" style={{ background: "#38BDF8" }} /> Cold / Draught
                </span>
                <span className="legend-item">
                  <span className="swatch" style={{ background: "#10B981" }} /> Safe Seat Ring
                </span>
                <span className="legend-item">
                  <span className="swatch" style={{ background: "#EAB308" }} /> Late RSVP Ripple
                </span>
                <span className="legend-item">
                  <span className="swatch" style={{ background: "#EF4444" }} /> Conflict ≤ 4.0m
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
                    <stop offset="0%" stopColor="#F59E0B" stopOpacity="0.34" />
                    <stop offset="55%" stopColor="#FAE5C8" stopOpacity="0.28" />
                    <stop offset="100%" stopColor="#FAE5C8" stopOpacity="0" />
                  </radialGradient>
                  <linearGradient id="draughtWest" x1="0%" y1="50%" x2="100%" y2="50%">
                    <stop offset="0%" stopColor="#38BDF8" stopOpacity="0.30" />
                    <stop offset="100%" stopColor="#38BDF8" stopOpacity="0" />
                  </linearGradient>
                  <linearGradient id="draughtNE" x1="80%" y1="0%" x2="20%" y2="100%">
                    <stop offset="0%" stopColor="#38BDF8" stopOpacity="0.26" />
                    <stop offset="100%" stopColor="#38BDF8" stopOpacity="0" />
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
                    <path d="M 0 1 L 10 5 L 0 9 z" fill="#D97706" />
                  </marker>
                </defs>

                {/* Tent perimeter */}
                <rect
                  x="24"
                  y="20"
                  width={SVG_W - 48}
                  height={SVG_H - 40}
                  rx="18"
                  fill="none"
                  stroke="#D8D6CE"
                  strokeWidth="1.8"
                  strokeDasharray="7 5"
                />

                {/* Main Cross Aisles (Wheelchair Accessible Corridors) */}
                <rect
                  x={toSvgX(13.8) - 24}
                  y="26"
                  width="48"
                  height={SVG_H - 52}
                  fill="rgba(191, 176, 248, 0.14)"
                  stroke="rgba(37, 35, 56, 0.10)"
                  strokeDasharray="4 4"
                />
                <rect
                  x="30"
                  y={toSvgY(13.0) - 20}
                  width={SVG_W - 60}
                  height="40"
                  fill="rgba(191, 176, 248, 0.14)"
                  stroke="rgba(37, 35, 56, 0.10)"
                  strokeDasharray="4 4"
                />
                <text
                  x={toSvgX(13.8)}
                  y="37"
                  textAnchor="middle"
                  fill="#6E6B7E"
                  fontSize="10"
                  fontWeight="800"
                  letterSpacing="1.4"
                >
                  MAIN WHEELCHAIR AISLE
                </text>

                {/* Open Tent Entrances + Draught Cones (positioned cleanly inside aisle/margin) */}
                {entrances.map((ent) => {
                  const ex = toSvgX(ent.x);
                  const ey = toSvgY(ent.y);
                  const isWest = ent.dir_x > 0.5;
                  if (isWest) {
                    return (
                      <g key={ent.id}>
                        <polygon
                          points={`${ex},${ey - 22} ${ex + 245},${ey - 120} ${ex + 245},${ey + 120} ${ex},${ey + 22}`}
                          fill="url(#draughtWest)"
                          pointerEvents="none"
                        />
                        <rect
                          x={ex - 20}
                          y={ey - 24}
                          width="12"
                          height="48"
                          rx="4"
                          fill="#0284C7"
                          opacity="0.9"
                        />
                        <rect
                          x={ex - 4}
                          y={ey - 10}
                          width="112"
                          height="20"
                          rx="10"
                          fill="#E0F2FE"
                          stroke="#0284C7"
                          strokeWidth="1"
                        />
                        <text
                          x={ex + 52}
                          y={ey + 3.5}
                          textAnchor="middle"
                          fill="#075985"
                          fontSize="9.5"
                          fontWeight="800"
                        >
                          ❄️ {ent.name}
                        </text>
                      </g>
                    );
                  }
                  return (
                    <g key={ent.id}>
                      <polygon
                        points={`${ex - 20},${ey} ${ex + 20},${ey} ${ex - 175},${ey + 235} ${ex + 28},${ey + 235}`}
                        fill="url(#draughtNE)"
                        pointerEvents="none"
                      />
                      <rect
                        x={ex - 24}
                        y={ey - 7}
                        width="48"
                        height="11"
                        rx="4"
                        fill="#0284C7"
                        opacity="0.9"
                      />
                      <rect
                        x={ex - 166}
                        y={ey - 26}
                        width="148"
                        height="19"
                        rx="9.5"
                        fill="#E0F2FE"
                        stroke="#0284C7"
                        strokeWidth="1"
                      />
                      <text
                        x={ex - 92}
                        y={ey - 13}
                        textAnchor="middle"
                        fill="#075985"
                        fontSize="9.5"
                        fontWeight="800"
                      >
                        ❄️ {ent.name}
                      </text>
                    </g>
                  );
                })}

                {/* Heater Glow Layer */}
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

                {/* Conflict Lines */}
                {showConflictLinks &&
                  assignment &&
                  conflictLines.map((cl) => {
                    const tb1 = tableById.get(cl.table1_id);
                    const tb2 = tableById.get(cl.table2_id);
                    if (!tb1 || !tb2) return null;
                    return (
                      <g key={`conf-${cl.id}`} pointerEvents="none">
                        <line
                          x1={toSvgX(tb1.x)}
                          y1={toSvgY(tb1.y)}
                          x2={toSvgX(tb2.x)}
                          y2={toSvgY(tb2.y)}
                          stroke={cl.violated ? "#DC2626" : "#10B981"}
                          strokeWidth={cl.violated ? 2.5 : 1.3}
                          strokeOpacity={cl.violated ? 0.95 : 0.42}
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
                      onMouseEnter={() => setHoveredTableId(tbl.id)}
                      onMouseLeave={() => setHoveredTableId(null)}
                    >
                      {isGold && (
                        <circle
                          cx={cx}
                          cy={cy}
                          r={TABLE_R + 5}
                          fill="none"
                          stroke="#D97706"
                          className="gold-ripple"
                        />
                      )}

                      {isSelected && (
                        <circle
                          cx={cx}
                          cy={cy}
                          r={TABLE_R + 8}
                          fill="none"
                          stroke="#252338"
                          strokeWidth="2.2"
                        />
                      )}

                      {/* Occupancy ring track */}
                      <circle
                        cx={cx}
                        cy={cy}
                        r={ringR}
                        fill="none"
                        stroke="#E2E0D8"
                        strokeWidth="3.2"
                      />

                      {stats.guests > 0 && (
                        <circle
                          cx={cx}
                          cy={cy}
                          r={ringR}
                          fill="none"
                          stroke={overCap ? "#DC2626" : isGold ? "#D97706" : "#10B981"}
                          strokeWidth="3.4"
                          strokeDasharray={`${guestDash} ${circ}`}
                          transform={`rotate(-90 ${cx} ${cy})`}
                          strokeLinecap="round"
                        />
                      )}

                      {stats.wcSlots > 0 && (
                        <circle
                          cx={cx}
                          cy={cy}
                          r={ringR}
                          fill="none"
                          stroke="#0284C7"
                          strokeWidth="3.6"
                          strokeDasharray={`${wcDash} ${circ}`}
                          strokeDashoffset={-guestDash}
                          transform={`rotate(-90 ${cx} ${cy})`}
                          strokeLinecap="round"
                        />
                      )}

                      <circle
                        cx={cx}
                        cy={cy}
                        r={TABLE_R}
                        fill={isSelected ? "#252338" : fill}
                        stroke={isSelected ? "#252338" : isGold ? "#D97706" : stroke}
                        strokeWidth={isGold || isSelected ? 2.2 : 1.4}
                      />

                      <text
                        x={cx}
                        y={cy - 3}
                        textAnchor="middle"
                        fill={isSelected ? "#FFFFFF" : "#252338"}
                        fontSize="10.5"
                        fontWeight="800"
                      >
                        {tbl.name}
                      </text>
                      <text
                        x={cx}
                        y={cy + 11}
                        textAnchor="middle"
                        fill={
                          isSelected
                            ? "#EAFA72"
                            : assignment
                            ? overCap
                              ? "#B42318"
                              : "#5A576B"
                            : "#8C899B"
                        }
                        fontSize="9.5"
                        fontWeight="700"
                      >
                        {assignment ? `${stats.totalSlots}/${cap}` : "0/10"}
                      </text>

                      {tbl.is_aisle_accessible && (
                        <g transform={`translate(${cx + TABLE_R - 3}, ${cy - TABLE_R + 3})`}>
                          <circle r="8" fill="#E0F2FE" stroke="#0284C7" strokeWidth="1.2" />
                          <text y="3" textAnchor="middle" fill="#075985" fontSize="9" fontWeight="800">
                            ♿
                          </text>
                        </g>
                      )}

                      {stats.hasElder && (
                        <g transform={`translate(${cx - TABLE_R + 3}, ${cy - TABLE_R + 3})`}>
                          <circle r="7" fill="#252338" stroke="#EAFA72" strokeWidth="1.2" />
                          <text y="3" textAnchor="middle" fill="#EAFA72" fontSize="8" fontWeight="800">
                            E
                          </text>
                        </g>
                      )}
                    </g>
                  );
                })}

                {/* Animated Gold/Amber Arrows for Late RSVP / Rescue Moves */}
                {rsvpArrows.map((arr, idx) => {
                  const mx = (arr.x1 + arr.x2) / 2;
                  const my = (arr.y1 + arr.y2) / 2 - 28;
                  return (
                    <path
                      key={`arrow-${idx}`}
                      d={`M ${arr.x1} ${arr.y1} Q ${mx} ${my} ${arr.x2} ${arr.y2}`}
                      fill="none"
                      stroke="#D97706"
                      strokeWidth="2.6"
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
                      <rect
                        x="-22"
                        y="-10"
                        width="44"
                        height="20"
                        rx="10"
                        fill={h.enabled ? "#252338" : "#E6E5E1"}
                        stroke={h.enabled ? "#D97706" : "#9E9CAD"}
                        strokeWidth="1.2"
                      />
                      <text
                        y="3.2"
                        textAnchor="middle"
                        fill={h.enabled ? "#EAFA72" : "#525060"}
                        fontSize="8.5"
                        fontWeight="800"
                      >
                        {h.enabled ? `🔥 H${h.id + 1}` : `H${h.id + 1} OFF`}
                      </text>
                    </g>
                  );
                })}
              </svg>

              {/* Subtle Hover Tooltip */}
              {hoveredTable && (
                <div className="table-tooltip">
                  <div style={{ fontWeight: 800, color: "#EAFA72" }}>
                    {hoveredTable.name} · {Math.round(hoveredTable.warmth_score * 100)}% Warmth ·{" "}
                    {assignment ? `${hoveredStats?.totalSlots || 0}/${hoveredTable.capacity}` : "0/10"} slots
                  </div>
                  <div style={{ color: "rgba(255,255,255,0.82)", marginTop: 2 }}>
                    {assignment
                      ? hoveredFams.length
                        ? hoveredFams.map((f) => `${f.name} (${f.size})`).join(", ")
                        : "Open table"
                      : hoveredTable.is_aisle_accessible
                      ? "Aisle-accessible table (ready to solve)"
                      : "Interior table (ready to solve)"}
                  </div>
                </div>
              )}
            </div>

            <div className="floorplan-caption">
              <span>
                Drag any heater to shift warmth live · Click a heater for &ldquo;Out of Gas&rdquo; · Click any table to inspect
              </span>
            </div>
          </div>

          {/* Right Column: ALL Live Panels Visibly Stacked */}
          <div className="right-column">
            {/* 1. Dynamic Status Alert Slot */}
            {cedarDecision && (
              <div className={`status-card ${cedarDecision.allowed ? "allow" : "deny"}`}>
                <div className="status-card-top">
                  <strong>
                    CEDAR {cedarDecision.decision} · {cedarDecision.role} · {cedarDecision.action}
                  </strong>
                  <span>
                    {(cedarDecision.policy_ids || []).map((pid) => (
                      <span key={pid} className="policy-chip">
                        {pid}
                      </span>
                    ))}
                  </span>
                </div>
                <div>{cedarDecision.reason}</div>
              </div>
            )}

            {assignment && (chilledElderTableCount > 0 || heaterDirty) && (
              <div className="status-card outage">
                <div>
                  <strong>
                    🔥 Heater Outage:{" "}
                    {chilledElderTableCount > 0
                      ? `${chilledElderTableCount} elder table(s) chilled`
                      : "warmth shifted"}{" "}
                    — Rescue without full reshuffle
                  </strong>
                </div>
                <button
                  type="button"
                  className="rescue-pill-btn"
                  onClick={handleRescueElders}
                  disabled={busyMode !== null}
                >
                  {busyMode === "rescue" ? "Rescuing..." : "Rescue Elders"}
                </button>
              </div>
            )}

            {infeasibleResult && infeasibleResult.feasible === false && (
              <div className="status-card infeasible" role="status">
                <div className="status-card-top">
                  <div>
                    <strong>FAIL-FAST · INFEASIBLE</strong>{" "}
                    <span className="policy-chip">{infeasibleResult.code}</span>
                  </div>
                  <button
                    type="button"
                    className="dismiss-x"
                    onClick={() => setInfeasibleResult(null)}
                    aria-label="Dismiss infeasible diagnostic"
                  >
                    ×
                  </button>
                </div>
                <div>{infeasibleResult.reason}</div>
                {infeasibleResult.suggestion && (
                  <div>
                    <strong>Suggestion:</strong> {infeasibleResult.suggestion}
                  </div>
                )}
              </div>
            )}

            {errorMsg && (
              <div className="status-card deny">
                <strong>Error:</strong> {errorMsg}
              </div>
            )}

            {/* 2. Table Inspector Card (Upcoming Style) */}
            {selectedTable && (
              <div className="white-card">
                <div className="inspector-head">
                  <div className="inspector-title-group">
                    <div className="dark-icon-badge">{selectedTable.name.replace("T-", "")}</div>
                    <div>
                      <div className="card-heading">Table Inspector · {selectedTable.name}</div>
                      <div className="card-meta">
                        {assignment
                          ? `${selectedStats?.totalSlots || 0}/${selectedTable.capacity} arc-slots used`
                          : `0/${selectedTable.capacity} arc-slots used`}
                      </div>
                    </div>
                  </div>
                </div>

                <div className="inspector-chips">
                  <span className="soft-chip warm">
                    Warmth {(selectedTable.warmth_score * 100).toFixed(0)}%
                  </span>
                  <span className={`soft-chip ${selectedTable.is_high_draught ? "draught" : ""}`}>
                    Draught {(selectedTable.draught_score * 100).toFixed(0)}%
                    {selectedTable.is_high_draught ? " (High)" : ""}
                  </span>
                  <span className={`soft-chip ${selectedTable.is_aisle_accessible ? "aisle" : ""}`}>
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
                            <div style={{ fontWeight: 700, color: "#252338" }}>{fam.name}</div>
                            <div className="tabular" style={{ fontSize: "10.5px", color: "#7C7A8C" }}>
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
                    <div className="card-meta">No families seated at this table.</div>
                  )
                ) : (
                  <div className="card-meta">
                    Click <strong>Solve (5 Parallel Tactics)</strong> to inspect seated families at {selectedTable.name}.
                  </div>
                )}
              </div>
            )}

            {/* 3. Constraint Audit Card */}
            <div className="white-card">
              <div className="card-title-row">
                <span className="card-heading">Constraint Audit</span>
                <span className="card-meta">
                  {kpis.hard_violations === 0 ? "0 Violations" : "Pre-solve check"}
                </span>
              </div>
              <div className="audit-list">
                {auditLog.map((item) => (
                  <div key={item.id} className="audit-item">
                    <span className={`audit-dot ${item.status}`} />
                    <div>
                      <strong style={{ color: "#252338" }}>{item.label}:</strong>{" "}
                      <span className="tabular" style={{ color: "#7C7A8C" }}>
                        {item.detail}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* 4. 5-Tactic Parallel Leaderboard Card (Always Visible) */}
            <div className="white-card">
              <div className="card-title-row">
                <span className="card-heading">5-Tactic Parallel Leaderboard</span>
                <span className="card-meta">
                  {tactics.length ? "Lowest soft penalty wins" : "Ready"}
                </span>
              </div>

              {tactics.length > 0 ? (
                <div className="leaderboard-list">
                  {tactics.map((t, idx) => {
                    const pastelCls = PASTEL_CYCLE[idx % PASTEL_CYCLE.length];
                    const span = Math.max(1, maxTacticSoft - minTacticSoft);
                    const pct = Math.max(25, Math.round(100 - ((t.soft_penalty - minTacticSoft) / span) * 55));
                    return (
                      <div key={t.tactic} className={`tactic-row-card ${t.is_winner ? "winner" : ""}`}>
                        <div className={`pastel-sq ${pastelCls}`}>0{idx + 1}</div>
                        <div className="tactic-mid">
                          <div className="tactic-name-line">
                            <span>{t.tactic}</span>
                            {t.is_winner && <span className="winner-pill">WINNER</span>}
                          </div>
                          <div className="tactic-bar-track">
                            <div className="tactic-bar-fill" style={{ width: `${pct}%` }} />
                          </div>
                        </div>
                        <div className="tactic-right">
                          {t.soft_penalty.toFixed(1)} pts
                          <span>
                            {t.runtime_ms.toFixed(0)} ms · {t.hard_violations} viol
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="card-meta">
                  Click <strong>Solve (5 Parallel Tactics)</strong> to race all 5 simulated-annealing workers.
                </div>
              )}
            </div>

            {/* 5. Late RSVP / Heater Rescue Diff Card (Always Visible When Active) */}
            {rsvpDiff && (
              <div className="white-card">
                <div className="card-title-row">
                  <span className="card-heading">
                    {rsvpDiff.mode === "heater_rescue"
                      ? "Heater Outage Rescue Diff"
                      : "Late RSVP Minimal-Disruption Diff"}
                  </span>
                  <span className="winner-pill">
                    {rsvpDiff.mode === "heater_rescue"
                      ? "ELDER RESCUE"
                      : `TIER ${rsvpDiff.tier_used ?? rsvpDiff.tier}`}
                  </span>
                </div>

                <div className="diff-summary-pill">
                  Only {rsvpDiff.guests_moved} of {rsvpDiff.guests_moved + rsvpDiff.guests_untouched} guests moved ·{" "}
                  {rsvpDiff.guests_untouched} untouched
                </div>

                <div className="diff-list">
                  {rsvpDiff.late_family && (
                    <div className="diff-hop-row">
                      <div className="pastel-sq lime">+</div>
                      <div>
                        <strong style={{ color: "#252338" }}>{rsvpDiff.late_family.family_name}</strong>
                        <div className="tabular" style={{ fontSize: "10.5px", color: "#7C7A8C" }}>
                          {rsvpDiff.late_family.size} guests · {rsvpDiff.late_family.wheelchair_count} WC · Added
                        </div>
                      </div>
                      <span className="diff-route">
                        → T-{String(rsvpDiff.late_family.to_table + 1).padStart(2, "0")}
                      </span>
                    </div>
                  )}

                  {(rsvpDiff.moved_families || []).map((mv, idx) => (
                    <div key={mv.family_id} className="diff-hop-row">
                      <div className={`pastel-sq ${PASTEL_CYCLE[idx % PASTEL_CYCLE.length]}`}>
                        {idx + 1}
                      </div>
                      <div>
                        <strong style={{ color: "#252338" }}>{mv.family_name}</strong>
                        <div className="tabular" style={{ fontSize: "10.5px", color: "#7C7A8C" }}>
                          {mv.size} guests · {rsvpDiff.mode === "heater_rescue" ? "Thermal rescue" : "Ejection chain"}
                        </div>
                      </div>
                      <span className="diff-route">
                        T-{String(mv.from_table + 1).padStart(2, "0")} → T-{String(mv.to_table + 1).padStart(2, "0")}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </section>
      </div>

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
            <div className="card-title-row">
              <div>
                <div className="card-heading">AWS Cedar Policy Source (seating.cedar)</div>
                <div className="card-meta">
                  Evaluated live on every Solve, Late RSVP, Elder Rescue, and Heater Toggle via cedarpy
                </div>
              </div>
              <button
                type="button"
                className="modal-close-btn"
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
