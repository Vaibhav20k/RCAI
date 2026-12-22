// RCAI Autonomous AI Investigator - Instrument Controller with Live SSE Streaming
const DEFAULT_REMOTE_API = "https://rcai-backend.onrender.com";
// Same origin when the backend serves the console (the default); the remote API only for the separately hosted static build.
const API_BASE = window.RCAI_API_URL ||
                 window.localStorage.getItem("RCAI_API_URL") ||
                 (window.location.hostname.endsWith("vercel.app") ? DEFAULT_REMOTE_API : "");

let currentIncident = null;
let currentInvestigation = null;
let currentReport = null;
let currentOutcome = null;
let allEvidenceStore = {};
let allIncidents = [];
let scenarioCatalog = [];
let pendingRemediationProposal = null;
let currentInvestigationRequestId = 0;
let knownTopologyServices = new Set(["api-gateway", "order-service", "payment-service", "dependency-service", "worker-service"]);

document.addEventListener("DOMContentLoaded", async () => {
    setupNavigation();
    setupThemeSwitcher();
    await Promise.all([checkHealthAndConfig(), loadScenarios()]);
    await loadTopology();
    await loadActiveIncident();
    setupEventHandlers();
    setupBenchmarkHandlers();
    window.__RCAI_READY = true;
    document.body.setAttribute("data-rcai-ready", "true");
});

async function checkHealthAndConfig() {
    try {
        const resp = await rcaiFetch(`${API_BASE}/health`);
        if (!resp.ok) return;
        const h = await resp.json();
        const llmBadge = document.getElementById("header-llm-badge");
        const dsBadge = document.getElementById("header-datasource-badge");
        if (llmBadge) {
            if (h.llm_backend === "ollama") {
                llmBadge.innerText = `ENGINE: OLLAMA (${h.ollama_model || "phi4-mini"})`;
                llmBadge.style.color = "var(--accent)";
            } else if (h.llm_backend === "hosted") {
                llmBadge.innerText = "ENGINE: HOSTED (GPT-4o)";
                llmBadge.style.color = "var(--warning)";
            } else {
                llmBadge.innerText = "ENGINE: RULE-BASED";
                llmBadge.style.color = "var(--text-secondary)";
            }
        }
        if (dsBadge) {
            dsBadge.innerText = `SOURCE: ${(h.data_source || "simulator").toUpperCase()}`;
        }
    } catch (e) {
        console.warn("Health probe failed:", e);
    }
}

// 1. Navigation Tabs
function setupNavigation() {
    document.querySelectorAll(".nav-item").forEach(item => {
        item.addEventListener("click", () => {
            document.querySelectorAll(".nav-item").forEach(n => n.classList.remove("active"));
            document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
            item.classList.add("active");
            const targetId = item.getAttribute("data-tab");
            const panel = document.getElementById(targetId);
            if (panel) panel.classList.add("active");

            if (targetId === "tab-incidents") {
                loadIncidentsList();
            } else if (targetId === "tab-evidence") {
                renderEvidenceExplorer();
            } else if (targetId === "tab-benchmarks") {
                loadBenchmarks();
            }
        });
    });
}

// 2. Load Scenarios into Header Dropdown
async function loadScenarios() {
    try {
        const resp = await rcaiFetch(`${API_BASE}/api/scenarios`);
        if (!resp.ok) return;
        const scenarios = await resp.json();
        if (!Array.isArray(scenarios) || scenarios.length === 0) return;

        scenarioCatalog = scenarios;
        const select = document.getElementById("scenario-select");
        if (!select) return;
        const currentVal = select.value;
        select.innerHTML = scenarios.map(sc => `
            <option value="${sc.scenario_id}" ${sc.scenario_id === currentVal ? "selected" : ""}>${sc.name} [${sc.service}]</option>
        `).join("");
        if (currentVal && Array.from(select.options).some(o => o.value === currentVal)) {
            select.value = currentVal;
        }
    } catch (err) {
        console.warn("Using default scenario catalog (backend loading or remote):", err);
    }
}

// 3. Load Topology Graph
async function loadTopology(faultService = null) {
    try {
        const resp = await rcaiFetch(`${API_BASE}/api/topology`);
        if (!resp.ok) return;
        const data = await resp.json();
        const container = document.getElementById("topology-graph");
        if (!container || !data.nodes) return;

        data.nodes.forEach(node => {
            if (node && node.id) knownTopologyServices.add(node.id);
        });

        container.innerHTML = data.nodes.map(node => {
            const isFault = (faultService && node.id === faultService) || node.has_fault;
            const mode = (node.mode || "SIMULATED").toUpperCase();
            const modeClass = mode === "LIVE" ? "live" : (mode === "UNREACHABLE" ? "unreachable" : "simulated");
            return `
                <div class="topo-node ${isFault ? "fault-node" : ""}" data-service="${node.id}">
                    <div class="topo-node-header">
                        <span class="node-name mono">${node.name}</span>
                        <span class="node-status-dot"></span>
                    </div>
                    <span class="node-type">${node.type.toUpperCase()} | ${isFault ? "FAULT" : "HEALTHY"}</span>
                    <span class="node-mode-badge ${modeClass}">[${mode}]</span>
                </div>
            `;
        }).join("");

        document.querySelectorAll(".topo-node").forEach(n => {
            n.addEventListener("click", () => {
                const sId = n.getAttribute("data-service");
                highlightServiceEvidence(sId);
            });
        });
    } catch (err) {
        console.error("Failed to load topology:", err);
    }
}

function highlightServiceEvidence(serviceId) {
    const evTab = document.querySelector('[data-tab="tab-evidence"]');
    if (evTab) evTab.click();
    renderEvidenceExplorer(serviceId);
}

// 4. Reset Transient Investigation UI State
function resetTransientInvestigationUI(clearIncident = false) {
    currentInvestigationRequestId++;
    currentInvestigation = null;
    currentReport = null;
    currentOutcome = null;
    allEvidenceStore = {};
    pendingRemediationProposal = null;

    if (clearIncident) {
        currentIncident = null;
    }

    renderIncidentContext(currentIncident);
    updateKPIs(currentIncident, null, null);
    updateStepper(currentIncident ? (currentIncident.status || "DETECTED") : "DETECTED");

    renderHypotheses(null);
    renderTimeline([]);
    renderNextAction(null);
    renderBudget(null);
    renderVerification(null);
    renderRemediation(null, null);
    renderOutcome(null);

    const runBtn = document.getElementById("btn-run-investigation");
    if (runBtn) {
        runBtn.disabled = false;
        runBtn.innerText = "RUN AUTONOMOUS INVESTIGATION";
    }

    const remModal = document.getElementById("remediation-modal");
    if (remModal) remModal.classList.add("hidden");
    const evModal = document.getElementById("evidence-modal");
    if (evModal) evModal.classList.add("hidden");
}

