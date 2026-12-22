// Simple view: add a website, see if it works, find out why not. Uses the same /api/v1 endpoints as the Environments tab.
(() => {
    const $ = (id) => document.getElementById(id);
    const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
    const LOOPBACK = ["localhost", "127.0.0.1", "[::1]"];
    let sites = [], current = null, busy = false;

    async function api(path, body) {
        let r;
        try {
            r = await rcaiFetch(`${API_BASE}/api/v1${path}`, {headers: authHeaders(), ...(body ? {method: "POST", body: JSON.stringify(body)} : {})});
        } catch { throw new Error("RCAI is not running. Start it again, then reload this page."); }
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
            ? "This address was not found. Check the spelling." : "RCAI is not allowed to open this address. Private addresses can be allowed in Advanced view, under More options.", blocked: true};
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
         care: "This is a safe test mode: it blocks nothing. Open your site, press F12 and read the Console. It lists what would be blocked. Add the addresses you trust to the value, then remove \"-Report-Only\" from the name to switch it on. RCAI keeps listing this until you do."},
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
            .forEach(f => out.push({text: `Missing security setting: ${f.name}.`, why: f.why, care: f.care, ...headerSteps(hop.server, f.header, f.value)}));
        return out;
    }

    const tipHtml = (t) => `<li><details><summary><span>${e(t.text)}</span><b>The fix</b></summary>
        <p>${e(t.why)}</p><p>${e(t.where)}</p><pre tabindex="0">${e(t.code)}</pre>${t.care ? `<p><strong>Careful:</strong> ${e(t.care)}</p>` : ""}
        <p class="quiet">When it is live, press Check again.</p></details></li>`;

    function render() {
        const s = current;
        $("s-current").hidden = !s;
        if (s) {
            const h = s.last || (s.status || {}).health, v = verdict(h), tips = s.config.env_type === "local" ? [] : advice(h);
            const when = h && h.checked_at ? `Last checked ${new Date(h.checked_at * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}.` : "";
            const every = (s.config.health_check || {}).enabled ? ` Checked every ${Math.round(s.config.health_check.interval_s / 60) || 1} min while RCAI is running.` : "";
            const down = v.tone === "bad" && !v.blocked;
            $("s-current").innerHTML = `<p class="site">${e(label(s))}</p><h3 class="${v.tone}">${e(v.title)}</h3><p>${e(v.text)}</p>
                <p class="quiet">${e(when + every)}</p>
                ${tips.length ? `<details><summary>${tips.length} thing${tips.length > 1 ? "s" : ""} to improve</summary><ul class="tips">${tips.map(tipHtml).join("")}</ul></details>` : ""}
                <div class="s-row">${down ? `<button class="s-btn main" id="s-why">Find the problem</button>` : ""}<button class="s-btn" id="s-again">Check again</button></div>
                ${down || v.blocked || !h ? "" : `<details><summary>Something looks wrong?</summary><form class="s-row" id="s-symptom-form" style="margin-top:4px">
                    <input id="s-symptom" aria-label="What looks wrong?" placeholder="What looks wrong?" maxlength="300" required><button class="s-btn">Find the problem</button></form></details>`}
                <div id="s-result" aria-live="polite">${s.result || ""}</div>`;
            $("s-again").onclick = () => run("Checking the website…", check);
            if ($("s-why")) $("s-why").onclick = () => run("Looking for the problem…", () => investigate(`website is not working: ${v.text} (${h.status || h.error_class})`));
            if ($("s-symptom-form")) $("s-symptom-form").onsubmit = (ev) => {
                ev.preventDefault();
                const text = $("s-symptom").value.trim();
                if (text) run("Looking for the problem…", () => investigate(text));
            };
        }
        const others = sites.filter(x => x !== s && !neverWorked(x));
        $("s-others").hidden = !others.length;
        $("s-others-count").textContent = `Other websites (${others.length})`;
        $("s-others-list").innerHTML = others.map(x => {
            const h = x.last || (x.status || {}).health;
            return `<button class="s-site" data-id="${e(x.environment_id)}"><span>${e(label(x))}</span><span>${h ? (h.ok ? "Working" : "Not working") + " at last check" : "Not checked"}</span></button>`;
        }).join("");
        $("s-others-list").querySelectorAll("button").forEach(b => b.onclick = () => {
            if (busy) return;
            current = sites.find(x => x.environment_id === b.dataset.id);
            $("s-others").open = false;
            message(""); render(); $("s-current").scrollIntoView({block: "nearest"});
        });
    }

    async function run(text, fn) {
        if (busy) return;
        busy = true;
        message(text);
        document.querySelectorAll("#simple-home button").forEach(b => { b.disabled = true; });
        try { await fn(); message(""); } catch (err) { message(err.message, true); }
        busy = false;
        document.querySelectorAll("#simple-home button").forEach(b => { b.disabled = false; });
    }

    async function check() {
        const r = await api(`/environments/${current.environment_id}/health-check/run`, {});
        current.last = {...r, checked_at: Date.now() / 1000};
        current.result = "";
        render();
    }

    async function load() {
        const keep = current && current.environment_id, seen = new Map(sites.map(s => [s.environment_id, s]));
        sites = (await api("/environments")).filter(s => s.config.url).map(s => ({...s, last: (seen.get(s.environment_id) || {}).last, result: (seen.get(s.environment_id) || {}).result})).reverse();
        current = sites.find(s => s.environment_id === keep) || sites.find(s => !neverWorked(s)) || null;
        render();
    }

    async function add() {
        const u = parseAddress($("s-url").value), path = u.pathname + u.search, local = LOOPBACK.includes(u.hostname);
        let site = sites.find(s => address(s) === u.origin + path);
        if (!site) {
            let name = (u.host + (path === "/" ? "" : path)).replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/-+$/, "").slice(0, 56);
            if (sites.some(s => s.config.name === name)) name += `-${Date.now() % 100000}`;
            const body = {name, app_name: "website", url: u.origin, health_path: path, env_type: local ? "local" : "production"};
            // The user typed an address on this very computer; other private networks still need the Advanced checkbox.
            if (local) body.network = {allow_private_targets: true, allowed_ports: [...new Set([80, 443, 8080, 8443, ...(u.port ? [Number(u.port)] : [])])]};
            const d = await api("/environments", body);
            site = {environment_id: d.environment.environment_id};
        }
        current = site;
        await load();
        $("s-url").value = "";
        await check();
        // Start the 5-minute checks only once the address proved real, so a typo is not checked forever.
        if (!local && current.last.error_class !== "BLOCKED" && !(current.config.health_check || {}).enabled) {
            const r = await rcaiFetch(`${API_BASE}/api/v1/environments/${current.environment_id}`, {method: "PUT", headers: authHeaders(),
                body: JSON.stringify({...current.config, health_check: {enabled: true, interval_s: 300}})});
            if (!r.ok) throw new Error("The website was checked, but automatic checks could not be turned on.");
            await load();
        }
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
        if (!d.is_terminal && !d.awaiting_approval) throw new Error("This is taking longer than a minute. The report will appear in Advanced view, under Check your website.");
        current.result = resultHtml(await api(`/investigations/${id}/report`));
        render();
        $("s-result").scrollIntoView({block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    }

    function resultHtml(r) {
        const found = r.conclusion && r.conclusion.status === "MOST_LIKELY_ROOT_CAUSE", top = (r.hypotheses || [])[0];
        const plain = {availability: "The website itself is down or returning errors.", deployment: "A recent update most likely broke it.",
                       database: "Its database most likely has a problem.", dependency: "Another service it depends on most likely has a problem.",
                       resource: "The server is most likely overloaded.", queue: "Background jobs are most likely stuck."};
        const fix = r.recommended_remediation && r.recommended_remediation.suggested_fix;
        const reasons = (r.inferences || []).filter(i => !found || (top && i.category === top.category && i.effect === "SUPPORT")).map(i => i.because);
        const gaps = r.assumptions_and_gaps.missing_information;
        return `<h4>What is wrong</h4><p>${found && top ? e(plain[top.category] || r.conclusion.statement) : "RCAI could not find the cause. It does not have enough proof, so it will not guess."}</p>
            ${found && fix ? `<h4>What to do</h4><p>${e(fix)}</p>` : ""}
            ${found ? `<p class="quiet">Evidence score: ${Number(r.conclusion.confidence).toFixed(2)} out of 1. RCAI changed nothing on your website.</p>`
                    : `<p class="quiet">To find deeper problems, RCAI needs your website's logs. You can add them in Advanced view.</p>`}
            <details><summary>See the proof</summary><ul>${reasons.map(x => `<li>${e(x)}</li>`).join("") || "<li>No clear signs were found.</li>"}
                ${gaps.map(x => `<li>Not known: ${e(x)}</li>`).join("")}</ul></details>`;
    }

    function setMode(simple) {
        document.body.classList.toggle("simple", simple);
        $("mode-toggle").textContent = simple ? "Advanced view" : "Simple view";
        localStorage.setItem("rcai_view", simple ? "simple" : "advanced");
        if (simple) load().catch(err => message(err.message, true));
    }

    window.RCAI_site = {parseAddress, verdict, isLocal: (u) => LOOPBACK.includes(u.hostname)};  // shared with the Environments tab

    document.addEventListener("DOMContentLoaded", () => {
        $("mode-toggle").addEventListener("click", () => setMode(!document.body.classList.contains("simple")));
        $("s-form").addEventListener("submit", (ev) => { ev.preventDefault(); run("Checking the website…", add); });
        setMode(localStorage.getItem("rcai_view") !== "advanced");
    });
})();
