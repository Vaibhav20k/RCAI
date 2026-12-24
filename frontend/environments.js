// Check your website: Problems and Logs tabs plus the developer tools. Every value shown comes from /api/v1/environments* responses (no client-side estimates).
(() => {
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    let envId = null, envCfg = null;

    async function api(path, opts = {}) {
        const r = await rcaiFetch(`${API_BASE}${path}`, {...opts, headers: {...authHeaders(), ...(opts.headers || {})}});
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error((body.error && JSON.stringify(body.error.message)) || `HTTP ${r.status}`);
        return body.data;
    }

    function banner(text, tone, id = "env-banner") {
        const b = $(id);
        b.hidden = !text;
        b.style.color = `var(--${tone})`;
        b.textContent = text || "";
    }

    // Called by simple.js whenever another website is selected or its data changed.
    async function showEnv(env) {
        const changed = envId !== env.environment_id;
        envId = env.environment_id;
        envCfg = env.config;
        if (changed) {  // nothing from the previous website may stay on screen, above all not its token
            $("con-pick").hidden = true;
            ["env-banner", "log-note", "con-note"].forEach(id => banner("", "accent", id));
            ["env-a-out", "log-detail"].forEach(id => { $(id).hidden = true; $(id).textContent = ""; });
            ["env-report", "env-incidents", "log-rows", "env-health"].forEach(id => { $(id).innerHTML = ""; });
            ["log-f-q", "log-f-sev", "log-f-service", "log-f-trace", "env-a-secret", "con-key", "con-url", "env-a-path", "env-a-service", "env-a-file"].forEach(id => { $(id).value = ""; });
        }
        const c = env.config, st = env.status || {};
        const row = (k, v) => `<tr><td>${e(k)}</td><td>${v}</td></tr>`;
        const stat = (k) => st[k] ? `${st[k].ok ? "OK" : "Failing"} ${e(st[k].status ?? st[k].error ?? st[k].mode ?? "")} (${new Date(st[k].checked_at * 1000).toLocaleTimeString()})` : "Not tested";
        $("env-detail").innerHTML = [
            row("Application / type", `${e(c.app_name)} / ${e(c.env_type)}`), row("Address", e(c.url || "None, so RCAI cannot open the site")),
            row("Technology / platform", `${e(c.technology || "-")} / ${e(c.platform || "-")}`),
            row("Logs from", `${e(c.log_source.type)} ${e(c.log_source.url || "")}`), row("Metrics from", `${e(c.monitoring.type)} ${e(c.monitoring.url || "")}`),
            row("Needs these programs", e((c.monitoring.needs || []).join(", ") || "None chosen")),
            row("Release history", c.change_tracking && c.change_tracking.enabled ? "On" : "Not set up"),
            row("Saved keys", e((env.secrets_configured || []).join(", ") || "None")),
            row("Website test", stat("http")), row("Log tool test", stat("log_source")), row("Metrics tool test", stat("monitoring")),
        ].join("");
        const results = await Promise.allSettled([loadHealth(), loadIncidents(), searchLogs()]);
        const failed = results.find(r => r.status === "rejected");
        if (failed) banner(`Some details could not be loaded: ${failed.reason.message}`, "critical");
    }

    // Only what the metrics tool really answered; a missing number is left out, never guessed.
    function plainMetrics(m) {
        if (m.error) return `could not be read (${m.error})`;
        return [m.error_rate !== undefined && `${Math.round(m.error_rate * 100)}% of requests failed`,
                m.p95_latency_ms !== undefined && `19 of 20 requests took less than ${(m.p95_latency_ms / 1000).toFixed(1)} s`]
            .filter(Boolean).join(", ") || "no request numbers right now";
    }

    async function loadHealth() {
        const id = envId, h = await api(`/api/v1/environments/${id}/health`);
        if (id !== envId) return;
        const rates = (h.log_error_rates_15m || []).map(s => `${e(s.service)}: ${s.errors} of ${s.total} were errors`).join("<br>") || "none received";
        const metrics = h.metrics ? Object.entries(h.metrics).map(([k, v]) => `${e(k)}: ${e(plainMetrics(v))}`).join("<br>") : e(h.metrics_note);
        $("env-health").innerHTML = `<p>Logs in the last 15 minutes: ${rates}</p><p>Metrics: ${metrics}</p>`;
        RCAI_site.probed(id, (h.probes || [])[0]);
    }

    const PHASES = {RESOLVED: "Fixed", INSUFFICIENT_EVIDENCE: "Cause not found", ESCALATED: "Needs a person", REJECTED: "Fix rejected",
                    ROLLED_BACK: "Fix did not work", FAILED: "Investigation failed", AWAITING_APPROVAL: "Waiting for approval"};

    async function loadIncidents() {
        const id = envId, incs = await api(`/api/v1/environments/${id}/incidents`);
        if (id !== envId) return;
        $("env-incidents").innerHTML = incs.map(x => {
            const inv = x.investigations[0];
            return `<div class="s-problem"><div><p>${e(x.incident.symptom)}</p><p class="quiet">${inv ? e(PHASES[inv.phase] || "Investigating") : "Not investigated"}</p></div>
                ${inv ? `<button type="button" class="s-btn" data-report="${e(inv.investigation_id)}">See report</button>` : ""}</div>`;
        }).join("") || `<p class="quiet">No problems found so far.</p>`;
        $("env-incidents").querySelectorAll("[data-report]").forEach(b => b.addEventListener("click", () =>
            showReport(b.dataset.report).catch(err => { $("env-report").textContent = err.message; })));
    }

    async function showReport(invId) {
        const id = envId, r = await api(`/api/v1/investigations/${invId}/report`);
        if (id !== envId) return;
        const list = (items, f) => items && items.length ? `<ul>${items.map(f).join("")}</ul>` : `<div class="empty-state">none</div>`;
        const rem = r.recommended_remediation;
        $("env-report").innerHTML = `${RCAI_site.resultHtml(r)}<details><summary>Full technical report</summary>
            <p><strong>Phase:</strong> ${e(r.phase)} ${r.escalation_reason ? "- " + e(r.escalation_reason) : ""}</p>
            <p><strong>Conclusion (${e(r.conclusion && r.conclusion.status)}):</strong> ${e(r.conclusion && r.conclusion.statement)}</p>
            <h4>Observed facts</h4>${list(r.observed_facts, f => `<li><code>${e(f.tool)}</code>: ${e(f.observation)} ${f.hashes_verified ? "(hashes verified)" : ""}</li>`)}
            <h4>Inferences drawn from them</h4>${list(r.inferences, i => `<li>${e(i.effect)} ${e(i.category)} (${e(i.weight)}): ${e(i.because)}</li>`)}
            <h4>Hypotheses</h4>${list(r.hypotheses, h => `<li>${e(h.category)} on ${e(h.service)}: score ${e(h.confidence)} [${e(h.status)}], ${h.supporting} supporting / ${h.contradicting} contradicting</li>`)}
            <h4>Assumptions, gaps and limitations</h4>${list([...r.assumptions_and_gaps.assumptions, ...r.assumptions_and_gaps.inferred_inputs, ...r.assumptions_and_gaps.missing_information, ...r.assumptions_and_gaps.unresolved_questions], x => `<li>${e(x)}</li>`)}
            <h4>Timeline</h4>${list(r.timeline, t => `<li>${new Date(t.ts * 1000).toLocaleTimeString()} ${e(t.phase)}: ${e(t.reason)}</li>`)}
            <h4>Recommended remediation</h4>${rem ? `<table><tbody>
                ${["problem", "suggested_fix", "catalogue_action", "expected_impact", "potential_side_effects", "risk", "rollback_strategy", "verification_criteria"].map(k => `<tr><td>${k.replace(/_/g, " ")}</td><td>${e(typeof rem[k] === "object" ? JSON.stringify(rem[k]) : rem[k])}</td></tr>`).join("")}
                <tr><td>executable here</td><td>${rem.executable_here ? "yes, after approval" : "no (read-only environment: apply manually)"}</td></tr></tbody></table>` : `<div class="empty-state">no remediation recommended (root cause not established)</div>`}
            <p><strong>Verification:</strong> ${r.verification ? e(r.verification.verification_summary) : "not executed"}</p></details>`;
        $("env-report").scrollIntoView({block: "nearest"});
    }

    async function searchLogs() {
        const id = envId, qs = new URLSearchParams({limit: "100"});
        [["service", "log-f-service"], ["severity", "log-f-sev"], ["q", "log-f-q"], ["trace_id", "log-f-trace"]].forEach(([k, el]) => { if ($(el).value.trim()) qs.set(k, $(el).value.trim()); });
        const r = await rcaiFetch(`${API_BASE}/api/v1/environments/${id}/logs?${qs}`, {headers: authHeaders()});
        const body = await r.json();
        if (!r.ok) throw new Error((body.error && body.error.message) || `HTTP ${r.status}`);
        if (id !== envId) return;
        const rows = body.data || [], svcSel = $("log-f-service"), cur = svcSel.value;
        svcSel.innerHTML = `<option value="">All</option>` + ((body.meta && body.meta.services) || []).map(s => `<option ${s === cur ? "selected" : ""}>${e(s)}</option>`).join("");
        $("log-detail").hidden = true;
        $("log-rows").innerHTML = rows.map((l, i) => `<tr><td>${new Date(l.ts * 1000).toISOString().replace("T", " ").slice(0, 19)}</td>
            <td style="color:var(${["ERROR", "CRITICAL", "FATAL"].includes(l.severity) ? "--critical" : (l.severity.startsWith("WARN") ? "--warning" : "--text-secondary")})">${e(l.severity)}</td>
            <td>${e(l.service)}</td><td><button type="button" class="s-link" data-i="${i}">${e(l.message.slice(0, 160))}</button></td></tr>`).join("")
            || `<tr><td colspan="4">No logs found.</td></tr>`;
        $("log-rows").querySelectorAll("[data-i]").forEach(b => b.addEventListener("click", () => {
            $("log-detail").hidden = false;
            $("log-detail").textContent = JSON.stringify(rows[+b.dataset.i], null, 2);
        }));
    }

    async function createEnv() {
        const out = $("env-check-result"), btn = $("btn-env-create");
        const say = (text, tone) => { out.textContent = text; out.style.color = tone ? `var(--${tone})` : "var(--text-secondary)"; };
        btn.disabled = true;
        say("Checking…");
        try {
            const {id, token, hasUrl} = await registerEnv();
            if (hasUrl) {
                const v = RCAI_site.verdict(await api(`/api/v1/environments/${id}/health-check/run`, {method: "POST", body: "{}"}));
                say(`${v.title}. ${v.text}`, v.tone === "good" ? "verified" : "critical");
                $("env-f-url").value = "";
            } else say("Saved. Send its logs to start finding problems.", "verified");
            await RCAI_site.reload(id);
            if (token) say(`${out.textContent} Token for sending logs, shown only once: ${token}`, "accent");
        } catch (err) { say(err.message, "critical"); } finally { btn.disabled = false; }
    }

    async function registerEnv() {
        const v = (id) => $(id).value.trim();
        const body = {name: v("env-f-name"), app_name: v("env-f-app") || "app", env_type: v("env-f-type"), technology: v("env-f-tech") || null,
                      platform: v("env-f-platform") || null, database_type: v("env-f-db") || null,
                      log_source: {type: v("env-f-logs"), url: v("env-f-logs-url") || null}};
        let local = false;
        if (v("env-f-url") || !body.name) {
            const u = RCAI_site.parseAddress(v("env-f-url")), path = u.pathname + u.search;
            local = RCAI_site.isLocal(u);
            // no health path given: check exactly the page that was pasted
            if (v("env-f-health")) body.url = u.href; else { body.url = u.origin; body.health_path = path; }
            if (local) body.env_type = "local";
            if (!body.name) {
                const at = (c) => (c.url || "").replace(/\/$/, "") + (c.health_path || "/health");
                const envs = await api("/api/v1/environments"), known = body.health_path && envs.find(x => at(x.config) === u.origin + path);
                if (known) return {id: known.environment_id, token: null, hasUrl: true};  // same address: check it again, no duplicate
                body.name = (u.host + (path === "/" ? "" : path)).replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/-+$/, "").slice(0, 56);
                if (envs.some(x => x.config.name === body.name)) body.name += `-${Date.now() % 100000}`;
            }
        }
        if (v("env-f-prom")) body.monitoring = {type: "prometheus", url: v("env-f-prom")};
        body.services = v("env-f-services").split(",").map(x => x.trim()).filter(Boolean);
        if (v("env-f-health")) body.health_path = v("env-f-health").startsWith("/") ? v("env-f-health") : "/" + v("env-f-health");
        if (v("env-f-interval")) body.health_check = {enabled: true, interval_s: Number(v("env-f-interval"))};
        body.dependencies = v("env-f-deps").split("\n").map(l => l.trim()).filter(Boolean).map(l => {
            const i = l.indexOf("=");
            if (i < 1) throw new Error(`dependency line "${l}" must look like name=https://host/path`);
            return {name: l.slice(0, i).trim(), url: l.slice(i + 1).trim()};
        });
        if ($("env-f-private").checked || local) {
            // only the ports the user actually typed are opened, on top of the default 80/443/8080/8443
            const ports = [body.url, body.monitoring && body.monitoring.url, ...body.dependencies.map(d => d.url)]
                .filter(Boolean).map(u => { try { return Number(new URL(u).port); } catch { return 0; } }).filter(Boolean);
            body.network = {allow_private_targets: true, allowed_ports: [...new Set([80, 443, 8080, 8443, ...ports])]};
        }
        const d = await api("/api/v1/environments", {method: "POST", body: JSON.stringify(body)});
        return {id: d.environment.environment_id, token: d.ingest_token, hasUrl: !!body.url};
    }

    function show(obj) {
        $("env-a-out").hidden = false;
        $("env-a-out").textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
        $("env-a-out").scrollIntoView({block: "nearest"});
    }

    // Wraps a button: blocks double clicks and shows errors next to the tool instead of failing silently.
    const action = (id, fn) => async () => {
        const note = id === "btn-env-upload" ? "log-note" : id.startsWith("btn-con-") ? "con-note" : "env-banner";
        $(id).disabled = true;
        banner("Working…", "text-secondary", note);
        try { await fn(); } catch (err) { banner(err.message, "critical", note); } finally { $(id).disabled = false; }
    };

    const post = (path, body) => api(`/api/v1/environments/${envId}${path}`, {method: "POST", body: JSON.stringify(body || {})});

    const put = (id, config) => api(`/api/v1/environments/${id}`, {method: "PUT", body: JSON.stringify(config)});

    // Plain reasons for a failed connection. The tool's own words are added at the end.
    function whyNot(error, u, tool) {
        const why = tool !== "grafana" && /"messageId"/.test(error) ? "That is the Grafana page. Choose Grafana in step 1, or use the address of Prometheus or Loki itself."
            : /no org id/.test(error) ? "This Loki is shared by several teams and wants a team name, which RCAI cannot send from here yet."
            : /HTTP 40[13]|40[13] /.test(error) ? "It asked for an access key, or the key is wrong."
            : /connect|timed? ?out|getaddrinfo/i.test(error) ? `Nothing answered there. Check that the tool is running.${RCAI_site.isLocal(u) ? " An address with localhost only works when RCAI runs on the same computer." : ""}`
            : "Something answered, but it is not this tool. Check the address and the number at its end.";
        return `Not connected. Your earlier address is kept. ${why} (${String(error).slice(0, 120)})`;
    }

    // Unlike a website, a tool may have a short name such as http://prometheus:9090.
    function toolAddress(text) {
        try {
            const u = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `http://${text}`);
            if (["http:", "https:"].includes(u.protocol) && !u.username) return u;
        } catch { /* reported below */ }
        throw new Error("That does not look like an address. Try something like http://localhost:9090");
    }

    // A program does not "need" itself, so the one chosen as the website is left out of the list.
    function hideOwn() {
        const others = [...$("con-needs-list").querySelectorAll("input")].filter(b => !(b.closest("label").hidden = b.value === $("con-program").value));
        $("con-needs").hidden = !others.length;
    }

    const actions = {
        "btn-con-test": async () => {
            const id = envId, before = envCfg, tool = $("con-tool").value, key = $("con-key").value.trim(), typed = $("con-url").value.trim();
            if (!typed) throw new Error("Paste the address of your tool first.");
            if (tool === "grafana" && !key) throw new Error("Grafana needs an access key. Step 3 says how to make one.");
            const u = toolAddress(typed), url = (u.origin + u.pathname).replace(/\/+$/, "");
            $("con-pick").hidden = true;
            // what will be read, and from which address
            let from = {[tool]: {url}};
            if (tool === "grafana") {
                try { from = await post("/grafana/sources", {url, key}); } catch (err) { throw new Error(whyNot(err.message, u, tool)); }
                if (!Object.keys(from).length) throw new Error("Grafana answered, but it has no Prometheus or Loki yet. Add one in Grafana under Connections, Data sources.");
            }
            const next = {...before};
            if (from.loki) next.log_source = {type: "loki", url: from.loki.url};
            if (from.prometheus) next.monitoring = {type: "prometheus", url: from.prometheus.url, service_label: "job", status_label: "status", needs: before.monitoring.needs || []};
            if (key) for (const t of Object.keys(from)) await post("/secrets", {name: `${t}_token`, value: key, url});
            await put(id, next);
            let r;
            try {
                const all = await api(`/api/v1/environments/${id}/test`, {method: "POST", body: "{}"});
                const mine = [from.loki && all.log_source, from.prometheus && all.monitoring].filter(Boolean);
                r = mine.find(x => !x.ok) || {ok: true, programs: [...new Set(mine.flatMap(x => x.programs || []))], watched: from.prometheus && all.monitoring.watched};
            } catch (err) { r = {ok: false, error: err.message}; }
            if (!r.ok) {
                await put(id, before);
                api(`/api/v1/environments/${id}/test`, {method: "POST", body: "{}"}).catch(() => {});  // the saved test result must describe the old settings again
                throw new Error(whyNot(r.error, u, tool));
            }
            await RCAI_site.reload(id);
            $("con-key").value = "";
            const found = r.programs || [];
            $("con-program").innerHTML = found.map(p => `<option ${p === envCfg.app_name ? "selected" : ""}>${e(p)}</option>`).join("");
            $("con-pick").hidden = !found.length;
            const needs = envCfg.monitoring.needs || [];
            $("con-needs-list").innerHTML = (r.watched || []).map(p =>
                `<label class="s-check"><input type="checkbox" value="${e(p)}" ${needs.includes(p) ? "checked" : ""}> ${e(p)}</label>`).join("");
            hideOwn();
            const via = tool === "grafana" ? ` Grafana gave RCAI ${[from.prometheus && "Prometheus", from.loki && "Loki"].filter(Boolean).join(" and ")}.` : "";
            banner(found.length ? `Connected.${via} It knows ${found.length} program${found.length > 1 ? "s" : ""}. Choose yours and press Save.`
                : tool === "loki" ? "Connected, but it holds no logs yet." : "Connected, but it has no visit counts RCAI can read (http_requests_total), so it cannot help yet.",
                found.length ? "verified" : "warning", "con-note");
        },
        "btn-con-save": async () => {
            const names = [...$("con-program").options].map(o => o.value), mine = $("con-program").value;
            const boxes = [...$("con-needs-list").querySelectorAll("input")];
            const monitoring = boxes.length ? {...envCfg.monitoring, needs: boxes.filter(b => b.checked && b.value !== mine).map(b => b.value)} : envCfg.monitoring;
            await put(envId, {...envCfg, app_name: mine, services: [...new Set([...(envCfg.services || []), ...names])], monitoring});
            await RCAI_site.reload(envId);
            $("con-pick").hidden = true;
            banner(`Saved. RCAI now reads "${mine}" when you press Find the problem.`, "verified", "con-note");
        },
        "btn-env-test": async () => {
            const r = await post("/test");
            await RCAI_site.reload(envId);
            banner(Object.entries(r).map(([k, x]) => `${k}: ${x.ok ? "OK" : "failing"}`).join(", ") || "Nothing to test yet.", "accent");
        },
        "btn-env-diag": async () => {
            const path = $("env-a-path").value.trim();
            const r = await post("/diagnostics/http", path ? {path: path.startsWith("/") ? path : "/" + path} : {});
            show(r);
            banner(`Page tested: ${r.ok ? "it works" : "it does not work"}.`, r.ok ? "verified" : "critical");
        },
        "btn-env-upload": async () => {
            const f = $("env-a-file").files[0];
            if (!f) throw new Error("Choose a log file first.");
            const qs = new URLSearchParams({filename: f.name});
            if ($("env-a-service").value.trim()) qs.set("service", $("env-a-service").value.trim());
            const r = await api(`/api/v1/environments/${envId}/logs/upload?${qs}`,
                {method: "POST", body: f, headers: {"Content-Type": "application/octet-stream"}});
            await RCAI_site.reload(envId);
            const n = (r.incidents_opened || []).length;
            banner(`${f.name}: ${r.parsed} lines added, ${r.rejected_count} could not be read. ${n ? `${n} problem${n > 1 ? "s" : ""} found, see the Problems tab.` : "No new problem found."}`, "verified", "log-note");
        },
        "btn-env-secret": async () => {
            const value = $("env-a-secret").value;
            if (!value) throw new Error("Type the key first.");
            await post("/secrets", {name: $("env-a-secret-name").value, value});
            $("env-a-secret").value = "";
            await RCAI_site.reload(envId);
            banner("Key saved.", "verified");
        },
        "btn-env-rotate": async () => {
            const r = await post("/ingest-token/rotate");
            banner("New token created. The old one no longer works. This one is shown only once:", "warning");
            show(`Token (save it now): ${r.ingest_token}\n\nSend logs:\ncurl -X POST ${location.origin}/api/v1/ingest/logs \\\n  -H "X-RCAI-Ingest-Token: ${r.ingest_token}" -H "Content-Type: application/json" \\\n  -d '{"logs":[{"level":"error","message":"something failed"}]}'`);
        },
    };

    window.RCAI_env = {show: showEnv, loadIncidents};  // used by simple.js

    document.addEventListener("DOMContentLoaded", () => {
        $("env-form").addEventListener("submit", (ev) => { ev.preventDefault(); createEnv(); });
        $("log-form").addEventListener("submit", (ev) => { ev.preventDefault(); searchLogs().catch(err => banner(err.message, "critical", "log-note")); });
        $("con-program").addEventListener("change", hideOwn);
        $("con-tool").addEventListener("change", () => {
            const [port, hint] = {prometheus: [9090, "Prometheus usually ends in 9090."], loki: [3100, "Loki usually ends in 3100."],
                                  grafana: [3000, "Use the first part of the address you open Grafana with. It usually ends in 3000."]}[$("con-tool").value];
            $("con-url").placeholder = `http://localhost:${port}`;
            $("con-hint").textContent = hint;
            $("con-key-how").hidden = $("con-tool").value !== "grafana";
            $("con-pick").hidden = true;
            banner("", "accent", "con-note");
        });
        Object.entries(actions).forEach(([id, fn]) => $(id).addEventListener("click", action(id, fn)));
    });
})();