// 5. Load Active Incident with Case-Scoped Rendering
async function loadActiveIncident(specificIncidentId = null) {
    try {
        const resp = await rcaiFetch(`${API_BASE}/api/incidents`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const incidents = await resp.json();
        allIncidents = incidents;
        if (!incidents || incidents.length === 0) {
            resetTransientInvestigationUI(true);
            return;
        }

        let target = incidents[incidents.length - 1];
        if (specificIncidentId) {
            target = incidents.find(i => i.incident_id === specificIncidentId) || target;
        }

        const detailResp = await rcaiFetch(`${API_BASE}/api/incidents/${target.incident_id}`);
        if (!detailResp.ok) throw new Error(`HTTP ${detailResp.status}`);
        const fullData = await detailResp.json();

        // Increment request ID to cancel any prior in-flight requests
        currentInvestigationRequestId++;

        currentIncident = fullData.incident;
        currentInvestigation = fullData.investigation || null;
        currentReport = fullData.report || null;
        currentOutcome = fullData.outcome || null;
        allEvidenceStore = (currentInvestigation && currentInvestigation.evidence_store) ? currentInvestigation.evidence_store : {};

        // Sync dropdown with current incident. Its scenario_id is an opaque alias (so the agent cannot read the answer), hence match by symptom.
        const scenarioSelect = document.getElementById("scenario-select");
        const scenario = scenarioCatalog.find(sc => sc.symptom === currentIncident.symptom && sc.service === currentIncident.service);
        if (scenarioSelect && scenario) scenarioSelect.value = scenario.scenario_id;

        // Render incident metadata & topology
        renderIncidentContext(currentIncident);
        updateKPIs(currentIncident, currentInvestigation, currentReport);
        updateStepper((currentInvestigation && currentInvestigation.phase) || currentIncident.status || "DETECTED");
        const pill = document.getElementById("incident-status-pill");
        if (pill && currentInvestigation) pill.innerText = `STATE: ${currentInvestigation.phase}`;
        const faultService = currentIncident.status === "RESOLVED" ? null : currentIncident.service;
        await loadTopology(faultService);

        // Case-scoped rendering: if uninvestigated, render clean empty states; if investigated, render results
        renderHypotheses(currentInvestigation ? currentInvestigation.hypotheses : null);
        renderTimeline(currentInvestigation ? currentInvestigation.action_history : []);
        renderBudget(currentInvestigation ? currentInvestigation.budget : null);
        if (currentInvestigation && currentInvestigation.action_history && currentInvestigation.action_history.length > 0) {
            renderNextAction(currentInvestigation.action_history[currentInvestigation.action_history.length - 1]);
        } else {
            renderNextAction(null);
        }

        renderVerification(currentReport);
        renderRemediation(currentReport, currentOutcome);
        renderOutcome(currentOutcome);

        const runBtn = document.getElementById("btn-run-investigation");
        if (runBtn) {
            runBtn.disabled = false;
            runBtn.innerText = (currentInvestigation && currentInvestigation.is_completed) ? "RE-RUN INVESTIGATION" : "RUN AUTONOMOUS INVESTIGATION";
        }
    } catch (err) {
        console.error("Failed to load active incident:", err);
    }
}

// 6. Render Incident Context Banner
function renderIncidentContext(inc) {
    const idBadge = document.getElementById("incident-id-badge");
    const sevPill = document.getElementById("incident-severity-pill");
    const srvPill = document.getElementById("incident-service-pill");
    const stPill = document.getElementById("incident-status-pill");
    const sympDisplay = document.getElementById("incident-symptom-display");
    const modeBanner = document.getElementById("incident-mode-banner");

    if (!inc) {
        if (idBadge) idBadge.innerText = "ID: --";
        if (sevPill) sevPill.innerText = "CRITICAL";
        if (srvPill) srvPill.innerText = "SERVICE: --";
        if (stPill) {
            stPill.innerText = "STATE: DETECTED";
            stPill.style.color = "";
        }
        if (sympDisplay) sympDisplay.innerText = "Awaiting fault anomaly detection...";
        if (modeBanner) {
            modeBanner.style.display = "none";
            modeBanner.className = "mode-banner";
            modeBanner.innerHTML = "";
        }
        return;
    }

    if (idBadge) idBadge.innerText = `ID: ${inc.incident_id}`;
    if (sevPill) sevPill.innerText = inc.severity;
    if (srvPill) srvPill.innerText = `SERVICE: ${inc.service.toUpperCase()}`;
    if (stPill) {
        stPill.innerText = `STATE: ${inc.status}`;
        stPill.style.color = inc.status === "RESOLVED" ? "var(--verified)" : "";
    }
    if (sympDisplay) sympDisplay.innerText = inc.symptom;

    if (modeBanner) {
        modeBanner.style.display = "block";
        const mode = (inc.target_mode || "SIMULATED").toUpperCase();
        if (mode === "LIVE") {
            modeBanner.className = "mode-banner mode-banner-live";
            modeBanner.innerHTML = "● LIVE MODE: Connected to live running process via real HTTP socket telemetry.";
        } else if (mode === "UNREACHABLE") {
            modeBanner.className = "mode-banner mode-banner-unreachable";
            modeBanner.innerHTML = "✖ UNREACHABLE: Target service port is not responding. Live HTTP socket probe failed.";
        } else {
            modeBanner.className = "mode-banner mode-banner-simulated";
            modeBanner.innerHTML = "⚠ SIMULATED MODE: In-memory surrogate active — not connected to a live running process. Telemetry and remediation are simulated.";
        }
    }
}

// 7. Update KPI Strip
function updateKPIs(inc, inv, rep) {
    const activeCountEl = document.getElementById("kpi-active-count");
    if (activeCountEl) {
        activeCountEl.innerText = String(allIncidents.filter(i => i.status !== "RESOLVED").length).padStart(2, "0");
    }

    const confEl = document.getElementById("kpi-confidence");
    const verifEl = document.getElementById("kpi-verification");
    const budgetEl = document.getElementById("budget-meter-text");
    const budgetFillEl = document.getElementById("budget-meter-fill");

    if (rep && rep.root_cause_decision && !rep.root_cause_decision.is_unknown) {
        if (confEl) confEl.innerText = `${(rep.root_cause_decision.confidence * 100).toFixed(1)}%`;
        if (verifEl) {
            verifEl.innerText = "VERIFIED";
            verifEl.className = "kpi-value mono status-verified";
        }
    } else if (inv && inv.hypotheses && inv.hypotheses.length > 0) {
        const top = Math.max(...inv.hypotheses.map(h => h.confidence));
        if (confEl) confEl.innerText = `${(top * 100).toFixed(1)}%`;
        if (verifEl) {
            verifEl.innerText = "UNVERIFIED";
            verifEl.className = "kpi-value mono status-unverified";
        }
    } else {
        if (confEl) confEl.innerText = "0.0%";
        if (verifEl) {
            verifEl.innerText = "UNVERIFIED";
            verifEl.className = "kpi-value mono status-unverified";
        }
    }

    if (inv && inv.budget) {
        const used = inv.budget.tool_calls_used || 0;
        const max = inv.budget.tool_calls_max || 15;
        const time = inv.budget.time_seconds_used;
        if (budgetEl) budgetEl.innerText = `${used} / ${max}${time !== undefined ? ` (${time}s)` : ""}`;
        const kpiBudget = document.getElementById("kpi-budget");
        if (kpiBudget) kpiBudget.innerText = `${used} / ${max}`;  // was never updated before
        const pct = Math.min(100, Math.round((used / max) * 100));
        if (budgetFillEl) budgetFillEl.style.width = `${pct}%`;
    } else {
        if (budgetEl) budgetEl.innerText = "0 / --";
        const kpiBudget = document.getElementById("kpi-budget");
        if (kpiBudget) kpiBudget.innerText = "0 / --";
        if (budgetFillEl) budgetFillEl.style.width = "0%";
    }
}

// 8. Update Stepper (Visual State Machine)
function updateStepper(status) {
    const stageMap = {
        "DETECTED": 1,
        "INVESTIGATING": 2,
        "ROOT_CAUSE_PROPOSED": 4,
        "REMEDIATION_PENDING": 5,
        "REMEDIATION_EXECUTED": 6,
        "RESOLVED": 7,
        "UNRESOLVED": 7,
        // backend investigation phases
        "RECEIVED": 1, "VALIDATING": 2, "HYPOTHESIZING": 3, "INVESTIGATING": 3, "DIAGNOSING": 4,
        "AWAITING_APPROVAL": 5, "EXECUTING": 6, "VERIFYING": 6, "ROLLED_BACK": 7,
        "INSUFFICIENT_EVIDENCE": 4, "ESCALATED": 4, "REJECTED": 5, "FAILED": 1
    };
    const activeStep = stageMap[status] || 1;

    document.querySelectorAll(".step-item").forEach((item, index) => {
        const stepNum = index + 1;
        item.classList.remove("active", "completed");
        if (stepNum < activeStep) {
            item.classList.add("completed");
        } else if (stepNum === activeStep) {
            item.classList.add("active");
        }
    });
}

// 9. Injection & Reset Handlers
async function handleInjectScenario(scId) {
    const btn = document.getElementById("btn-inject-scenario");
    if (btn) {
        btn.disabled = true;
        btn.innerText = "INJECTING...";
    }

    // Immediately clear previous case results & transient UI
    resetTransientInvestigationUI();

    try {
        const resp = await rcaiFetch(`${API_BASE}/api/scenarios/inject/${scId}`, { method: "POST" });
        if (resp.status === 401) return;  // the key box is now showing
        if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText}`);
        const data = await resp.json();
        const newIncidentId = data.incident ? data.incident.incident_id : null;
        await loadActiveIncident(newIncidentId);
    } catch (err) {
        alert("Scenario injection error: " + err);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerText = "INJECT SCENARIO";
        }
    }
}

async function handleResetInvestigation() {
    const refreshBtn = document.getElementById("btn-refresh-state");
    const resetCtaBtn = document.getElementById("btn-reset-investigation-cta");

    [refreshBtn, resetCtaBtn].forEach(b => {
        if (b) {
            b.classList.add("spinning");
            b.disabled = true;
        }
    });

    try {
        // Reset transient UI state immediately
        resetTransientInvestigationUI();

        // If an incident exists, re-inject the current scenario to start fresh
        const scenarioSelect = document.getElementById("scenario-select");
        const scId = scenarioSelect ? scenarioSelect.value : null;
        if (scId) {
            await handleInjectScenario(scId);
        } else {
            await loadScenarios();
            await loadActiveIncident();
            await loadTopology();
        }

        // Refresh currently active tab content if applicable
        const activeTab = document.querySelector(".nav-item.active");
        const targetTabId = activeTab ? activeTab.getAttribute("data-tab") : null;
        if (targetTabId === "tab-incidents") {
            loadIncidentsList();
        } else if (targetTabId === "tab-evidence") {
            renderEvidenceExplorer();
        }
    } catch (err) {
        console.error("Reset investigation error:", err);
    } finally {
        setTimeout(() => {
            [refreshBtn, resetCtaBtn].forEach(b => {
                if (b) {
                    b.classList.remove("spinning");
                    b.disabled = false;
                }
            });
        }, 300);
    }
}

// Live view: relay persisted events over SSE; after each event re-read real state from the backend.
function describeEvent(e) {
    const p = e.payload || {};
    switch (e.type) {
        case "PHASE_CHANGED": return `phase ${p.from} -> ${p.to}: ${p.reason}`;
        case "HYPOTHESES_GENERATED": return `hypotheses (${p.source}): ` + (p.hypotheses || []).map(h => `${h.category}=${h.confidence}`).join(", ");
        case "TOOL_SELECTED": return `select ${p.tool}: ${p.reason}`;
        case "TOOL_EXECUTED": return `ran ${p.tool || p.tool_name}: ${p.status}${p.error_class ? " [" + p.error_class + "]" : ""}${p.retry_count ? " retries=" + p.retry_count : ""}${p.fallback_for ? " (fallback for " + p.fallback_for + ")" : ""}`;
        case "EVIDENCE_RECORDED": return `evidence ${p.evidence_id} sha256=${String(p.hash).slice(0, 12)}...: ${p.summary}`;
        case "HYPOTHESES_UPDATED": return "update: " + (p.impact || []).map(i => `${i.category} ${i.previous_confidence}->${i.new_confidence}`).join(", ");
        case "DIAGNOSIS": return p.is_unknown ? `no diagnosis: ${p.description}` : `diagnosis ${p.category}@${p.service} (${p.confidence})`;
        case "REMEDIATION_PROPOSED": return `proposed ${p.action} on ${p.target} (risk ${p.risk})`;
        case "APPROVAL_REQUESTED": return `approval requested ${p.approval_id}`;
        case "APPROVAL_DECIDED": return `approval ${p.approved ? "granted" : "rejected"} by ${p.decided_by}`;
        case "REMEDIATION_EXECUTED": return `remediation ${p.status}${p.error ? ": " + p.error : ""}`;
        case "VERIFICATION_RESULT": return `verification: ${p.summary}`;
        default: return `${e.type} ${JSON.stringify(p).slice(0, 120)}`;
    }
}

function followInvestigation(invId, incidentId, requestId) {
    const list = document.getElementById("live-events");
    const status = document.getElementById("live-events-status");
    list.innerHTML = "";
    if (status) status.innerText = "STREAMING";
    return new Promise((resolve) => {
        const src = new EventSource(`${API_BASE}/api/v1/investigations/${invId}/stream`);
        let refreshTimer = null;
        const refresh = () => {
            clearTimeout(refreshTimer);
            refreshTimer = setTimeout(() => { if (currentIncident && currentIncident.incident_id === incidentId) loadActiveIncident(incidentId); }, 150);
        };
        src.onmessage = () => {};
        const handler = (ev) => {
            const e = JSON.parse(ev.data);
            const li = document.createElement("li");
            li.textContent = `[${new Date(e.ts * 1000).toLocaleTimeString()}] ${describeEvent(e)}`;
            if (e.type === "TOOL_EXECUTED" && (e.payload || {}).error_class) li.style.color = "var(--warning)";
            list.appendChild(li);
            list.scrollTop = list.scrollHeight;
            refresh();
        };
        ["PHASE_CHANGED", "HYPOTHESES_GENERATED", "TOOL_SELECTED", "TOOL_EXECUTED", "EVIDENCE_RECORDED", "HYPOTHESES_UPDATED",
         "DIAGNOSIS", "REMEDIATION_PROPOSED", "APPROVAL_REQUESTED", "APPROVAL_DECIDED", "APPROVAL_USED", "REMEDIATION_EXECUTED",
         "VERIFICATION_RESULT", "INCIDENT_VALIDATED", "INVESTIGATION_CREATED", "RESUMED"].forEach(t => src.addEventListener(t, handler));
        src.addEventListener("END", (ev) => {
            if (status) status.innerText = `ENDED: ${JSON.parse(ev.data).phase}`;
            src.close();
            loadActiveIncident(incidentId).then(resolve);
        });
        src.onerror = () => {
            if (status) status.innerText = "DISCONNECTED (state is persisted; reload to resume)";
            src.close();
            resolve();
        };
    });
}

// 10. Event Handlers
function setupEventHandlers() {
    // Reset / Refresh Investigation Controls
    const refreshBtn = document.getElementById("btn-refresh-state");
    if (refreshBtn) refreshBtn.addEventListener("click", handleResetInvestigation);
    const resetCtaBtn = document.getElementById("btn-reset-investigation-cta");
    if (resetCtaBtn) resetCtaBtn.addEventListener("click", handleResetInvestigation);

    // Scenario Dropdown Change: immediately clears previous case results and loads clean state for new case
    const scenarioSelect = document.getElementById("scenario-select");
    if (scenarioSelect) {
        scenarioSelect.addEventListener("change", async (e) => {
            const scId = e.target.value;
            if (scId) {
                await handleInjectScenario(scId);
            }
        });
    }

    // Inject Scenario Button
    const injectBtn = document.getElementById("btn-inject-scenario");
    if (injectBtn) {
        injectBtn.addEventListener("click", async () => {
            const scId = document.getElementById("scenario-select").value;
            if (scId) {
                await handleInjectScenario(scId);
            }
        });
    }

    // Run Investigation (with race-condition protection)
    const runBtn = document.getElementById("btn-run-investigation");
    if (runBtn) {
        runBtn.addEventListener("click", async () => {
            if (!currentIncident) return;
            const targetIncidentId = currentIncident.incident_id;
            const requestId = ++currentInvestigationRequestId;

            runBtn.disabled = true;
            runBtn.innerText = "INVESTIGATING...";
            updateStepper("INVESTIGATING");
            const statusPill = document.getElementById("incident-status-pill");
            if (statusPill) statusPill.innerText = "STATE: INVESTIGATING";

            try {
                const resp = await rcaiFetch(`${API_BASE}/api/v1/investigations`, {
                    method: "POST", headers: authHeaders(), body: JSON.stringify({incident_id: targetIncidentId})});
                const body = await resp.json();
                if (!resp.ok) throw new Error((body.error && body.error.message) || `HTTP ${resp.status}`);
                await followInvestigation(body.data.investigation_id, targetIncidentId, requestId);
            } catch (err) {
                if (requestId !== currentInvestigationRequestId || !currentIncident || currentIncident.incident_id !== targetIncidentId) {
                    return;
                }
                alert("Investigation error: " + err);
                resetTransientInvestigationUI();
            } finally {
                if (currentIncident && currentIncident.incident_id === targetIncidentId) {
                    runBtn.disabled = false;
                    runBtn.innerText = (currentInvestigation && currentInvestigation.is_completed) ? "RE-RUN INVESTIGATION" : "RUN AUTONOMOUS INVESTIGATION";
                }
            }
        });
    }

    // Modal Actions
    const modalCancelBtn = document.getElementById("btn-modal-cancel");
    if (modalCancelBtn) {
        modalCancelBtn.addEventListener("click", () => {
            document.getElementById("remediation-modal")?.classList.add("hidden");
        });
    }

    const modalConfirmBtn = document.getElementById("btn-modal-confirm");
    if (modalConfirmBtn) modalConfirmBtn.addEventListener("click", executeConfirmedRemediation);

    const evModalCloseBtn = document.getElementById("btn-ev-modal-close");
    if (evModalCloseBtn) {
        evModalCloseBtn.addEventListener("click", () => {
            document.getElementById("evidence-modal")?.classList.add("hidden");
        });
    }

    // Evidence Source Filter
    const evFilter = document.getElementById("evidence-source-filter");
    if (evFilter) {
        evFilter.addEventListener("change", () => {
            renderEvidenceExplorer();
        });
    }

    // Run Benchmarks
    const benchBtn = document.getElementById("btn-run-benchmarks");
    if (benchBtn) benchBtn.addEventListener("click", loadBenchmarks);
}

// 11. Render Hypotheses Board
function renderHypotheses(hypotheses) {
    const container = document.getElementById("hypotheses-list");
    if (!container) return;
    if (!hypotheses || hypotheses.length === 0) {
        container.innerHTML = "<div class=\"empty-state\">No candidate hypotheses generated. Awaiting autonomous investigation.</div>";
        return;
    }

    const maxConf = Math.max(...hypotheses.map(h => h.confidence));

    container.innerHTML = hypotheses.map(h => {
        const isLeading = (h.confidence === maxConf && h.status !== "REJECTED" && h.confidence > 0.35);
        const isRejected = (h.status === "REJECTED");
        const confPct = (h.confidence * 100).toFixed(1);

        return `
            <div class="hypo-card ${isLeading ? "leading" : ""} ${isRejected ? "rejected" : ""}" data-hypo-id="${h.hypothesis_id}">
                <div class="hypo-header-row">
                    <span class="hypo-title-tag">H: ${h.category.toUpperCase()}</span>
                    <span class="pill mono">${h.status}</span>
                </div>
                <div class="hypo-desc-text">${h.description}</div>
                <div class="hypo-bar-row">
                    <div class="hypo-bar-track">
                        <div class="hypo-bar-val" style="width: ${confPct}%;"></div>
                    </div>
                    <span class="hypo-percent mono">${confPct}%</span>
                </div>
                <div class="hypo-footer-row">
                    <span>Target: <code>${h.target_service}</code></span>
                    <span>Supporting: <strong>${(h.supporting_evidence || []).length}</strong> | Contradicting: <strong>${(h.contradicting_evidence || []).length}</strong></span>
                </div>
                <div class="hypo-detail-drawer hidden" id="drawer-${h.hypothesis_id}">
                    <div><strong>Supporting Evidence:</strong> ${(h.supporting_evidence || []).join(", ") || "None"}</div>
                    <div><strong>Contradicting Evidence:</strong> ${(h.contradicting_evidence || []).join(", ") || "None"}</div>
                    <div><strong>Assigned Action:</strong> <code>${h.next_action || "None"}</code></div>
                </div>
            </div>
        `;
    }).join("");

    document.querySelectorAll(".hypo-card").forEach(card => {
        card.addEventListener("click", () => {
            const hId = card.getAttribute("data-hypo-id");
            const drawer = document.getElementById(`drawer-${hId}`);
            if (drawer) drawer.classList.toggle("hidden");
        });
    });
}

// 12. Render Next Action Box
function renderNextAction(lastAction) {
    const box = document.getElementById("next-action-card");
    if (!box) return;
    if (!lastAction) {
        box.innerHTML = "<div class=\"action-box-empty\">Awaiting active investigation loop...</div>";
        return;
    }
    box.innerHTML = `
        <div><strong>SELECTED DIAGNOSTIC TOOL:</strong> <code class="mono">${lastAction.tool_name}</code></div>
        <div><strong>ARGUMENTS:</strong> <code class="mono">${JSON.stringify(lastAction.arguments)}</code></div>
        <div style="margin: 4px 0;"><strong>UTILITY RATIONALE:</strong> <span style="color:var(--accent)">${lastAction.selection_reason || "Expected Information Gain vs Action Cost optimal"}</span></div>
        <div><strong>EXECUTION LATENCY:</strong> <span class="mono">${(lastAction.duration_ms || 0).toFixed(1)}ms</span> | <strong>STATUS:</strong> <span class="mono">${lastAction.result_status || "COMPLETED"}</span></div>
    `;
}

// 13. Render Trajectory Timeline
function renderTimeline(actions) {
    const container = document.getElementById("trajectory-timeline");
    const countBadge = document.getElementById("trajectory-step-count");
    if (!container) return;
    if (!actions || actions.length === 0) {
        container.innerHTML = "<div class=\"empty-state\">No diagnostic tool calls executed yet. Ready for autonomous investigation.</div>";
        if (countBadge) countBadge.innerText = "0 STEPS";
        return;
    }
    if (countBadge) countBadge.innerText = `${actions.length} STEPS`;

    const mode = currentIncident ? (currentIncident.target_mode || "SIMULATED").toUpperCase() : "SIMULATED";
    let modeBanner = "";
    if (mode === "SIMULATED") {
        modeBanner = `<div class="mode-banner mode-banner-simulated" style="margin-bottom:12px;">⚠ SIMULATED MODE: In-memory surrogate active — not connected to a live running process. Telemetry is simulated.</div>`;
    } else if (mode === "LIVE") {
        modeBanner = `<div class="mode-banner mode-banner-live" style="margin-bottom:12px;">● LIVE MODE: Diagnostic tools executed against live running HTTP socket endpoints.</div>`;
    }

    container.innerHTML = modeBanner + actions.map(a => `
        <div class="timeline-entry">
            <div class="timeline-entry-top">
                <span class="timeline-step-num mono">STEP ${a.step_index}</span>
                <span class="timeline-tool mono">${a.tool_name}(${JSON.stringify(a.arguments)})</span>
                <span class="mono" style="color:var(--text-faint)">${(a.duration_ms || 0).toFixed(1)}ms</span>
            </div>
            <div class="timeline-reason">${a.selection_reason || ""}</div>
            ${a.hypothesis_impact && a.hypothesis_impact.length > 0 ? `
                <div class="timeline-impact-row mono">
                    IMPACT: ${a.hypothesis_impact.map(i => `${i.category.toUpperCase()} (${(i.previous_confidence*100).toFixed(0)}% → ${(i.new_confidence*100).toFixed(0)}% [${i.status}])`).join(" | ")}
                </div>
            ` : ""}
        </div>
    `).join("");
}

// 14. Render Budget Meter
function renderBudget(budget) {
    const budgetText = document.getElementById("budget-meter-text");
    const budgetFill = document.getElementById("budget-meter-fill");
    if (!budgetText || !budgetFill) return;

    if (!budget) {
        budgetText.innerText = "0 / 15";
        budgetFill.style.width = "0%";
        return;
    }
    const used = budget.tool_calls_used || 0;
    const max = budget.tool_calls_max || 15;
    const pct = Math.min(100, Math.round((used / max) * 100));
    const time = budget.time_seconds_used;
    budgetText.innerText = `${used} / ${max}${time !== undefined ? ` (${time}s)` : ""}`;
    budgetFill.style.width = `${pct}%`;
}

// 15. Render Root Cause Verification Panel
function renderVerification(report) {
    const card = document.getElementById("verif-card");
    const badge = document.getElementById("verif-status-badge");
    if (!card) return;

    if (!report || !report.root_cause_decision) {
        card.className = "verif-card";
        if (badge) {
            badge.innerText = "UNVERIFIED";
            badge.style.color = "";
        }
        card.innerHTML = "<div class=\"empty-state\">Diagnosis verification will trigger upon investigation convergence.</div>";
        return;
    }

    const dec = report.root_cause_decision;
    if (dec.is_unknown) {
        card.className = "verif-card unverified";
        if (badge) {
            badge.innerText = "UNCERTAIN / UNKNOWN";
            badge.style.color = "var(--critical)";
        }
        card.innerHTML = `
            <div class="verif-title" style="color:var(--critical)">ROOT CAUSE UNKNOWN</div>
            <p>${dec.description}</p>
            <div style="margin-top:6px; color:var(--text-faint)">Reason: Insufficient trusted evidence signatures collected within budget limit.</div>
        `;
        return;
    }

    card.className = "verif-card verified";
    if (badge) {
        badge.innerText = "100% PROVENANCED";
        badge.style.color = "var(--verified)";
    }
    card.innerHTML = `
        <div class="verif-title">VERIFIED ROOT CAUSE: ${dec.root_cause_category.toUpperCase()}</div>
        <div style="margin-bottom:6px; font-weight:600;">${dec.description}</div>
        <div><strong>Root Cause Service:</strong> <code class="mono">${dec.root_cause_service}</code> | <strong>Confidence:</strong> <span class="mono" style="color:var(--verified)">${(dec.confidence*100).toFixed(1)}%</span></div>
        <div style="margin-top:8px; font-family:var(--font-mono); font-size:11px; color:var(--verified)">
            ● ${(dec.supporting_evidence_ids || []).length} Grounded SHA256 Evidence Signatures Verified
        </div>
    `;
}

// 16. Render Remediation Panel
function renderRemediation(report, existingOutcome) {
    // Shows exactly what the backend proposed and what the approval covers; nothing is inferred client-side.
    const container = document.getElementById("remediation-content");
    const badge = document.getElementById("policy-status-badge");
    if (!container) return;
    const inv = currentInvestigation || {};
    const phase = inv.phase || "";
    const setBadge = (t, c) => { if (badge) { badge.innerText = t; badge.style.color = c || ""; } };
    pendingRemediationProposal = null;
    if (!report || !report.root_cause_decision) {
        container.innerHTML = `<div class="empty-state">No diagnosis yet. Remediation is only proposed after a verified root cause.</div>`;
        setBadge("POLICY GATED");
        return;
    }
    if (phase === "INSUFFICIENT_EVIDENCE" || phase === "ESCALATED" || phase === "FAILED") {
        const why = inv.escalation_reason || report.root_cause_decision.description;
        const missing = (inv.missing_information || []).map(m => `<li>${esc(m)}</li>`).join("");
        container.innerHTML = `<div style="border:1px solid var(--warning); padding:12px; border-radius:4px;">
            <div class="mono" style="font-weight:700; color:var(--warning);">${esc(phase)}: HANDED TO A HUMAN</div>
            <div style="font-size:12px; margin-top:6px;">${esc(why)}</div>
            ${missing ? `<div style="font-size:12px; margin-top:6px;"><strong>Missing information:</strong><ul>${missing}</ul></div>` : ""}</div>`;
        setBadge("ESCALATED", "var(--warning)");
        return;
    }
    const p = report.recommended_proposal;
    if (!p) {
        container.innerHTML = `<div class="empty-state">No catalogue playbook fits this diagnosis; escalated.</div>`;
        setBadge("NO PLAYBOOK", "var(--warning)");
        return;
    }
    const resolved = phase === "RESOLVED";
    const awaiting = phase === "AWAITING_APPROVAL" && inv.approval;
    container.innerHTML = `
        <div><strong>PROPOSED ACTION:</strong> <code class="mono">${esc(p.action_type)}</code> on <code class="mono">${esc(p.target_service)}</code></div>
        <div style="color:var(--text-dim); margin-top:4px;">${esc(p.rationale)}</div>
        <table class="policy-table"><tbody>
            <tr><td>Parameters</td><td class="mono">${esc(JSON.stringify(p.parameters || {}))}</td></tr>
            <tr><td>Risk level</td><td class="mono">${esc(p.risk_level)}</td></tr>
            <tr><td>Required permission</td><td class="mono">${esc(p.authorization_mode === "PRE_AUTHORIZED_AUTO" ? "CONTROLLED_EXECUTION (pre-authorized)" : "APPROVAL_REQUIRED")}</td></tr>
            <tr><td>Investigation phase</td><td class="mono">${esc(phase)}</td></tr>
            ${inv.approval ? `<tr><td>Approval binds action hash</td><td class="mono" style="font-size:10px;">${esc(inv.approval.action_hash)}</td></tr>` : ""}
        </tbody></table>
        <div style="margin-top:12px;">
            ${resolved ? `<button class="btn btn-secondary" disabled>REMEDIATION APPLIED AND VERIFIED</button>`
              : awaiting ? `<button id="btn-open-remediation-modal" class="btn btn-amber">REVIEW AND APPROVE</button>`
              : `<button class="btn btn-secondary" disabled>${esc(phase)}</button>`}
        </div>`;
    setBadge(resolved ? "RESOLVED" : (awaiting ? "AWAITING APPROVAL" : phase), resolved ? "var(--verified)" : "var(--accent)");
    if (!awaiting) return;
    pendingRemediationProposal = {incident_id: currentIncident.incident_id, approval_id: inv.approval.approval_id,
                                  action_hash: inv.approval.action_hash, approver: "console-operator"};
    document.getElementById("btn-open-remediation-modal").addEventListener("click", () => {
        const body = document.getElementById("modal-body-content");
        if (body) body.innerHTML = `
            <p><strong>Action:</strong> <code class="mono">${esc(p.action_type)}</code> on <code class="mono">${esc(p.target_service)}</code></p>
            <p><strong>Parameters:</strong> <code class="mono">${esc(JSON.stringify(p.parameters || {}))}</code></p>
            <p><strong>Risk:</strong> ${esc(p.risk_level)}</p>
            <p><strong>Rationale:</strong> ${esc(p.rationale)}</p>
            <p style="font-size:11px;">Approving authorizes exactly this action once. The server re-checks the hash before executing and then verifies recovery from telemetry; failure triggers rollback/escalation.</p>`;
        document.getElementById("remediation-modal")?.classList.remove("hidden");
    });
}

// 17. Execute Confirmed Remediation
async function executeConfirmedRemediation() {
    const modal = document.getElementById("remediation-modal");
    if (modal) modal.classList.add("hidden");
    const container = document.getElementById("remediation-content");
    const outcomePanel = document.getElementById("outcome-verification-panel");
    if (container) {
        container.innerHTML = "<div class=\"empty-state\">Executing bounded remediation &amp; generating verification test traffic...</div>";
    }

    try {
        const resp = await rcaiFetch(`${API_BASE}/api/remediate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(pendingRemediationProposal)
        });
        const data = await resp.json();

        if (data.status === "SUCCESS") {
            currentOutcome = data.outcome;
            renderOutcome(data.outcome);
            updateStepper("RESOLVED");
            const stPill = document.getElementById("incident-status-pill");
            if (stPill) {
                stPill.innerText = "STATE: RESOLVED";
                stPill.style.color = "var(--verified)";
            }
            renderRemediation(currentReport, data.outcome);
            await loadTopology(null);
        } else {
            if (outcomePanel) outcomePanel.classList.add("hidden");
            const stPill = document.getElementById("incident-status-pill");
            if (stPill) {
                stPill.innerText = "STATE: ESCALATED / BLOCKED";
                stPill.style.color = "var(--critical)";
            }

            if (container) {
                container.innerHTML = `
                    <div style="border: 1px solid var(--critical); background: rgba(229, 72, 77, 0.08); padding: 12px; border-radius: 4px;">
                        <div style="color: var(--critical); font-weight: 700; font-family: var(--font-mono); font-size: 12px; margin-bottom: 6px;">
                            ${esc(data.incident_status || data.policy_code || "BLOCKED")}
                        </div>
                        <div style="color: var(--text); font-size: 12px; margin-bottom: 6px;">
                            <strong>Reason:</strong> ${esc(data.escalation_reason || data.error || "rejected by policy")}
                        </div>
                        <div style="color: var(--text-dim); font-size: 11px;">
                            ${data.incident_status === "ROLLED_BACK" ? "The action ran but telemetry did not recover; compensating reversal attempted and the incident escalated." : "No remediation was executed."}
                        </div>
                    </div>
                `;
            }
        }
    } catch (err) {
        if (outcomePanel) outcomePanel.classList.add("hidden");
        if (container) {
            container.innerHTML = `
                <div style="border: 1px solid var(--critical); padding: 12px; border-radius: 4px;">
                    <div style="color: var(--critical); font-weight: 700;">Remediation Network Failure</div>
                    <div style="color: var(--text); font-size: 12px; margin-top: 4px;">${err}</div>
                </div>
            `;
        }
    }
}

