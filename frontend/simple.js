// Check your website: add a site, see if it works, find out why not. environments.js fills the other tabs.
(() => {
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    const LOOPBACK = ["localhost", "127.0.0.1", "[::1]"];
    let sites = [], current = null, busy = false;

    async function api(path, body, method) {
        let r;
        try {
            r = await rcaiFetch(`${API_BASE}/api/v1${path}`, {headers: authHeaders(), method: method || (body ? "POST" : "GET"), ...(body ? {body: JSON.stringify(body)} : {})});
        } catch { throw new Error(API_BASE ? "The RCAI server did not answer. Wait a minute, then reload this page." : "RCAI is not running. Start it again, then reload this page."); }
        const j = await r.json().catch(() => ({}));
        if (r.ok) return j.data;
        if (r.status === 401) throw new Error("This RCAI is locked with an API key.");
        const m = j.error && j.error.message;
        throw new Error(typeof m === "string" ? m : `RCAI could not do that (error ${r.status}).`);
    }

    const address = (s) => (s.config.url || "").replace(/\/$/, "") + (s.config.health_path || "/health");
    const label = (s) => address(s).replace(/^https?:\/\//, "").replace(/\/$/, "");

    function message(text, bad) {
        $("s-message").textContent = text || "";
        $("s-message").className = bad ? "bad" : "";
    }

    function parseAddress(text) {
        const raw = text.trim();
        if (!raw) throw new Error("Type a website address first.");
        const local = /^(localhost|127\.0\.0\.1|\[::1\])([:/]|$)/i.test(raw);
        let u;
        try { u = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(raw) ? raw : `${local ? "http" : "https"}://${raw}`); } catch { u = null; }
        if (!u || !["http:", "https:"].includes(u.protocol) || /\s/.test(raw) || (!u.hostname.includes(".") && !LOOPBACK.includes(u.hostname)))
            throw new Error("That does not look like a website address. Try something like example.com");
        if (u.username || u.password) throw new Error("Remove the username and password from the address.");
        return u;
    }

    // What the last check means, in words. Only uses fields the backend returned.
    function verdict(h) {
        if (!h) return {tone: "", title: "Not checked yet", text: "Press Check again to test it."};
        if (h.ok) return {tone: "good", title: "Your website is working",
            text: h.total_ms ? `It answered in ${h.total_ms < 100 ? "less than 0.1" : (h.total_ms / 1000).toFixed(1)} seconds.` : "It answered normally."};
        const c = h.error_class, err = h.error || "";
        if (c === "BLOCKED") return {tone: "bad", title: "RCAI could not check this address", text: err.startsWith("DNS")
            ? "This address was not found. Check the spelling." : "RCAI is not allowed to open this address. To allow a private address, open \"Want to dig deeper?\" and connect it there.", blocked: true};
        const why = {CONNECTION_REFUSED: "Nothing answered at this address.", TIMEOUT: "It took too long to answer.",
                     TLS_INVALID: "Its security certificate is not valid, so browsers will show a warning.",
                     TOO_MANY_REDIRECTS: "It keeps redirecting and never loads."}[c];
        if (why) return {tone: "bad", title: "Your website is not working", text: why};
        if (h.status === 404) return {tone: "bad", title: "This page was not found", text: "The server answered, but this page does not exist (error 404)."};
        return {tone: "bad", title: "Your website is showing an error", text: `The server answered with error ${h.status}.`};
    }

    // Suggested header per missing setting, most useful first. `care` is what can go wrong when it is added.
    const HEADER_FIXES = [
        {id: "x-frame-options", name: "protection against being framed by other sites", header: "X-Frame-Options", value: "SAMEORIGIN",
         why: "Stops other websites from showing yours inside their page to trick visitors into clicking.",
         care: "Skip this if another website is meant to show yours inside its page."},
        {id: "x-content-type-options", name: "file type protection", header: "X-Content-Type-Options", value: "nosniff",
         why: "Stops browsers from guessing file types, so a harmless-looking file cannot run as code.", care: ""},
        {id: "strict-transport-security", name: "always-use-HTTPS rule", header: "Strict-Transport-Security", value: "max-age=31536000",
         why: "Makes browsers always use the secure version of your site.",
         care: "Add it only if the whole site works on https. Browsers remember it for a year."},
        {id: "content-security-policy", name: "content security policy", header: "Content-Security-Policy-Report-Only", value: "default-src 'self'",
         why: "Limits which scripts and files can load on your site.",
         care: "This is a safe test mode: it blocks nothing. Open your site, press F12 and read the Console. It lists what would be blocked. Add the addresses you trust to the value, then remove \"-Report-Only\" from the name to switch it on. Until you do, RCAI shows it as in test mode."},
    ];

    // Where to put a header, by the Server value the site itself sent.
    function headerSteps(server, name, value) {
        const line = `${name}: ${value}`, s = (server || "").toLowerCase();
        if (s.includes("vercel")) return {where: "Your site is on Vercel. Put this in vercel.json in the main folder of your project, then deploy. If the file already has a \"headers\" part, add only the line with \"key\" next to the ones there.",
            code: `{\n  "headers": [\n    {\n      "source": "/(.*)",\n      "headers": [\n        { "key": "${name}", "value": "${value}" }\n      ]\n    }\n  ]\n}`};
        if (s.includes("netlify")) return {where: "Your site is on Netlify. Add this to a file named _headers in the folder you publish, then deploy. If the file already has a /* part, add only the second line under it.", code: `/*\n  ${line}`};
        if (s.includes("cloudflare")) return {where: "Your site is behind Cloudflare. In the Cloudflare dashboard open your site, then Rules, and create a Response Header Transform Rule for all requests that sets this header. If you do not have a Cloudflare account, your hosting company runs it: send them this line.", code: line};
        if (s.includes("github.com")) return {where: "Your site is on GitHub Pages, which cannot send this setting. You would need to put a service such as Cloudflare in front of it, or move to another host, and set this there.", code: line};
        if (s.includes("nginx") || s.includes("openresty")) return {where: "Your server runs nginx. Add this inside the server { } part of its settings, then reload nginx.", code: `add_header ${name} "${value}" always;`};
        if (s.includes("apache") || s.includes("litespeed")) return {where: "Your server runs Apache or LiteSpeed. Add this to the .htaccess file in your website's main folder. On Apache the headers module must be on.", code: `Header always set ${name} "${value}"`};
        return {where: "RCAI could not tell where your site is hosted. Look for \"custom headers\" or \"response headers\" in your hosting settings and add this, or send it to your hosting company.", code: line};
    }

    function advice(h) {
        const hop = h && h.hops && h.hops[h.hops.length - 1], out = [];
        if (!hop) return out;
        if (hop.tls && hop.tls.days_until_expiry < 14) out.push({text: `The security certificate expires in ${Math.floor(hop.tls.days_until_expiry)} days.`,
            why: "When it expires, browsers will warn visitors away from your site.",
            where: "Most hosting companies renew it by themselves. Open the domain or SSL page in your hosting settings and check that automatic renewal is on and shows no error. If you run your own server with Certbot, run this on it:",
            code: "sudo certbot renew", care: ""});
        const seen = hop.security_headers || {};
        HEADER_FIXES.filter(f => seen[f.id] === false && !(f.id === "strict-transport-security" && !hop.tls))
            .forEach(f => out.push(f.id === "content-security-policy" && hop.csp_test_mode ? {text: "Content security policy is in test mode, so it does not protect visitors yet.",
                why: f.why, where: "Open your site, press F12 and read the Console. When it lists nothing you need, go to where you added the setting and change its name, keeping the same value:",
                code: "Content-Security-Policy-Report-Only  →  Content-Security-Policy", care: "Once it is on, anything the policy does not allow stops loading."}
                : {text: `Missing security setting: ${f.name}.`, why: f.why, care: f.care, ...headerSteps(hop.server, f.header, f.value)}));
        return out;
    }

    const tipHtml = (t) => `<li><details><summary><span>${e(t.text)}</span><b>The fix</b></summary>
        <p>${e(t.why)}</p><p>${e(t.where)}</p><pre tabindex="0">${e(t.code)}</pre>${t.care ? `<p><strong>Careful:</strong> ${e(t.care)}</p>` : ""}
        <p class="quiet">When it is live, press Check again.</p></details></li>`;

    // Where the user is: 1 check, 2 say what is wrong, 3 fix it. 1.5 means checked and nothing left to do.
    function steps(at) {
        return `<ol class="s-steps">${["Check", "Find why", "Fix"].map((t, i) =>
            `<li class="${i + 1 < at ? "done" : ""}" ${i + 1 === at ? 'aria-current="step"' : ""}>${t}</li>`).join("")}</ol>`;
    }

    function overview(s) {
        const h = s.last || (s.status || {}).health, v = verdict(h), tips = s.config.env_type === "local" ? [] : advice(h);
        const down = v.tone === "bad" && !v.blocked, hop = h && h.hops && h.hops[h.hops.length - 1];
        const when = h && h.checked_at ? `Last checked ${new Date(h.checked_at * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}.` : "";
        const fact = (k, x) => `<div><dt>${k}</dt><dd>${e(x)}</dd></div>`;
        const again = (text, main) => `<button type="button" class="s-btn${main ? " main" : ""}" data-do="again">${text}</button>`;
        if (!s.config.url) return `<h3>No address saved</h3><p>RCAI cannot open this app, but it can read its logs. Add them in the Logs tab.</p>`;
        if (s.result) return `${steps(3)}${s.result}<div class="s-row">${again("I fixed it, check again", true)}
            ${s.found ? "" : `<button type="button" class="s-btn" data-do="logs">Add logs</button>`}<button type="button" class="s-btn" data-do="back">Back</button></div>`;
        const head = `<h3 class="${v.tone}">${e(v.title)}</h3><p>${e(v.text)}</p><p class="quiet">${e(when)}</p>`;
        if (down || s.asking) return `${steps(2)}${head}<form id="s-why" class="s-ask"><label for="s-symptom">What did you notice?${down ? " (optional)" : ""}</label>
            <input id="s-symptom" maxlength="300" placeholder="It stopped after an update" ${down ? "" : "required"}>
            <div class="s-row"><button class="s-btn main">Find the problem</button>${again("Check again")}${down ? "" : `<button type="button" class="s-btn" data-do="back">Back</button>`}</div></form>`;
        return `${v.tone === "good" ? steps(1.5) : ""}${head}
            ${hop ? `<dl class="s-facts">${fact("Speed", `${(h.total_ms / 1000).toFixed(1)} s`)}${fact("Certificate", hop.tls && hop.tls.valid ? `${Math.floor(hop.tls.days_until_expiry)} days left` : "None")}${fact("To improve", tips.length)}</dl>` : ""}
            ${tips.length ? `<details><summary>${tips.length} thing${tips.length > 1 ? "s" : ""} to improve</summary><ul class="tips">${tips.map(tipHtml).join("")}</ul></details>` : ""}
            <div class="s-row">${again("Check again", true)}${v.tone === "good" ? `<button type="button" class="s-btn" data-do="ask">Something looks wrong?</button>` : ""}</div>`;
    }

    function render() {
        const s = current;
        $("s-site").hidden = $("adv-site").hidden = !s;
        if (!s) return;
        $("s-pick").innerHTML = sites.filter(x => x === s || !neverWorked(x)).map(x => {
            const h = x.last || (x.status || {}).health;
            return `<option value="${e(x.environment_id)}" ${x === s ? "selected" : ""}>${e(x.config.url ? label(x) : x.config.name)}${h ? (h.ok ? " (working)" : " (not working)") : ""}</option>`;
        }).join("");
        const typed = $("s-symptom") && $("s-overview").dataset.id === s.environment_id ? $("s-symptom").value : "";
        $("s-overview").dataset.id = s.environment_id;
        $("s-overview").innerHTML = overview(s);
        if ($("s-symptom")) $("s-symptom").value = typed;
        const hc = s.config.health_check || {}, every = String(hc.enabled ? Math.round(hc.interval_s) : 0);
        if (![...$("s-every").options].some(o => o.value === every)) $("s-every").add(new Option(`Every ${every} seconds`, every));
        $("s-every").value = every;
        $("s-every").disabled = !s.config.url;
        $("s-remove-ask").hidden = true;
        $("s-remove").hidden = false;
    }

    function select(site) {
        current = site;
        render();
        if (site) RCAI_env.show(site);
    }

    function openTab(name, focus) {
        document.querySelectorAll("#s-tabs [role=tab]").forEach(t => {
            const on = t.id === `t-${name}`;
            t.setAttribute("aria-selected", on);
            t.tabIndex = on ? 0 : -1;
            $(t.getAttribute("aria-controls")).hidden = !on;
            if (on && focus) t.focus();
        });
    }

    const doing = {
        again: () => run("Checking the website…", check),
        ask: () => { current.asking = true; render(); $("s-symptom").focus(); },
        back: () => { current.asking = false; current.result = ""; render(); },
        logs: () => openTab("logs", true),
    };

    // The guide on the first page. Everything in it that is not a link needs a website.
    function go(name) {
        if (!current) {
            message("Check a website first. Type its address in the box above.", true);
            return $("s-url").focus();
        }
        message("");
        if (name === "why" && current.config.url) {
            current.result = "";
            openTab("overview");
            doing.ask();
        } else openTab(name === "why" ? "logs" : name, true);
        $("s-site").scrollIntoView({block: "start"});
    }

    async function run(text, fn) {
        if (busy) return;
        busy = true;
        message(text);
        const lock = (on) => document.querySelectorAll("#simple-home button, #s-pick, #s-every").forEach(b => { b.disabled = on; });
        lock(true);
        try { await fn(); message(""); } catch (err) { message(err.message, true); }
        busy = false;
        lock(false);
    }

    async function check() {
        const r = await api(`/environments/${current.environment_id}/health-check/run`, {});
        current.last = {...r, checked_at: Date.now() / 1000};
        current.result = "";
        current.asking = false;
        render();
        if (r.error_class !== "BLOCKED") RCAI_env.show(current);
    }

    async function load() {
        const keep = current && current.environment_id, seen = new Map(sites.map(s => [s.environment_id, s]));
        sites = (await api("/environments")).map(s => {
            const {last, result, found, asking} = seen.get(s.environment_id) || {};
            return {...s, last, result, found, asking};
        }).reverse();
        select(sites.find(s => s.environment_id === keep) || sites.find(s => !neverWorked(s)) || null);
    }

    async function add() {
        const u = parseAddress($("s-url").value), path = u.pathname + u.search, local = LOOPBACK.includes(u.hostname);
        let site = sites.find(s => s.config.url && address(s) === u.origin + path);
        if (!site) {
            let name = (u.host + (path === "/" ? "" : path)).replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/-+$/, "").slice(0, 56);
            if (sites.some(s => s.config.name === name)) name += `-${Date.now() % 100000}`;
            const body = {name, app_name: "website", url: u.origin, health_path: path, env_type: local ? "local" : "production"};
            // The user typed an address on this very computer; other private networks still need the checkbox under "Want to dig deeper?".
            if (local) body.network = {allow_private_targets: true, allowed_ports: [...new Set([80, 443, 8080, 8443, ...(u.port ? [Number(u.port)] : [])])]};
            const d = await api("/environments", body);
            site = {environment_id: d.environment.environment_id};
        }
        current = site;
        await load();
        openTab("overview");
        $("s-url").value = "";
        await check();
        // Start the 5-minute checks only once the address proved real, so a typo is not checked forever.
        if (!local && current.last.error_class !== "BLOCKED" && !(current.config.health_check || {}).enabled) {
            try { await saveInterval(300); } catch { throw new Error("The website was checked, but automatic checks could not be turned on."); }
        }
    }

    async function saveInterval(seconds) {
        await api(`/environments/${current.environment_id}`, {...current.config, health_check: {...(current.config.health_check || {}), enabled: seconds > 0, interval_s: seconds || 300}}, "PUT");
        await load();
    }

    async function remove() {
        await api(`/environments/${current.environment_id}`, null, "DELETE");
        current = null;
        openTab("overview");
        await load();
    }

    // An address that never worked (typo, private network) stays out of the list.
    const neverWorked = (s) => ((s.status || {}).health || {}).error_class === "BLOCKED" && !(s.config.health_check || {}).enabled;

    async function investigate(symptom) {
        const {investigation_id: id} = await api(`/environments/${current.environment_id}/investigations`, {symptom});
        let d;
        for (let i = 0; i < 120; i++) {
            d = await api(`/investigations/${id}`);
            if (d.is_terminal || d.awaiting_approval) break;
            await new Promise(r => setTimeout(r, 500));
        }
        if (!d.is_terminal && !d.awaiting_approval) throw new Error("This is taking longer than a minute. The report will appear in the Problems tab.");
        const r = await api(`/investigations/${id}/report`);
        current.result = resultHtml(r);
        current.found = isFound(r);
        render();
        RCAI_env.loadIncidents().catch(() => {});  // the Problems tab reloads when it is opened again
        $("s-overview").scrollIntoView({block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    }

    const isFound = (r) => !!(r.conclusion && r.conclusion.status === "MOST_LIKELY_ROOT_CAUSE");

    function resultHtml(r) {
        const found = isFound(r), top = (r.hypotheses || [])[0];
        const plain = {availability: "The website itself is down or returning errors.", deployment: "A recent update most likely broke it.",
                       database: "Its database most likely has a problem.", dependency: "Another service it depends on most likely has a problem.",
                       resource: "The server is most likely overloaded.", queue: "Background jobs are most likely stuck."};
        const fix = r.recommended_remediation && r.recommended_remediation.suggested_fix;
        const reasons = (r.inferences || []).filter(i => !found || (top && i.category === top.category && i.effect === "SUPPORT")).map(i => i.because);
        const gaps = r.assumptions_and_gaps.missing_information;
        // Prometheus numbers are shown even when no cause is proven: "37% of visits failed" is news on its own.
        const failing = (r.observed_facts || []).map(f => /error_rate on (.+?): ([\d.]+) ratio/.exec(f.observation)).find(m => m && m[2] >= 0.01);
        return `<h4>What is wrong</h4><p>${found && r.stopped_program ? `${e(r.stopped_program)} is not running, and this website needs it.` : found && top ? e(plain[top.category] || r.conclusion.statement) : "RCAI could not find the cause. It does not have enough proof, so it will not guess."}</p>
            ${failing ? `<p>Prometheus measured that ${Math.round(failing[2] * 100)}% of requests to ${e(failing[1])} failed in the last 5 minutes.</p>` : ""}
            ${found ? "" : (r.clues || []).map(c => `<p>${e(c)}</p>`).join("")}
            ${found && fix ? `<h4>What to do</h4><p>${e(fix)}</p>` : ""}
            ${found ? `<p class="quiet">Evidence score: ${Number(r.conclusion.confidence).toFixed(2)} out of 1. RCAI changed nothing on your website.</p>`
                    : `<p class="quiet">To find deeper problems, RCAI needs your website's logs. You can add them in the Logs tab.</p>`}
            <details><summary>See the proof</summary><ul>${reasons.map(x => `<li>${e(x)}</li>`).join("") || "<li>No clear signs were found.</li>"}
                ${gaps.map(x => `<li>Not known: ${e(x)}</li>`).join("")}</ul></details>`;
    }

    // Shared with environments.js.
    window.RCAI_site = {parseAddress, verdict, resultHtml, isLocal: (u) => LOOPBACK.includes(u.hostname),
        reload: async (id) => { if (id && (!current || current.environment_id !== id)) current = {environment_id: id}; await load(); },
        // The newest saved check has more detail than the site list, so the page can show it without a new check.
        probed: (id, p) => {
            const s = sites.find(x => x.environment_id === id);
            if (!s || !p || (s.last && s.last.checked_at >= p.ts)) return;
            s.last = {...p, checked_at: p.ts};
            if (s === current && !busy) render();
        }};

    document.addEventListener("DOMContentLoaded", () => {
        const on = (id, type, fn) => $(id).addEventListener(type, fn);
        on("s-form", "submit", (ev) => { ev.preventDefault(); run("Checking the website…", add); });
        on("s-pick", "change", (ev) => { message(""); select(sites.find(x => x.environment_id === ev.target.value)); });
        on("s-overview", "click", (ev) => { const b = ev.target.closest("[data-do]"); if (b && !busy) doing[b.dataset.do](); });
        on("s-overview", "submit", (ev) => {
            ev.preventDefault();
            const h = current.last || (current.status || {}).health || {}, said = $("s-symptom").value.trim();
            const seen = h.ok ? "" : `website is not working: ${verdict(h).text} (${h.status || h.error_class})`;
            run("Looking for the problem…", () => investigate([seen, said].filter(Boolean).join(" ")));
        });
        on("s-more", "click", (ev) => { const b = ev.target.closest("[data-go]"); if (b && !busy) go(b.dataset.go); });
        on("s-tabs", "click", (ev) => { if (ev.target.role === "tab") openTab(ev.target.id.slice(2)); });
        on("s-tabs", "keydown", (ev) => {
            const tabs = [...$("s-tabs").children], step = {ArrowRight: 1, ArrowLeft: -1}[ev.key];
            if (step) openTab(tabs[(tabs.indexOf(ev.target) + step + tabs.length) % tabs.length].id.slice(2), true);
        });
        on("s-every", "change", (ev) => run("Saving…", () => saveInterval(Number(ev.target.value))));
        on("s-remove", "click", () => {
            $("s-remove-text").textContent = `Remove ${current.config.url ? label(current) : current.config.name}? This cannot be undone.`;
            $("s-remove").hidden = true;
            $("s-remove-ask").hidden = false;
            $("s-remove-no").focus();
        });
        on("s-remove-no", "click", () => { $("s-remove-ask").hidden = true; $("s-remove").hidden = false; $("s-remove").focus(); });
        on("s-remove-yes", "click", () => run("Removing…", remove));
        document.querySelector('[data-tab="tab-environments"]').addEventListener("click", () => { if (!busy) load().catch(err => message(err.message, true)); });
        const wait = "Waiting for the RCAI server. It can take a minute to wake up.", waking = setTimeout(() => message(wait), 3000);
        load().then(() => { if ($("s-message").textContent === wait) message(""); }, err => message(err.message, true)).finally(() => clearTimeout(waking));
    });
})();
