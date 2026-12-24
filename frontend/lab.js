// Practice lab: pick a fault, watch RCAI find the cause, approve the fix. A case is rebuilt from its stored events, never from guesses.
(() => {
    const {FAULTS, AREAS, CAUSES, TOOLS, ACTIONS, OUTCOMES, STATUS} = window.RCAI_words;
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    const pct = (v) => v === null || v === undefined ? "Not measured" : `${Math.round(v * 1000) / 10}%`;
    const say = (id) => { const t = String(id || "").replace(/[-_]+/g, " ").trim(); return t.charAt(0).toUpperCase() + t.slice(1); };
    const time = (ts) => new Date(ts * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
    const calm = matchMedia("(prefers-reduced-motion: reduce)");
    const ENDED = ["RESOLVED", "INSUFFICIENT_EVIDENCE", "ESCALATED", "REJECTED", "ROLLED_BACK", "FAILED"];

    let faults = [], cases = [], area = "all", show = "all", turn = 0, S = null, busy = false;

    async function api(path, body) {
        const r = await rcaiFetch(`${API_BASE}${path}`, {headers: authHeaders(), ...(body ? {method: "POST", body: JSON.stringify(body)} : {})});
        const j = await r.json().catch(() => ({}));
        if (r.status === 401) throw new Error("This RCAI is locked with an API key.");
        if (!r.ok) throw new Error((j.error && j.error.message) || j.detail || `RCAI answered with error ${r.status}.`);
        return path.startsWith("/api/v1/") ? j.data : j;
    }

    // Replaces a region only when its content changed, and keeps opened details and the keyboard position.
    function put(id, html) {
        const el = $(id);
        if (el.shown === html) return;
        const at = el.contains(document.activeElement) && document.activeElement.closest("[data-k]");
        const open = [...el.querySelectorAll("details[data-k][open]")].map(d => d.dataset.k);
        const find = (k) => el.querySelector(`[data-k="${CSS.escape(k)}"]`);
        el.shown = html;
        el.innerHTML = html;
        el.hidden = !html;
        open.forEach(k => { if (find(k)) find(k).open = true; });
        const back = at && find(at.dataset.k);
        if (back) (back.querySelector("summary") || back).focus();
    }

    function note(text, bad) {
        $("lab-note").className = bad ? "bad" : "";
        $("lab-note").textContent = text || "";
    }

    // ---- picking a fault ----
    const areaOf = (id) => Object.keys(AREAS).find(a => AREAS[a].match.test(id)) || "other";
    const faultOf = (inc) => inc && faults.find(f => f.symptom === inc.symptom && f.service === inc.service);
    const titleOf = (f) => (FAULTS[f.scenario_id] || [f.name])[0];

    function drawPicker() {
        const want = $("lab-find").value.trim().toLowerCase();
        const found = faults.filter(f => (area === "all" || areaOf(f.scenario_id) === area)
            && `${titleOf(f)} ${(FAULTS[f.scenario_id] || [])[1]} ${f.name} ${f.service}`.toLowerCase().includes(want));
        put("lab-areas", [["all", "All"], ...Object.entries(AREAS).map(([k, a]) => [k, a.name])].map(([k, name]) =>
            `<button type="button" class="chip" data-k="area-${k}" data-area="${k}" aria-pressed="${area === k}">${e(name)}</button>`).join(""));
        put("lab-faults", found.map(f => `<li><button type="button" class="fault" data-k="${e(f.scenario_id)}" data-fault="${e(f.scenario_id)}">
            <span class="fault-area">${e((AREAS[areaOf(f.scenario_id)] || {name: "Other"}).name)}</span>
            <strong>${e(titleOf(f))}</strong><span>${e((FAULTS[f.scenario_id] || [0, f.symptom])[1])}</span>
            <b>Break it<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg></b></button></li>`).join("")
            || `<li class="lab-empty"><p>No fault matches your search.</p><button type="button" class="s-btn" data-do="clear">Show all faults</button></li>`);
        $("lab-count").textContent = `${found.length} of ${faults.length} faults`;
    }

    // ---- one case, rebuilt from events ----
    const fresh = (inc) => ({inc, phase: "RECEIVED", guesses: [], checks: [], log: [], seq: 0, live: false, detail: null});

    function apply(s, ev) {
        const p = ev.payload || {};
        s.seq = Math.max(s.seq, ev.seq || 0);
        s.log.push(ev);
        const last = s.checks[s.checks.length - 1];
        if (ev.type === "PHASE_CHANGED") s.phase = p.to;
        if (ev.type === "HYPOTHESES_GENERATED") s.guesses = (p.hypotheses || []).map(h => ({id: h.id, cause: h.category, score: h.confidence, status: "OPEN", why: []}));
        if (ev.type === "TOOL_SELECTED") s.checks.push({tool: p.tool, args: p.arguments, reason: p.reason, found: 0, facts: []});
        if (ev.type === "TOOL_EXECUTED" && last) Object.assign(last, {done: true, status: p.status, error: p.error_class, retries: p.retry_count, instead: p.fallback_for, ms: p.duration_ms});
        if (ev.type === "EVIDENCE_RECORDED" && last) last.found++;
        if (ev.type === "HYPOTHESES_UPDATED") {
            (p.impact || []).forEach(i => {
                const g = s.guesses.find(x => x.id === i.hypothesis_id);
                if (g) Object.assign(g, {score: i.new_confidence, status: i.status});
            });
            (p.assessments || []).forEach(a => {
                const fact = {text: a.rationale, against: a.effect !== "SUPPORT", cause: a.category};
                s.guesses.filter(g => g.cause === a.category).forEach(g => g.why.push(fact));
                if (last) last.facts.push(fact);
            });
        }
    }

    const stepOf = (s) => s.phase === "RESOLVED" ? 5 : ["EXECUTING", "VERIFYING", "ROLLED_BACK"].includes(s.phase) ? 4
        : s.phase === "AWAITING_APPROVAL" || s.phase === "REJECTED" ? 3 : 2;

    function nowText(s) {
        const last = s.checks[s.checks.length - 1], c = s.checks.length;
        if (OUTCOMES[s.phase]) return OUTCOMES[s.phase][1];
        if (s.phase === "EXECUTING") return "Applying the fix…";
        if (s.phase === "VERIFYING") return "Sending test traffic to see if the fix worked…";
        if (s.phase === "DIAGNOSING") return "Weighing the evidence…";
        if (last && !last.done) return `Check ${c}: ${(TOOLS[last.tool] || [say(last.tool)])[0].toLowerCase()}…`;
        if (last) return `Check ${c} done. Choosing the next one…`;
        return s.guesses.length ? "Choosing the first check…" : "Reading the alert…";
    }

    function drawGuesses(s) {
        const box = $("case-guesses"), order = [...s.guesses].sort((a, b) => b.score - a.score);
        if (!order.length) { box.innerHTML = `<li class="quiet">RCAI will list the possible causes here.</li>`; return; }
        const rows = order.map(g => {
            let li = box.querySelector(`[data-g="${CSS.escape(g.id)}"]`);
            if (!li) {
                li = document.createElement("li");
                li.dataset.g = g.id;
                li.innerHTML = `<details><summary><span class="g-name">${e(CAUSES[g.cause] || say(g.cause))}</span><span class="g-score"></span>
                    <span class="g-bar"><i></i></span><span class="g-state"></span></summary><div class="g-why"></div></details>`;
            }
            li.className = g.status === "REJECTED" ? "out" : (g === order[0] && g.score > 0.35 ? "lead" : "");
            li.querySelector("i").style.transform = `scaleX(${Math.max(0, Math.min(1, g.score))})`;
            li.querySelector(".g-score").textContent = `${Math.round(g.score * 100)} / 100`;
            li.querySelector(".g-state").textContent = STATUS[g.status] || say(g.status);
            li.querySelector(".g-why").innerHTML = g.why.length
                ? `<ul>${g.why.map(w => `<li>${w.against ? "Against" : "For"}: ${e(w.text)}</li>`).join("")}</ul>` : "<p>No evidence for or against it yet.</p>";
            return li;
        });
        const same = rows.length === box.children.length && rows.every((r, i) => box.children[i] === r);
        if (same) return;
        const before = new Map(rows.map(r => [r, r.isConnected ? r.offsetTop : null]));
        box.replaceChildren(...rows);
        if (calm.matches) return;
        rows.forEach(r => {  // slide to the new place, so a change of order can be followed
            const from = before.get(r);
            if (from !== null && from !== r.offsetTop) r.animate([{transform: `translateY(${from - r.offsetTop}px)`}, {transform: "none"}], {duration: 300, easing: "ease-out"});
        });
    }

    function drawChecks(s) {
        const box = $("case-checks");
        if (!s.checks.length) { box.innerHTML = `<li class="quiet">Each check appears here with what it showed.</li>`; return; }
        if (box.firstElementChild && !box.firstElementChild.dataset.n) box.innerHTML = "";
        s.checks.forEach((c, i) => {
            let li = box.querySelector(`[data-n="${i}"]`);
            if (!li) { li = document.createElement("li"); li.dataset.n = i; box.append(li); }
            const words = TOOLS[c.tool] || [say(c.tool), say(c.tool)];
            const facts = c.facts.map(f => `<p>${f.against ? "Speaks against" : "Points to"} ${e((CAUSES[f.cause] || say(f.cause)).toLowerCase())}: ${e(f.text)}</p>`).join("");
            const html = `<strong>${e(c.done ? words[1] : `${words[0]}…`)}</strong>
                ${c.error ? `<p class="warn">This check failed (${e(say(c.error).toLowerCase())}). RCAI went on without it.</p>` : ""}
                ${facts || (c.done && !c.error ? `<p>${c.found ? "Nothing here that changes the picture." : "Nothing found."}</p>` : "")}
                ${c.done ? `<details><summary>Why this check?</summary><p>RCAI picks the check that can tell it the most for the least effort.</p>
                    <p class="tech">${e(c.reason)}</p><p class="tech">${e(c.tool)}(${e(JSON.stringify(c.args || {}))}), ${c.found} records, ${e(c.ms)} ms${c.retries ? `, ${c.retries} retries` : ""}${c.instead ? `, used instead of ${e(c.instead)}` : ""}</p></details>` : ""}`;
            if (li.shown !== html) {
                const open = li.querySelector("details[open]");
                li.shown = html;
                li.innerHTML = html;
                if (open && li.querySelector("details")) li.querySelector("details").open = true;
            }
            li.className = c.error ? "failed" : c.done ? "done" : "doing";
        });
    }

    function answerHtml(s) {
        const d = s.detail, inv = d && d.investigation, rep = d && d.report;
        if (s.live || !inv || !(OUTCOMES[s.phase])) return "";
        const dec = rep && rep.root_cause_decision, found = dec && !dec.is_unknown, [title, , tone] = OUTCOMES[s.phase];
        const fault = faultOf(s.inc), broke = fault && areaOf(fault.scenario_id);
        const match = found && broke && AREAS[broke] && AREAS[broke].causes.includes(dec.root_cause_category) && dec.root_cause_service === fault.service;
        const cause = found ? `<h4>What is wrong</h4><p>${e(CAUSES[dec.root_cause_category] || say(dec.root_cause_category))} (${e(say(dec.root_cause_service).toLowerCase())}). ${e(dec.description)}.</p>
            ${broke && AREAS[broke] ? `<p class="quiet">You picked: ${e(titleOf(fault))}. ${match ? "RCAI found the right cause, and it was not told what you picked." : "RCAI blamed something else, so this answer is wrong."}</p>` : ""}
            <p class="quiet">Evidence score ${Math.round(dec.confidence * 100)} out of 100, from ${dec.supporting_evidence_ids.length} records. <a href="#lab/proof/${e(s.inc.incident_id)}">See the proof</a></p>`
            : `<h4>Why there is no answer</h4><p>${e(inv.escalation_reason || (dec && dec.description) || "The evidence was not enough to name a cause.")}</p>
            ${(inv.missing_information || []).length ? `<p>What was missing:</p><ul>${inv.missing_information.map(m => `<li>${e(m)}</li>`).join("")}</ul>` : ""}`;
        return `<h3 class="${tone}">${e(title)}</h3>${cause}${fixHtml(s, inv, rep, found)}${resultHtml(d.outcome)}
            ${s.phase === "AWAITING_APPROVAL" ? "" : `<div class="s-row"><button type="button" class="s-btn main" data-k="new" data-do="new">Try another fault</button>
            <button type="button" class="s-btn" data-k="again" data-do="again">Run this one again</button></div>`}`;
    }

    function fixHtml(s, inv, rep, found) {
        const p = rep && rep.recommended_proposal;
        if (!p) return found ? `<h4>The fix</h4><p>RCAI has no safe fix for this. A person has to take over.</p>` : "";
        const act = ACTIONS[p.action_type] || [say(p.action_type), p.rationale], real = (s.inc.target_mode || "SIMULATED") !== "SIMULATED";
        const wait = s.phase === "AWAITING_APPROVAL" && inv.approval, gone = wait && faultOf(s.inc) && !s.detail.fault_active;
        return `<h4>${wait ? "The fix RCAI suggests" : "The fix"}</h4><p><strong>${e(act[0])}</strong> (${e(say(p.target_service).toLowerCase())}). ${e(act[1])}</p>
            <p class="quiet">Risk: ${e(String(p.risk_level).toLowerCase())}. ${real ? "This changes a running service." : "This runs in the pretend shop only."}</p>
            ${!wait && inv.escalation_reason ? `<p>${e(inv.escalation_reason)}</p>` : ""}
            <details data-k="fix"><summary>Technical details</summary><p class="tech">${e(p.action_type)}(${e(JSON.stringify(p.parameters || {}))})</p><p>${e(p.rationale)}</p>
            ${inv.approval ? `<p>Your approval covers exactly this action, once. RCAI checks this fingerprint before it runs:</p><p class="tech">${e(inv.approval.action_hash)}</p>` : ""}</details>
            ${gone ? `<p class="warn">This practice fault is gone, because you started another one or RCAI was restarted. Running the fix now would prove nothing.</p>
            <div class="s-row"><button type="button" class="s-btn main" data-k="again" data-do="again">Run this one again</button></div>`
            : wait ? `<div class="s-row"><button type="button" class="s-btn main" data-k="yes" data-do="yes">Approve and run the fix</button>
            <button type="button" class="s-btn" data-k="no" data-do="no">Don't run it</button></div>` : ""}`;
    }

    function resultHtml(o) {
        if (!o) return "";
        const a = o.pre_metrics || {}, b = o.post_metrics || {}, up = (m) => m.is_healthy === undefined ? "Not measured" : m.is_healthy ? "Working" : "Not working";
        const row = (n, x, y) => `<tr><th scope="row">${n}</th><td>${e(x)}</td><td>${e(y)}</td></tr>`;
        return `<h4>Did it work?</h4><div class="s-scroll"><table><thead><tr><th>Measured</th><th>Before</th><th>After</th></tr></thead><tbody>
            ${row("Service", up(a), up(b))}${row("Requests that failed", pct(a.error_rate), pct(b.post_traffic_error_rate))}
            ${row("Active faults", a.active_faults ?? "Not measured", b.active_faults ?? "Not measured")}</tbody></table></div>
            <p class="quiet">RCAI sent new test traffic after the fix to measure this.</p>`;
    }

    function drawCase() {
        const s = S, fault = faultOf(s.inc), at = stepOf(s), budget = s.detail && s.detail.investigation && s.detail.investigation.budget;
        put("case-head", `<h3>${e(fault ? titleOf(fault) : s.inc.symptom)}</h3><p class="quiet">${fault ? `The alert says: ${e(s.inc.symptom)}. ` : ""}Started ${e(time(s.inc.detected_at))}.</p>`);
        put("case-steps", ["Break it", "Find the cause", "Approve the fix", "Check it worked"].map((t, i) =>
            `<li class="${i + 1 < at ? "done" : ""}" ${i + 1 === at ? 'aria-current="step"' : ""}>${t}</li>`).join(""));
        const idle = !s.detail || !s.detail.investigation;
        $("case-now").textContent = idle && !s.live ? "RCAI has not looked at this one yet." : nowText(s);
        $("case-now").classList.toggle("live", s.live);
        $("case-bar").classList.toggle("unseen", !s.live && !idle && !!OUTCOMES[s.phase]);  // the answer below says it; screen readers still hear it
        put("case-answer", idle && !s.live ? `<button type="button" class="s-btn main" data-k="start" data-do="start">Find the cause</button>` : answerHtml(s));
        drawGuesses(s);
        drawChecks(s);
        put("case-log", s.log.map(x => `<li><time>${new Date(x.ts * 1000).toLocaleTimeString()}</time> ${e(x.type)} <span>${e(JSON.stringify(x.payload).slice(0, 220))}</span></li>`).join("") || "<li>No events yet.</li>");
        $("case-budget").textContent = budget ? `RCAI used ${budget.tool_calls_used} of ${budget.tool_calls_max} allowed checks and ${budget.time_seconds_used} seconds.` : "RCAI has a limit on how many checks it may run.";
    }

    async function drawMap(service) {
        const mine = turn, {nodes} = await api("/api/topology");
        if (mine !== turn) return;
        put("case-map", nodes.map(n => `<li class="${n.has_fault || n.id === service ? "bad" : ""}"><strong>${e(n.name)}</strong>
            <span>${n.has_fault || n.id === service ? "Has the problem" : "No known problem"}${n.mode && n.mode !== "SIMULATED" ? ` (${e(n.mode.toLowerCase())})` : ""}</span>
            ${n.depends_on.length ? `<span>Needs: ${n.depends_on.map(d => e(say(d).toLowerCase())).join(", ")}</span>` : ""}</li>`).join(""));
    }

    // The backend finishes in under a second, so real events are queued and shown at reading speed.
    const PAUSE = {TOOL_SELECTED: 700, TOOL_EXECUTED: 350, HYPOTHESES_GENERATED: 700, HYPOTHESES_UPDATED: 800, PHASE_CHANGED: 250};
    const wait = (ms) => new Promise(r => setTimeout(r, ms));

    async function follow(invId, mine) {
        const s = S, queue = [];
        let ended = false, lost = false;
        s.live = true;
        drawCase();
        const src = new EventSource(`${API_BASE}/api/v1/investigations/${encodeURIComponent(invId)}/stream?after_seq=${s.seq}`);
        ["INVESTIGATION_CREATED", "INCIDENT_VALIDATED", "RESUMED", "DIAGNOSIS", "EVIDENCE_RECORDED", "REMEDIATION_PROPOSED", "APPROVAL_REQUESTED", "APPROVAL_DECIDED",
            "APPROVAL_USED", "REMEDIATION_EXECUTED", "VERIFICATION_RESULT", ...Object.keys(PAUSE)].forEach(t => src.addEventListener(t, m => queue.push(JSON.parse(m.data))));
        src.addEventListener("END", () => { ended = true; src.close(); });
        src.onerror = () => { if (!ended) { ended = lost = true; src.close(); } };
        while (mine === turn && (queue.length || !ended)) {
            const ev = queue.shift();
            if (!ev) { await wait(60); continue; }
            apply(s, ev);
            if (ev.type !== "EVIDENCE_RECORDED") drawCase();
            if (PAUSE[ev.type] && !calm.matches && !document.hidden) await wait(PAUSE[ev.type]);
        }
        src.close();
        if (mine !== turn) return;
        s.live = false;
        s.detail = await api(`/api/incidents/${encodeURIComponent(s.inc.incident_id)}`);
        if (mine !== turn) return;
        if (s.detail.investigation) s.phase = s.detail.investigation.phase;
        drawCase();
        drawMap(s.phase === "RESOLVED" ? null : s.inc.service).catch(() => {});
        if (lost && !ENDED.includes(s.phase) && s.phase !== "AWAITING_APPROVAL") note("The connection dropped. RCAI keeps working; open this case again from History.", true);
        else $("case-answer").scrollIntoView({block: "nearest", behavior: calm.matches ? "auto" : "smooth"});
    }

    async function openCase(id) {
        const mine = ++turn;
        S = null;
        $("lab-pick").hidden = true;
        $("lab-case").hidden = false;
        ["case-guesses", "case-checks"].forEach(x => { $(x).innerHTML = ""; });
        ["case-head", "case-steps", "case-answer", "case-map", "case-log"].forEach(x => put(x, ""));
        $("case-now").textContent = "Opening…";
        const d = await api(`/api/incidents/${encodeURIComponent(id)}`);
        if (mine !== turn) return;
        S = fresh(d.incident);
        S.detail = d;
        drawMap(d.investigation && d.investigation.phase === "RESOLVED" ? null : d.incident.service).catch(() => {});
        if (!d.investigation) { drawCase(); return; }
        const inv = d.investigation, running = !ENDED.includes(inv.phase) && inv.phase !== "AWAITING_APPROVAL";
        if (id === starting) { starting = null; await follow(inv.investigation_id, mine); return; }
        const past = await api(`/api/v1/investigations/${inv.investigation_id}/events?limit=2000`);
        if (mine !== turn) return;
        past.forEach(ev => apply(S, ev));
        if (running) { await follow(inv.investigation_id, mine); return; }
        S.phase = inv.phase;
        drawCase();
    }

    let starting = null;  // a case started here plays from its first event instead of opening finished

    async function guard(text, fn) {
        if (busy) return;
        busy = true;
        $("lab-page").setAttribute("aria-busy", "true");
        note(text);
        try { await fn(); note(""); } catch (err) { note(err.message, true); }
        busy = false;
        $("lab-page").removeAttribute("aria-busy");
    }

    async function breakIt(faultId) {
        const {incident} = await api(`/api/scenarios/inject/${encodeURIComponent(faultId)}`, {});
        await start(incident.incident_id);
    }

    async function start(id) {
        await api("/api/v1/investigations", {incident_id: id});
        starting = id;
        if (location.hash === `#lab/case/${id}`) openCase(id).catch(err => note(err.message, true));
        else location.hash = `#lab/case/${id}`;
    }

    async function decide(yes) {
        const inv = S.detail.investigation, mine = turn;
        await api(`/api/v1/investigations/${inv.investigation_id}/approval`,
            {approval_id: inv.approval.approval_id, action_hash: inv.approval.action_hash, decision: yes ? "approve" : "reject", approver: "console-operator"});
        put("case-answer", "");
        follow(inv.investigation_id, mine).catch(err => note(err.message, true));
    }

    const doing = {
        clear: () => { area = "all"; $("lab-find").value = ""; drawPicker(); },
        new: () => { location.hash = "#lab"; },
        start: () => guard("Starting…", () => start(S.inc.incident_id)),
        again: () => { const f = faultOf(S.inc); guard("Starting…", () => f ? breakIt(f.scenario_id) : start(S.inc.incident_id)); },
        yes: () => guard("Sending your approval…", () => decide(true)),
        no: () => guard("Saving your answer…", () => decide(false)),
    };

    // ---- history ----
    const GROUPS = {all: ["All", () => true], fixed: ["Fixed", p => p === "RESOLVED"], waiting: ["Waiting for you", p => p === "AWAITING_APPROVAL"],
        open: ["Not fixed", p => p !== "RESOLVED" && p !== "AWAITING_APPROVAL"]};

    function drawHistory() {
        put("hist-filter", Object.entries(GROUPS).map(([k, [name, fits]]) => `<button type="button" class="chip" data-k="show-${k}" data-show="${k}" aria-pressed="${show === k}">${name} (${cases.filter(c => fits(c.status)).length})</button>`).join(""));
        const list = cases.filter(c => GROUPS[show][1](c.status));
        put("hist-list", list.map(c => {
            const f = faultOf(c), [label, , tone] = c.has_investigation ? OUTCOMES[c.status] || ["RCAI is working on it", "", ""] : ["Not investigated", "", ""];
            return `<li><a class="case-link" href="#lab/case/${e(c.incident_id)}"><strong>${e(f ? titleOf(f) : c.symptom)}</strong>
                <span class="${tone}">${e(label)}</span><span>${e(say(c.service))}, ${e(time(c.detected_at))}</span></a></li>`;
        }).join("") || `<li class="lab-empty"><p>${cases.length ? "Nothing in this group." : "Nothing here yet. Break something and it will show up."}</p>${cases.length ? "" : `<a class="s-btn main" href="#lab">Pick a fault</a>`}</li>`);
    }

    const loadCases = async () => { cases = (await api("/api/incidents")).sort((a, b) => b.detected_at - a.detected_at); };

    // ---- routing: #lab, #lab/case/<id>, #lab/history, #lab/proof/<id>, #lab/results ----
    async function route([part, id]) {
        const tab = {history: "history", proof: "proof", results: "results"}[part] || "practice";
        document.querySelectorAll("#lab-tabs a").forEach(a => {
            if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
            $(`lab-${a.dataset.tab}`).hidden = a.dataset.tab !== tab;
        });
        if (!busy) note("");
        try {
            if (!faults.length) faults = await api("/api/scenarios");
            if (tab === "practice" && part === "case") {
                if (!S || S.inc.incident_id !== id || starting === id) await openCase(id);
            } else if (tab === "practice") {
                turn++;
                S = null;
                $("lab-pick").hidden = false;
                $("lab-case").hidden = true;
                drawPicker();
            } else if (tab === "history") {
                await loadCases();
                drawHistory();
            } else if (tab === "proof") {
                await loadCases();
                await RCAI_proof.show(id || (S && S.inc.incident_id), cases);
            } else await RCAI_results.show();
        } catch (err) {
            note(err instanceof TypeError ? "RCAI is not answering. Check that it is running, then reload this page." : err.message, true);
        }
    }

    window.RCAI_lab = {route, api, put, e, pct, say, time, titleOf, faultOf, note};

    document.addEventListener("DOMContentLoaded", () => {
        $("lab-find").addEventListener("input", drawPicker);
        $("lab-page").addEventListener("click", (ev) => {
            const b = ev.target.closest("[data-area],[data-fault],[data-do],[data-show]");
            if (!b) return;
            if (b.dataset.area) { area = b.dataset.area; drawPicker(); }
            if (b.dataset.show) { show = b.dataset.show; drawHistory(); }
            if (b.dataset.fault) guard("Breaking it…", () => breakIt(b.dataset.fault));
            if (b.dataset.do) doing[b.dataset.do]();
        });
        fetch(`${API_BASE}/health`).then(r => r.json()).then(h => {
            const ai = {ollama: "the local AI model Ollama", hosted: "a hosted AI model"}[h.llm_backend];
            $("lab-engine").textContent = `${h.data_source === "simulator" ? "This is a pretend online shop, so nothing real can break." : `RCAI reads data from: ${h.data_source}.`} RCAI decides with ${ai || "built-in rules, not an AI model"}.`;
        }).catch(() => {});
    });
})();