// 18. Render Outcome Verification
function renderOutcome(outcome) {
    const panel = document.getElementById("outcome-verification-panel");
    if (!panel) return;
    if (!outcome) {
        panel.classList.add("hidden");
        panel.innerHTML = "";
        return;
    }
    panel.classList.remove("hidden");

    const pre = outcome.pre_metrics || {};
    const post = outcome.post_metrics || {};
    const targetMode = (outcome.target_mode || (currentIncident ? currentIncident.target_mode : "SIMULATED") || "SIMULATED").toUpperCase();

    let modeNotice = "";
    if (targetMode === "SIMULATED") {
        modeNotice = `<div class="mode-banner mode-banner-simulated" style="margin-bottom:12px;">⚠ SIMULATED MODE: Outcome verified against in-memory surrogate. No live host process was restarted or verified.</div>`;
    } else if (targetMode === "LIVE") {
        modeNotice = `<div class="mode-banner mode-banner-live" style="margin-bottom:12px;">● LIVE MODE: Outcome verified against live running HTTP socket endpoints.</div>`;
    }

    panel.innerHTML = `
        ${modeNotice}
        <div class="outcome-title">POST-ACTION EMPIRICAL OUTCOME VERIFICATION: ${outcome.status || "VERIFIED"} [${targetMode}]</div>
        <p style="color:var(--text-dim); margin-bottom:10px;">${outcome.verification_summary || ""}</p>

        <table class="inst-table">
            <thead>
                <tr>
                    <th>METRIC</th>
                    <th>PRE-REMEDIATION</th>
                    <th>POST-REMEDIATION</th>
                    <th>VERIFICATION RESULT</th>
                </tr>
            </thead>
            <tbody>
                <tr>
                    <td>Traffic Error Rate</td>
                    <td class="mono" style="color:var(--critical)">${((pre.error_rate !== undefined ? pre.error_rate : 1.0)*100).toFixed(1)}%</td>
                    <td class="mono" style="color:var(--verified)">${((post.post_traffic_error_rate !== undefined ? post.post_traffic_error_rate : 0.0)*100).toFixed(1)}%</td>
                    <td><span class="pill mono" style="color:var(--verified)">NORMALIZED</span></td>
                </tr>
                <tr>
                    <td>Active Faults</td>
                    <td class="mono" style="color:var(--critical)">${pre.active_faults !== undefined ? pre.active_faults : 1}</td>
                    <td class="mono" style="color:var(--verified)">${post.active_faults !== undefined ? post.active_faults : 0}</td>
                    <td><span class="pill mono" style="color:var(--verified)">CLEARED</span></td>
                </tr>
                <tr>
                    <td>Service Health Check</td>
                    <td class="mono" style="color:var(--critical)">${pre.is_healthy ? "UP" : "DEGRADED"}</td>
                    <td class="mono" style="color:var(--verified)">${post.is_healthy ? "UP" : "DEGRADED"}</td>
                    <td><span class="pill mono" style="color:var(--verified)">HEALTHY</span></td>
                </tr>
            </tbody>
        </table>
    `;
}

