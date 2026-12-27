// RCAI page shell: menu, addresses (#check, #lab, #about, #policies), colors, first-run agreement. Shared by simple.js, environments.js and lab*.js.
const DEFAULT_REMOTE_API = "https://rcai-backend.onrender.com";
// Same origin when the backend serves the page (the default); the remote API only for the separately hosted static build.
const API_BASE = window.RCAI_API_URL ||
                 window.localStorage.getItem("RCAI_API_URL") ||
                 (window.location.hostname.endsWith("vercel.app") ? DEFAULT_REMOTE_API : "");

function authHeaders() {
    const h = {"Content-Type": "application/json"};
    const key = localStorage.getItem("rcai_api_key");
    if (key) h["X-API-Key"] = key;
    return h;
}

const PAGES = {check: "tab-environments", lab: "tab-lab", about: "tab-about", policies: "tab-policies"};

let shown = null;

function showPage() {
    const parts = location.hash.slice(1).split("/"), page = PAGES[parts[0]] ? parts[0] : "check";
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.toggle("active", p.id === PAGES[page]));
    document.querySelectorAll(".nav-item").forEach(n => {
        const on = n.dataset.tab === PAGES[page];
        n.classList.toggle("active", on);
        if (on) n.setAttribute("aria-current", "page"); else n.removeAttribute("aria-current");
    });
    if (shown !== null && shown !== location.hash) window.scrollTo(0, 0);
    shown = location.hash;
    if (page === "policies" && parts[1]) document.getElementById(parts[1])?.scrollIntoView();
    if (page === "lab") window.RCAI_lab.route(parts.slice(1).map(decodeURIComponent));
}

// ---- first run: nobody gets past this screen without agreeing; a new POLICY_VERSION asks again ----
const POLICY_VERSION = "2026-12-27";

function agreement() {
    try { const a = JSON.parse(localStorage.getItem("rcai_terms")); return a && a.version === POLICY_VERSION ? a : null; } catch { return null; }
}

function askAgreement() {
    const $ = (id) => document.getElementById(id), gate = $("gate"), text = $("policy-text"), home = $("tab-policies");
    const agreed = () => {
        $("policy-agreed").textContent = `You agreed on ${new Date(agreement().at).toLocaleDateString(undefined, {dateStyle: "long"})}.`;
        $("policy-undo").hidden = false;
    };
    $("policy-undo").addEventListener("click", (ev) => { if (ev.target.closest("button")) { localStorage.removeItem("rcai_terms"); location.reload(); } });
    if (agreement()) return agreed();
    let done = false;
    $("gate-text").append(text);
    gate.showModal();
    $("gate-title").focus();
    gate.addEventListener("cancel", (ev) => ev.preventDefault());
    gate.addEventListener("close", () => { if (!done) gate.showModal(); });  // browsers let a second Escape close it
    $("gate-check").addEventListener("change", () => { $("gate-note").textContent = ""; });
    $("gate-no").addEventListener("click", () => { $("gate-note").textContent = "You need to agree before you can use RCAI. You can close this window. No agreement was saved."; });
    $("gate-yes").addEventListener("click", () => {
        if (!$("gate-check").checked) {
            $("gate-note").textContent = "Tick the box first to show that you agree.";
            return $("gate-check").focus();
        }
        const hadFonts = localStorage.getItem("rcai_terms");
        localStorage.setItem("rcai_terms", JSON.stringify({version: POLICY_VERSION, at: Date.now()}));
        done = true;
        gate.close();
        home.append(text);
        agreed();
        if (location.hash.startsWith("#policies")) location.hash = "#check";  // the text was just read, go to the app
        if (!hadFonts) loadFonts();
        checkForUpdate();
    });
}
askAgreement();

// ---- the downloaded app only (window.pywebview is its window): say when GitHub has a newer version. It never installs anything. ----
async function checkForUpdate() {
    if (!window.pywebview || !agreement()) return;
    const $ = (id) => document.getElementById(id);
    try {
        const [mine, release] = await Promise.all([`${API_BASE}/health`, "https://api.github.com/repos/Vaibhav20k/RCAI/releases/latest"]
            .map(url => fetch(url).then(r => r.json())));
        const newest = release.tag_name.replace(/^v/, "");
        const file = release.assets.find(a => a.name.endsWith(navigator.userAgent.includes("Mac") ? ".dmg" : ".exe"));
        if (!file || newest.localeCompare(mine.version, "en", {numeric: true}) <= 0) return;
        $("update-text").textContent = `RCAI ${newest} is available. You have ${mine.version}. Download it, close RCAI, then replace the old app with the new one. Your data stays.`;
        $("update-get").href = file.browser_download_url;
        $("update-bar").hidden = false;
    } catch { /* offline, or GitHub did not answer: RCAI asks again next time it opens */ }
}
window.addEventListener("pywebviewready", checkForUpdate);

const THEMES = {terminal: "Black", dark: "Dark", light: "Light"};

function setTheme(name) {
    const theme = THEMES[name] ? name : "terminal";
    document.documentElement.setAttribute("data-theme", theme);
    document.getElementById("theme-toggle-btn").textContent = `Colors: ${THEMES[theme]}`;
}

document.addEventListener("DOMContentLoaded", () => {
    setTheme(localStorage.getItem("rcai_theme"));
    document.getElementById("theme-toggle-btn").addEventListener("click", () => {
        const names = Object.keys(THEMES);
        setTheme(names[(names.indexOf(document.documentElement.dataset.theme) + 1) % names.length]);
        localStorage.setItem("rcai_theme", document.documentElement.dataset.theme);
    });
    document.getElementById("update-later").addEventListener("click", () => { document.getElementById("update-bar").hidden = true; });
    window.addEventListener("hashchange", showPage);
    showPage();
    fetch(`${API_BASE}/health`).then(r => r.json()).then(h => { document.getElementById("app-version").textContent = h.version; }).catch(() => {});
    if (location.hash.startsWith("#policies")) showLicences();
    window.addEventListener("hashchange", () => { if (location.hash.startsWith("#policies")) showLicences(); });
});

// The licence file exists only inside the desktop app, where the other software is shipped too.
async function showLicences() {
    const out = document.getElementById("licence-text");
    if (out.textContent) return;
    const r = await fetch("licences.txt").catch(() => null);
    if (!r || !r.ok) return;
    out.textContent = await r.text();
    document.getElementById("licence-list").hidden = false;
}
