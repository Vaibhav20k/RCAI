// Environments tab: every value shown comes from /api/v1/environments* responses (no client-side estimates).
(() => {
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    let envId = null;

    async function api(path, opts = {}) {
        const r = await fetch(`${API_BASE}${path}`, {...opts, headers: {...authHeaders(), ...(opts.headers || {})}});
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error((body.error && JSON.stringify(body.error.message)) || `HTTP ${r.status}`);
        return body.data;
    }

    function banner(text, tone) {
        const b = $("env-banner");
        if (!text) { b.className = "hidden"; return; }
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
        const r = await fetch(`${API_BASE}/api/v1/environments/${envId}/logs?${qs}`, {headers: authHeaders()});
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
        const v = (id) => $(id).value.trim();
        const body = {name: v("env-f-name"), app_name: v("env-f-app") || "app", env_type: v("env-f-type"), technology: v("env-f-tech") || null,
                      platform: v("env-f-platform") || null, database_type: v("env-f-db") || null,
                      log_source: {type: v("env-f-logs"), url: v("env-f-logs-url") || null}};
        if (v("env-f-url")) body.url = v("env-f-url");
        if (v("env-f-prom")) body.monitoring = {type: "prometheus", url: v("env-f-prom")};
        try {
            const d = await api("/api/v1/environments", {method: "POST", body: JSON.stringify(body)});
            envId = d.environment.environment_id;
            banner(`Registered. Ingest token (shown once, store it now): ${d.ingest_token}`, "verified");
            await loadEnvs();
        } catch (err) {
            banner(`Registration failed: ${err.message}`, "critical");
        }
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelector('[data-tab="tab-environments"]')?.addEventListener("click", loadEnvs);
        $("env-select")?.addEventListener("change", async (ev) => { envId = ev.target.value; await loadEnvs(); });
        $("btn-env-create")?.addEventListener("click", createEnv);
        $("btn-log-search")?.addEventListener("click", searchLogs);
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