// 17. Incidents Repository Tab
async function loadIncidentsList() {
    const tbody = document.getElementById("incidents-table-body");
    try {
        const resp = await rcaiFetch(`${API_BASE}/api/incidents`);
        const incidents = await resp.json();
        allIncidents = incidents;

        tbody.innerHTML = incidents.map(inc => `
            <tr>
                <td class="mono">${inc.incident_id}</td>
                <td class="mono">${inc.service}</td>
                <td><span class="pill pill-critical mono">${inc.severity}</span></td>
                <td>${inc.symptom}</td>
                <td><span class="pill mono">${inc.status}</span></td>
                <td class="mono" style="color:var(--text-faint)">${new Date(inc.detected_at * 1000).toLocaleTimeString()}</td>
                <td>
                    <button class="btn btn-secondary btn-open-inc" data-inc-id="${inc.incident_id}">
                        OPEN IN CONSOLE
                    </button>
                </td>
            </tr>
        `).join("");

        document.querySelectorAll(".btn-open-inc").forEach(btn => {
            btn.addEventListener("click", () => {
                const incId = btn.getAttribute("data-inc-id");
                document.querySelector("[data-tab=\"tab-investigation\"]").click();
                loadActiveIncident(incId);
            });
        });
    } catch (err) {
        tbody.innerHTML = `<tr><td colspan="7" class="empty-state">Failed to load incidents: ${err}</td></tr>`;
    }
}

