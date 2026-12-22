// Environments tab: every value shown comes from /api/v1/environments* responses (no client-side estimates).
(() => {
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    let envId = null;

    async function api(path, opts = {}) {
        const r = await rcaiFetch(`${API_BASE}${path}`, {...opts, headers: {...authHeaders(), ...(opts.headers || {})}});
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error((body.error && JSON.stringify(body.error.message)) || `HTTP ${r.status}`);
        return body.data;
    }

    function banner(text, tone) {
        const b = $("env-banner");
        b.hidden = !text;
        if (!text) return;
        b.className = "";
        b.style.border = `1px solid var(--${tone})`;
        b.style.color = `var(--${tone})`;
        b.textContent = text;
    }

    async function loadEnvs() {
        try {
            const envs = await api("/api/v1/environments");
            const sel = $("env-select");
            sel.innerHTML = envs.map(x => `<option value="${e(x.environment_id)}">${e(x.config.name)} (${e(x.config.env_type)})</option>`).join("");
            if (!envs.length) { $("env-detail").innerHTML = `<tr><td class="empty-state">No environment registered yet.</td></tr>`; return; }
            envId = envId && envs.some(x => x.environment_id === envId) ? envId : envs[envs.length - 1].environment_id;
            sel.value = envId;
            await showEnv(envs.find(x => x.environment_id === envId));
        } catch (err) {
            banner(`Could not load environments: ${err.message}`, "critical");
        }
    }

    async function showEnv(env) {
        const c = env.config, st = env.status || {};
        const row = (k, v) => `<tr><td>${e(k)}</td><td class="mono">${v}</td></tr>`;
        const stat = (k) => st[k] ? `${st[k].ok ? "OK" : "FAILING"} ${e(st[k].status ?? st[k].error ?? st[k].mode ?? "")} (checked ${new Date(st[k].checked_at * 1000).toLocaleTimeString()})` : "not tested";
        $("env-detail").innerHTML = [
            row("application / type", `${e(c.app_name)} / ${e(c.env_type)}`), row("url", e(c.url || "none (edge checks unavailable)")),
            row("technology / platform", `${e(c.technology || "-")} / ${e(c.platform || "-")}`),
            row("log source", `${e(c.log_source.type)} ${e(c.log_source.url || "")}`), row("monitoring", `${e(c.monitoring.type)} ${e(c.monitoring.url || "")}`),
            row("change feed", c.change_tracking && c.change_tracking.enabled ? "enabled" : "not configured"),
            row("secrets configured", e((env.secrets_configured || []).join(", ") || "none")),
            row("http status", stat("http")), row("log source status", stat("log_source")), row("monitoring status", stat("monitoring")),
        ].join("");
        await Promise.all([loadHealth(), loadIncidents(), searchLogs()]);
    }

    async function loadHealth() {
        const h = await api(`/api/v1/environments/${envId}/health`);
        const p = (h.probes || [])[0];
        const rates = (h.log_error_rates_15m || []).map(s => `${e(s.service)}: ${s.errors}/${s.total} error logs (${s.error_ratio === null ? "n/a" : (s.error_ratio * 100).toFixed(1) + "%"})`).join("<br>") || "no logs in the last 15 min";
        const metrics = h.metrics ? Object.entries(h.metrics).map(([k, v]) => `${e(k)}: ${e(JSON.stringify(v))}`).join("<br>") : e(h.metrics_note);
        $("env-health").innerHTML = `<div><strong>Last HTTP probe:</strong> ${p ? `${p.ok ? "OK" : "FAILING"} ${e(p.status || p.error_class || "")} ${p.total_ms ? e(p.total_ms) + " ms" : ""} at ${new Date(p.ts * 1000).toLocaleTimeString()}` : "none yet"}</div>
            <div style="margin-top:6px;"><strong>Error logs:</strong><br>${rates}</div>
            <div style="margin-top:6px;"><strong>Metrics:</strong><br>${metrics}</div>
            <div style="margin-top:6px; color:var(--text-muted);">An HTTP 200 shows the edge answered; it does not prove the application is healthy.</div>`;
    }

    async function loadIncidents() {
        const incs = await api(`/api/v1/environments/${envId}/incidents`);
        const tb = $("env-incidents");
        if (!incs.length) { tb.innerHTML = `<tr><td colspan="4" class="empty-state">No incidents.</td></tr>`; return; }
        tb.innerHTML = incs.map(x => {
            const inv = x.investigations[0];
            return `<tr><td class="mono" title="${e(x.incident.symptom)}">${e(x.incident.incident_id)}</td><td>${e(x.incident.service)}</td>
                <td>${inv ? e(inv.phase) : "no investigation"}</td>
                <td>${inv ? `<button class="btn btn-secondary" data-report="${e(inv.investigation_id)}">REPORT</button>` : ""}</td></tr>`;
        }).join("");
        tb.querySelectorAll("[data-report]").forEach(b => b.addEventListener("click", () => showReport(b.dataset.report)));
    }

    async function showReport(invId) {
        const r = await api(`/api/v1/investigations/${invId}/report`);
        const list = (items, f) => items && items.length ? `<ul>${items.map(f).join("")}</ul>` : `<div class="empty-state">none</div>`;
        const rem = r.recommended_remediation;
        $("env-report").innerHTML = `
            <p><strong>Phase:</strong> ${e(r.phase)} ${r.escalation_reason ? "- " + e(r.escalation_reason) : ""}</p>
            <p><strong>Conclusion (${e(r.conclusion && r.conclusion.status)}):</strong> ${e(r.conclusion && r.conclusion.statement)}</p>
            <h4>Observed facts</h4>${list(r.observed_facts, f => `<li><code>${e(f.tool)}</code>: ${e(f.observation)} ${f.hashes_verified ? "(hashes verified)" : ""}</li>`)}
            <h4>Inferences drawn from them</h4>${list(r.inferences, i => `<li>${e(i.effect)} ${e(i.category)} (${e(i.weight)}): ${e(i.because)}</li>`)}
            <h4>Hypotheses</h4>${list(r.hypotheses, h => `<li>${e(h.category)} on ${e(h.service)}: score ${e(h.confidence)} [${e(h.status)}], ${h.supporting} supporting / ${h.contradicting} contradicting</li>`)}
            <h4>Assumptions, gaps and limitations</h4>${list([...r.assumptions_and_gaps.assumptions, ...r.assumptions_and_gaps.inferred_inputs, ...r.assumptions_and_gaps.missing_information, ...r.assumptions_and_gaps.unresolved_questions], x => `<li>${e(x)}</li>`)}
            <h4>Timeline</h4>${list(r.timeline, t => `<li>${new Date(t.ts * 1000).toLocaleTimeString()} ${e(t.phase)}: ${e(t.reason)}</li>`)}
            <h4>Recommended remediation</h4>${rem ? `<table class="policy-table"><tbody>
                ${["problem", "suggested_fix", "catalogue_action", "expected_impact", "potential_side_effects", "risk", "rollback_strategy", "verification_criteria"].map(k => `<tr><td>${k.replace(/_/g, " ")}</td><td>${e(typeof rem[k] === "object" ? JSON.stringify(rem[k]) : rem[k])}</td></tr>`).join("")}
                <tr><td>executable here</td><td>${rem.executable_here ? "yes, after approval" : "no (read-only environment: apply manually)"}</td></tr></tbody></table>` : `<div class="empty-state">no remediation recommended (root cause not established)</div>`}
            <p><strong>Verification:</strong> ${r.verification ? e(r.verification.verification_summary) : "not executed"}</p>`;
        $("env-report-panel").scrollIntoView({behavior: "smooth"});
    }

    async function searchLogs() {
        const qs = new URLSearchParams({limit: "100"});
        [["service", "log-f-service"], ["severity", "log-f-sev"], ["q", "log-f-q"], ["trace_id", "log-f-trace"]].forEach(([k, id]) => { if ($(id).value) qs.set(k, $(id).value); });
        const r = await rcaiFetch(`${API_BASE}/api/v1/environments/${envId}/logs?${qs}`, {headers: authHeaders()});
        const body = await r.json();
        const rows = body.data || [];
        const svcSel = $("log-f-service"), cur = svcSel.value;
        svcSel.innerHTML = `<option value="">all services</option>` + ((body.meta && body.meta.services) || []).map(s => `<option ${s === cur ? "selected" : ""}>${e(s)}</option>`).join("");
        $("log-rows").innerHTML = rows.length ? rows.map((l, i) => `<tr class="clickable" data-i="${i}"><td class="mono">${new Date(l.ts * 1000).toISOString().replace("T", " ").slice(0, 19)}</td>
            <td style="color:var(${l.severity === "ERROR" || l.severity === "CRITICAL" ? "--critical" : (l.severity === "WARN" ? "--warning" : "--text-secondary")})">${e(l.severity)}</td>
            <td>${e(l.service)}</td><td>${e(l.message.slice(0, 160))}${l.stack_trace ? " [stack]" : ""}</td><td class="mono">${e((l.trace_id || "").slice(0, 12))}</td></tr>`).join("")
            : `<tr><td colspan="5" class="empty-state">No logs match.</td></tr>`;
        $("log-rows").querySelectorAll("tr[data-i]").forEach(tr => tr.addEventListener("click", () => {
            $("log-detail").classList.remove("hidden");
            $("log-detail").textContent = JSON.stringify(rows[+tr.dataset.i], null, 2);
        }));
    }

    async function createEnv() {
        const out = $("env-check-result"), btn = $("btn-env-create");
        const say = (text, tone) => { out.textContent = text; out.style.color = tone ? `var(--${tone})` : "var(--text-secondary)"; };
        btn.disabled = true;
        say("Checking…");
        try {
            const {token, hasUrl} = await registerEnv();
            if (hasUrl) {
                const v = RCAI_site.verdict(await post("/health-check/run"));
                say(`${v.title}. ${v.text}`, v.tone === "good" ? "verified" : "critical");
                $("env-f-url").value = "";
            } else say("Saved. Send its logs to start finding problems.", "verified");
            await loadEnvs();
            banner(token ? `Saved. Ingest token, only needed for sending logs (shown once): ${token}` : "", "accent");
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
                if (known) { envId = known.environment_id; return {token: null, hasUrl: true}; }  // same address: check it again, no duplicate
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
        envId = d.environment.environment_id;
        return {token: d.ingest_token, hasUrl: !!body.url};
    }

    function show(obj) {
        const out = $("env-a-out");
        out.classList.remove("hidden");
        out.textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
    }

    // Wraps an action button: needs a selected environment, shows errors in the banner instead of failing silently.
    const action = (fn) => async () => {
        if (!envId) { banner("Check a website first, or select one.", "warning"); return; }
        try { await fn(); } catch (err) { banner(err.message, "critical"); }
    };

    const post = (path, body) => api(`/api/v1/environments/${envId}${path}`, {method: "POST", body: JSON.stringify(body || {})});

    const actions = {
        "btn-env-health": async () => {
            const r = await post("/health-check/run");
            banner(`Health check: ${r.ok ? "OK" : "FAILING"} ${r.status || r.error_class || ""} ${r.total_ms ? r.total_ms + " ms" : ""}`, r.ok ? "verified" : "critical");
            show(r); await loadEnvs();
        },
        "btn-env-diag": async () => {
            const path = $("env-a-path").value.trim();
            const r = await post("/diagnostics/http", path ? {path: path.startsWith("/") ? path : "/" + path} : {});
            show(r); await loadHealth();
        },
        "btn-env-upload": async () => {
            const f = $("env-a-file").files[0];
            if (!f) throw new Error("Choose a log file first.");
            const qs = new URLSearchParams({filename: f.name});
            if ($("env-a-service").value.trim()) qs.set("service", $("env-a-service").value.trim());
            const r = await api(`/api/v1/environments/${envId}/logs/upload?${qs}`,
                {method: "POST", body: f, headers: {"Content-Type": "application/octet-stream"}});
            banner(`Uploaded ${f.name}: ${r.parsed} parsed, ${r.rejected_count} rejected, ${(r.incidents_opened || []).length} incident(s) opened`, "verified");
            show(r); await loadEnvs();
        },
        "btn-env-investigate": async () => {
            const symptom = $("env-a-symptom").value.trim();
            if (!symptom) throw new Error("Describe the symptom first.");
            const r = await post("/investigations", {symptom});
            banner("Investigation started. It appears under Incidents; open REPORT when it finishes.", "accent");
            show(r);
            setTimeout(loadIncidents, 1500); setTimeout(loadIncidents, 6000);
        },
        "btn-env-secret": async () => {
            const value = $("env-a-secret").value;
            if (!value) throw new Error("Enter the credential value first.");
            await post("/secrets", {name: $("env-a-secret-name").value, value});
            $("env-a-secret").value = "";
            banner(`Credential ${$("env-a-secret-name").value} stored encrypted.`, "verified");
            await loadEnvs();
        },
        "btn-env-rotate": async () => {
            const r = await post("/ingest-token/rotate");
            banner("New ingest token created; the old one no longer works. It is shown once below.", "warning");
            show(`Ingest token (store it now): ${r.ingest_token}\n\nSend logs:\ncurl -X POST ${location.origin}/api/v1/ingest/logs \\\n  -H "X-RCAI-Ingest-Token: ${r.ingest_token}" -H "Content-Type: application/json" \\\n  -d '{"logs":[{"level":"error","message":"something failed"}]}'`);
        },
    };

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelector('[data-tab="tab-environments"]')?.addEventListener("click", loadEnvs);
        loadEnvs();  // this tab is open when the console loads
        $("env-select")?.addEventListener("change", async (ev) => { envId = ev.target.value; await loadEnvs(); });
        $("env-form")?.addEventListener("submit", (ev) => { ev.preventDefault(); createEnv(); });
        $("btn-log-search")?.addEventListener("click", searchLogs);
        Object.entries(actions).forEach(([id, fn]) => $(id)?.addEventListener("click", action(fn)));
        $("btn-env-test")?.addEventListener("click", async () => {
            if (!envId) return;
            try {
                const r = await api(`/api/v1/environments/${envId}/test`, {method: "POST"});
                banner(`Connectivity: ${Object.entries(r).map(([k, x]) => `${k}=${x.ok ? "OK" : "FAILING"}`).join(", ")}`, "accent");
                await loadEnvs();
            } catch (err) { banner(`Test failed: ${err.message}`, "critical"); }
        });
    });
})();
