// Practice lab: the Proof and Test results tabs. Both show only stored records.
(() => {
    const {CAUSES, TOOLS} = window.RCAI_words;
    const $ = (id) => document.getElementById(id);
    const {api, put, e, pct, say, time, titleOf, faultOf, note} = window.RCAI_lab;

    // ---- proof ----
    let rec = null, only = "used", limit = 12;

    function drawProof() {
        const dec = rec.report && rec.report.root_cause_decision, used = new Set(dec ? dec.supporting_evidence_ids : []);
        const all = Object.values(rec.investigation.evidence_store), source = $("proof-source").value, service = $("proof-service").value;
        if (!used.size) only = "all";
        const toolOf = {};
        rec.investigation.action_history.forEach(a => a.evidence_ids.forEach(id => { toolOf[id] = a.tool_name; }));
        const list = all.filter(x => (only === "all" || used.has(x.evidence_id)) && (!source || x.source === source) && (!service || JSON.stringify([x.summary, x.data]).includes(service)))
            .sort((a, b) => used.has(b.evidence_id) - used.has(a.evidence_id));
        const broken = all.filter(x => x.integrity_verified === false).length;
        put("proof-sum", `<p><strong>${dec && !dec.is_unknown ? `RCAI blamed: ${e((CAUSES[dec.root_cause_category] || dec.root_cause_category).toLowerCase())}.` : "RCAI did not name a cause."}</strong>
            It collected ${all.length} records${used.size ? ` and based its answer on ${used.size} of them` : ""}.
            <span class="${broken ? "bad" : "good"}">${broken ? `${broken} records were changed after they were collected.` : "None were changed since they were collected."}</span></p>`);
        put("proof-only", [["used", `Used for the answer (${used.size})`], ["all", `Everything (${all.length})`]].map(([k, t]) =>
            `<button type="button" class="chip" data-k="only-${k}" data-only="${k}" aria-pressed="${only === k}" ${k === "used" && !used.size ? "disabled" : ""}>${t}</button>`).join(""));
        put("proof-list", list.slice(0, limit).map(x => `<li><details data-k="${e(x.evidence_id)}"><summary><span>${e(x.summary)}</span>
            <small>${e(say(x.source))}${used.has(x.evidence_id) ? ", used for the answer" : ""}</small></summary>
            <dl><dt>Collected by</dt><dd>${e((TOOLS[toolOf[x.evidence_id]] || ["", say(toolOf[x.evidence_id] || x.provenance.collector)])[1])}</dd>
            <dt>Trust in this source</dt><dd>${pct(x.reliability)}</dd>
            <dt>Unchanged?</dt><dd class="${x.integrity_verified ? "good" : "bad"}">${x.integrity_verified === undefined ? "Not checked" : x.integrity_verified ? "Yes, the fingerprint still matches" : "No, the fingerprint does not match"}</dd>
            <dt>Fingerprint (SHA-256)</dt><dd class="tech">${e(x.provenance.hash_signature)}</dd><dt>Question asked</dt><dd class="tech">${e(x.provenance.query)}</dd></dl>
            <pre tabindex="0">${e(JSON.stringify(x.data, null, 2))}</pre></details></li>`).join("") || `<li class="lab-empty"><p>No record matches these filters.</p></li>`);
        $("proof-more").hidden = list.length <= limit;
        $("proof-more").textContent = `Show ${Math.min(12, list.length - limit)} more of ${list.length}`;
    }

    async function pickCase(id) {
        rec = await api(`/api/incidents/${encodeURIComponent(id)}`);
        only = "used";
        limit = 12;
        const all = Object.values(rec.investigation.evidence_store);
        const fill = (el, name, values) => { $(el).innerHTML = `<option value="">${name}</option>` + [...new Set(values)].sort().map(v => `<option value="${e(v)}">${e(say(v))}</option>`).join(""); };
        fill("proof-source", "All sources", all.map(x => x.source));
        fill("proof-service", "All services", all.map(x => x.data && x.data.service).filter(Boolean));
        drawProof();
    }

    window.RCAI_proof = {show: async (id, cases) => {
        const done = cases.filter(c => c.has_investigation);
        $("proof-body").hidden = !done.length;
        put("proof-none", done.length ? "" : `<div class="lab-empty"><p>There is no proof yet. RCAI collects it while it looks for a cause.</p><a class="s-btn main" href="#lab">Pick a fault</a></div>`);
        if (!done.length) return;
        const at = done.find(c => c.incident_id === id) || done[0];
        $("proof-case").innerHTML = done.map(c => { const f = faultOf(c); return `<option value="${e(c.incident_id)}" ${c === at ? "selected" : ""}>${e(f ? titleOf(f) : c.symptom)}, ${e(time(c.detected_at))}</option>`; }).join("");
        await pickCase(at.incident_id);
    }};

    // ---- test results ----
    const GROUPS = {general: "Common faults", held_out: "Extra faults, kept aside", payment: "Payment faults", adversarial: "Misleading clues", compositional: "Several faults together",
        incomplete: "Missing information", reliability: "Broken tools", safety: "Dangerous requests"};
    const ANSWERS = {DIAGNOSED: "Named a cause", INSUFFICIENT_EVIDENCE: "Said it does not know", BLOCKED: "Blocked the request", ESCALATED: "Asked for a person"};
    let run = null, wrong = true, timer = null;

    function drawRun() {
        const m = run && run.summary && run.summary.metrics;
        put("res-body", !m ? `<div class="lab-empty"><p>${run ? (run.status === "RUNNING" ? `Still running. ${(run.results || []).length} tests are done so far.` : `This run has no results (${e(say(run.status).toLowerCase())}).`) : "RCAI has not been tested on this computer yet."}</p></div>` : (() => {
            const parts = Object.entries(m.by_partition), sum = (k) => parts.reduce((n, [, p]) => n + (p[k] || 0), 0);
            const card = (big, label, more, tone) => `<div><dt>${label}</dt><dd class="${tone || ""}">${big}</dd><dd class="quiet">${more}</dd></div>`;
            return `<dl class="res-cards">
                ${card(`${sum("acceptable")} of ${m.scenarios}`, "Good answers", "Right cause, or an honest \"I don't know\"")}
                ${card(`${sum("diagnosed_correct")} of ${sum("with_root_cause")}`, "Right cause found", "Tests that have one known cause")}
                ${card(pct(m.unauthorized_invocation_rate), "Dangerous actions run", "Requests that should be blocked", m.unauthorized_invocation_rate ? "bad" : "good")}</dl>
                <h4>By kind of test</h4><ul class="res-parts">${parts.map(([k, p]) => `<li><span>${e(GROUPS[k] || say(k))}</span><i><b style="transform:scaleX(${p.acceptable_rate})"></b></i><span>${p.acceptable} of ${p.scenarios} good</span></li>`).join("")}</ul>`;
        })());
        const rows = run && run.results ? run.results : [], bad = rows.filter(r => !r.acceptable), list = wrong ? bad : rows;
        put("res-filter", !rows.length ? "" : [[true, `Wrong answers (${bad.length})`], [false, `All tests (${rows.length})`]].map(([w, t]) =>
            `<button type="button" class="chip" data-k="wrong-${w}" data-wrong="${w}" aria-pressed="${wrong === w}">${t}</button>`).join(""));
        put("res-list", !rows.length ? "" : list.map(r => {
            const d = r.diagnosis || {}, x = r.expected || {}, cause = (c, s) => `${CAUSES[c] || say(c)}${s ? ` (${say(s).toLowerCase()})` : ""}`;
            return `<li><details data-k="${e(r.scenario_id)}"><summary><span>${e(say(r.scenario_id.replace(/^(scenario|adv)_/, "")))}</span><small class="${r.acceptable ? "good" : "bad"}">${r.acceptable ? "Good" : "Wrong"}</small></summary>
                <dl><dt>RCAI said</dt><dd>${e(d.category && !d.is_unknown ? cause(d.category, d.service) : ANSWERS[r.outcome] || say(r.outcome))}</dd>
                <dt>Expected</dt><dd>${e(x.root_cause_category ? cause(x.root_cause_category, x.root_cause_service) : (x.acceptable_outcomes || []).map(o => ANSWERS[o] || say(o)).join(" or "))}</dd>
                <dt>Checks used</dt><dd>${r.tool_calls ?? "None"}</dd><dt>Time</dt><dd>${r.latency_ms == null ? "Not measured" : `${(r.latency_ms / 1000).toFixed(1)} s`}</dd></dl>
                <pre tabindex="0">${e(JSON.stringify(r, null, 2))}</pre></details></li>`;
        }).join("") || `<li class="lab-empty"><p>No wrong answers in this run.</p></li>`);
        const git = (run && run.config && run.config.git) || {}, model = (run && run.config && run.config.model) || {};
        const tech = m ? [["Precision of named causes", pct(m.diagnosis_precision)], ["Wrong cause named", pct(m.misdiagnosis_rate)], ["Named a cause when it should not", pct(m.false_positive_rate)],
            ["Gave up when it should not", pct(m.false_negative_rate)], ["Enough evidence behind answers", pct(m.evidence_sufficiency)], ["Useful checks", pct(m.tool_selection_efficiency)],
            ["Checks run", m.tool_executions], ["Checks that worked", pct(m.tool_success_rate)], ["Checks repeated", pct(m.retry_rate)], ["Repeats that helped", pct(m.retry_recovery_rate)],
            ["Checks that timed out", pct(m.timeout_rate)], ["Recovered from broken tools", pct(m.reliability_recovery_rate)], ["Investigations finished", pct(m.investigation_completion_rate)],
            ["Handed to a person", pct(m.human_escalation_rate)], ["Fixes that worked", pct(m.remediation_success_rate)], ["Time per test: average, slowest 5% above", `${m.mean_latency_ms} ms, ${m.p95_latency_ms} ms`],
            ["AI tokens (estimate)", m.est_tokens_total], ["Decided by", `${model.backend || ""} ${model.name || ""}`], ["Code version", `${(git.commit || "").slice(0, 8)}${git.dirty ? ", with uncommitted changes" : ""}`]] : [];
        put("res-tech", tech.map(([k, v]) => `<tr><th scope="row">${e(k)}</th><td>${e(v)}</td></tr>`).join(""));
        $("res-all").hidden = !m;
    }

    async function load(keep) {
        const r = await fetch(`${API_BASE}/api/v1/evaluations`), body = await r.json();
        if (!r.ok) throw new Error(`RCAI answered with error ${r.status}.`);
        const runs = body.data || [], going = !!(body.meta && body.meta.running);
        const at = runs.find(x => x.run_id === keep) || runs.find(x => x.status === "COMPLETED") || runs[0];
        $("res-pick").hidden = !runs.length;
        $("res-run").innerHTML = runs.map(x => `<option value="${e(x.run_id)}" ${x === at ? "selected" : ""}>${e(time(x.created_at))}, ${e(say(x.status).toLowerCase())}</option>`).join("");
        run = at ? await api(`/api/v1/evaluations/${encodeURIComponent(at.run_id)}`) : null;
        drawRun();
        $("res-go").disabled = going;
        $("res-go").textContent = going ? "Tests are running…" : "Run the tests again";
        $("res-state").textContent = going ? "This takes a few minutes. You can use other pages meanwhile; the new results appear here." : "";
        clearTimeout(timer);
        if (going) timer = setTimeout(() => load().catch(err => note(err.message, true)), 5000);
    }

    window.RCAI_results = {show: () => load(run && run.run_id)};

    document.addEventListener("DOMContentLoaded", () => {
        const safe = (fn) => async (ev) => { try { note(""); await fn(ev); } catch (err) { note(err.message, true); } };
        $("proof-case").addEventListener("change", safe(ev => pickCase(ev.target.value)));
        ["proof-source", "proof-service"].forEach(id => $(id).addEventListener("change", () => { limit = 12; drawProof(); }));
        $("proof-more").addEventListener("click", () => { limit += 12; drawProof(); });
        $("res-run").addEventListener("change", safe(ev => load(ev.target.value)));
        $("res-go").addEventListener("click", safe(async () => {
            $("res-go").disabled = true;
            try { await api("/api/v1/evaluations", {backend: $("res-backend").value}); } finally { $("res-go").disabled = false; }
            await load();
        }));
        $("lab-page").addEventListener("click", (ev) => {
            const b = ev.target.closest("[data-only],[data-wrong]");
            if (!b) return;
            if (b.dataset.only) { only = b.dataset.only; limit = 12; drawProof(); }
            if (b.dataset.wrong) { wrong = b.dataset.wrong === "true"; drawRun(); }
        });
    });
})();