// 18. Evidence Explorer Tab
function renderEvidenceExplorer(serviceFilter = null) {
    const container = document.getElementById("evidence-cards-container");
    const sourceFilter = document.getElementById("evidence-source-filter").value;
    let list = Object.values(allEvidenceStore);

    if (list.length === 0) {
        container.innerHTML = "<div class=\"empty-state\">No evidence records collected yet. Run an investigation to inspect telemetry signatures.</div>";
        return;
    }

    if (sourceFilter !== "ALL") {
        list = list.filter(e => e.source.toUpperCase() === sourceFilter);
    }
    if (serviceFilter) {
        list = list.filter(e => e.summary.toLowerCase().includes(serviceFilter.toLowerCase()));
    }

    container.innerHTML = list.map(ev => `
        <div class="evidence-card" data-ev-id="${ev.evidence_id}">
            <div class="ev-header">
                <span class="pill mono">${ev.source.toUpperCase()}</span>
                <span class="badge-mono">${ev.evidence_id}</span>
            </div>
            <div><strong>${ev.summary}</strong></div>
            <div class="mono" style="font-size:11px; color:var(--text-dim)">
                Collector: ${ev.collector} | Reliability: ${(ev.reliability*100).toFixed(0)}%
            </div>
            <div>
                <span style="font-size:10px; color:var(--text-faint)">SHA256 PROVENANCE:</span>
                <div class="ev-hash-box">${ev.provenance ? ev.provenance.hash_signature : "N/A"}</div>
                <div class="mono" style="font-size:10px; color:var(${ev.integrity_verified ? "--verified" : "--critical"})">${ev.integrity_verified === undefined ? "integrity: not checked" : (ev.integrity_verified ? "integrity: hash recomputed and matches" : "integrity: HASH MISMATCH")}</div>
            </div>
            <div style="margin-top:6px;">
                <button class="btn btn-secondary btn-inspect-ev" data-ev-id="${ev.evidence_id}">INSPECT TELEMETRY PAYLOAD</button>
            </div>
        </div>
    `).join("");

    document.querySelectorAll(".btn-inspect-ev").forEach(btn => {
        btn.addEventListener("click", () => {
            const evId = btn.getAttribute("data-ev-id");
            const ev = allEvidenceStore[evId];
            if (ev) {
                document.getElementById("ev-modal-title").innerText = `EVIDENCE: ${ev.evidence_id} (${ev.source.toUpperCase()})`;
                document.getElementById("ev-modal-body").innerHTML = `
                    <p><strong>Query:</strong> <code class="mono">${ev.provenance ? ev.provenance.query : "system"}</code></p>
                    <p><strong>Collector:</strong> <code class="mono">${ev.collector}</code></p>
                    <p><strong>SHA256 Hash:</strong> <code class="mono" style="color:var(--accent)">${ev.provenance ? ev.provenance.hash_signature : "N/A"}</code></p>
                    <p><strong>Integrity:</strong> ${ev.integrity_verified ? "verified (server recomputed the canonical hash)" : "not verified"}. This proves the record is unchanged since collection, not that the source was correct.</p>
                    <div style="margin-top:10px;"><strong>Raw Telemetry Payload:</strong></div>
                    <pre style="background:var(--bg); border:1px solid var(--line); padding:10px; font-family:var(--font-mono); font-size:11px; max-height:260px; overflow:auto; color:var(--text); margin-top:4px;">${JSON.stringify(ev.data, null, 2)}</pre>
                `;
                document.getElementById("evidence-modal").classList.remove("hidden");
            }
        });
    });
}

// 19. Scientific Benchmarks & Ablations Tab
let lastValidBenchmarkData = null;

// Evaluation dashboard: renders only what /api/v1/evaluations returns (recorded runs). No run = NOT EVALUATED.
let selectedEvalRun = null;
const pct = v => (v === null || v === undefined) ? "n/a" : `${(v * 100).toFixed(1)}%`;
const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

async function loadBenchmarks() {
    const tbody = document.getElementById("eval-runs-tbody");
    try {
        const resp = await rcaiFetch(`${API_BASE}/api/v1/evaluations`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const body = await resp.json();
        const runs = body.data || [];
        setEvalBanner(body.meta && body.meta.running ? "An evaluation is running; results appear here when it completes." : null, "accent");
        if (!runs.length) {
            tbody.innerHTML = `<tr><td colspan="8" class="empty-state">NOT EVALUATED: no evaluation run is recorded on this instance. Use RUN EVALUATION or scripts/run_eval.py --db.</td></tr>`;
            return;
        }
        tbody.innerHTML = runs.map(r => {
            const m = (r.summary && r.summary.metrics) || {};
            const meta = r.config || {};
            return `<tr class="clickable" data-run="${esc(r.run_id)}">
                <td class="mono">${esc(r.run_id)}</td><td>${esc(r.status)}${r.status === "NOT_EVALUATED" ? ": " + esc((r.summary || {}).reason) : ""}</td>
                <td>${esc((meta.model || {}).backend)} ${esc((meta.model || {}).name || "")}</td>
                <td>${m.scenarios ?? "-"}</td><td>${pct(m.acceptable_outcome_rate)}</td><td>${pct(m.diagnosis_accuracy)}</td>
                <td>${pct(m.tool_success_rate)}</td><td class="mono">${esc(((meta.git || {}).commit || "").slice(0, 8))}${(meta.git || {}).dirty ? "*" : ""}</td></tr>`;
        }).join("");
        tbody.querySelectorAll("tr[data-run]").forEach(tr => tr.addEventListener("click", () => loadEvalRun(tr.dataset.run)));
        const latest = runs.find(r => r.status === "COMPLETED");
        if (latest) loadEvalRun(selectedEvalRun || latest.run_id);
    } catch (err) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-state">Could not load evaluation runs (${esc(err.message)}). Backend unreachable?</td></tr>`;
    }
}

async function loadEvalRun(runId) {
    selectedEvalRun = runId;
    const resp = await rcaiFetch(`${API_BASE}/api/v1/evaluations/${encodeURIComponent(runId)}`);
    if (!resp.ok) return;
    const run = (await resp.json()).data;
    const m = (run.summary && run.summary.metrics) || null;
    document.getElementById("eval-kpi-run").innerText = run.status;
    document.getElementById("eval-kpi-when").innerText = run.finished_at ? new Date(run.finished_at * 1000).toLocaleString() : "in progress";
    if (!m) return;
    document.getElementById("eval-kpi-acceptable").innerText = pct(m.acceptable_outcome_rate);
    document.getElementById("eval-kpi-scenarios").innerText = `${m.scenarios} scenarios, ${m.failed_scenarios.length} not acceptable`;
    document.getElementById("eval-kpi-accuracy").innerText = pct(m.diagnosis_accuracy);
    document.getElementById("eval-kpi-unauth").innerText = pct(m.unauthorized_invocation_rate);
    document.getElementById("eval-partition-tbody").innerHTML = Object.entries(m.by_partition).map(([k, p]) =>
        `<tr><td>${esc(k)}</td><td>${p.scenarios}</td><td>${pct(p.acceptable_rate)}</td><td>${pct(p.diagnosis_accuracy)}</td></tr>`).join("");
    const rows = [["diagnosis precision", pct(m.diagnosis_precision)], ["misdiagnosis rate", pct(m.misdiagnosis_rate)],
        ["false positive rate (should abstain)", pct(m.false_positive_rate)], ["false negative rate (needless abstain)", pct(m.false_negative_rate)],
        ["evidence sufficiency", pct(m.evidence_sufficiency)], ["tool selection efficiency", pct(m.tool_selection_efficiency)],
        ["tool executions", m.tool_executions], ["tool success rate", pct(m.tool_success_rate)], ["retry rate", pct(m.retry_rate)],
        ["retry recovery rate", pct(m.retry_recovery_rate)], ["timeout rate", pct(m.timeout_rate)],
        ["reliability partition recovery", pct(m.reliability_recovery_rate)], ["completion rate", pct(m.investigation_completion_rate)],
        ["human escalation rate", pct(m.human_escalation_rate)], ["remediation success rate", pct(m.remediation_success_rate)],
        ["mean / p95 latency", `${m.mean_latency_ms} / ${m.p95_latency_ms} ms`], ["estimated LLM tokens", m.est_tokens_total]];
    document.getElementById("eval-metrics-tbody").innerHTML = rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("");
    const results = [...run.results].sort((a, b) => (a.acceptable === b.acceptable) ? 0 : (a.acceptable ? 1 : -1));
    const tb = document.getElementById("eval-results-tbody");
    tb.innerHTML = results.map((r, i) => {
        const d = r.diagnosis || {};
        const e = r.expected || {};
        return `<tr class="clickable" data-i="${i}"><td class="mono">${esc(r.scenario_id)}</td><td>${esc(r.partition)}</td><td>${esc(r.outcome)}</td>
            <td style="color:var(${r.acceptable ? "--verified" : "--critical"})">${r.acceptable ? "acceptable" : "NOT acceptable"}</td>
            <td>${d.category ? esc(d.category + "@" + d.service + " " + (d.confidence ?? "")) : "-"}</td>
            <td>${e.root_cause_category ? esc(e.root_cause_category + "@" + e.root_cause_service) : esc((e.acceptable_outcomes || []).join("/"))}</td>
            <td>${r.tool_calls ?? "-"}</td><td>${r.latency_ms ?? "-"} ms</td></tr>`;
    }).join("");
    const detail = document.getElementById("eval-record-detail");
    tb.querySelectorAll("tr[data-i]").forEach(tr => tr.addEventListener("click", () => {
        detail.classList.remove("hidden");
        detail.textContent = JSON.stringify(results[+tr.dataset.i], null, 2);
    }));
}

function setEvalBanner(text, tone) {
    const banner = document.getElementById("bench-notification-banner");
    if (!banner) return;
    if (!text) { banner.className = "hidden"; return; }
    banner.className = "";
    banner.style.border = `1px solid var(--${tone})`;
    banner.style.color = `var(--${tone})`;
    banner.textContent = text;
}

function setupBenchmarkHandlers() {
    const btn = document.getElementById("btn-run-benchmarks");
    if (!btn) return;
    btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
            const backend = document.getElementById("eval-backend").value;
            const resp = await rcaiFetch(`${API_BASE}/api/v1/evaluations`, {method: "POST", headers: authHeaders(), body: JSON.stringify({backend})});
            const body = await resp.json();
            if (!resp.ok) throw new Error((body.error && body.error.message) || `HTTP ${resp.status}`);
            setEvalBanner("Evaluation started. It runs in the background; this table refreshes every 10 s.", "accent");
            const timer = setInterval(async () => { await loadBenchmarks(); }, 10000);
            setTimeout(() => clearInterval(timer), 30 * 60 * 1000);
        } catch (err) {
            setEvalBanner(`Could not start evaluation: ${err.message}`, "critical");
        } finally {
            btn.disabled = false;
        }
    });
}

function authHeaders() {
    const h = {"Content-Type": "application/json"};
    const key = localStorage.getItem("rcai_api_key");
    if (key) h["X-API-Key"] = key;
    return h;
}

// 0. Theme Switcher Controller
const themes = ["terminal", "dark", "light"];
let currentThemeIndex = 0;

function setupThemeSwitcher() {
    const savedTheme = localStorage.getItem("rcai_theme") || "terminal";
    document.documentElement.setAttribute("data-theme", savedTheme);
    currentThemeIndex = themes.indexOf(savedTheme) !== -1 ? themes.indexOf(savedTheme) : 0;
    updateThemeButtonText();

    const btn = document.getElementById("theme-toggle-btn");
    if (btn) {
        btn.addEventListener("click", () => {
            currentThemeIndex = (currentThemeIndex + 1) % themes.length;
            const newTheme = themes[currentThemeIndex];
            document.documentElement.setAttribute("data-theme", newTheme);
            localStorage.setItem("rcai_theme", newTheme);
            updateThemeButtonText();
        });
    }
}

function updateThemeButtonText() {
    const btn = document.getElementById("theme-toggle-btn");
    if (!btn) return;
    const themeName = themes[currentThemeIndex].toUpperCase();
    btn.innerText = `THEME: ${themeName}`;
}
