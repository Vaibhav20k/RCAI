// RCAI page shell: menu, addresses (#check, #lab, #about), colors. Shared by simple.js, environments.js and lab*.js.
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

const PAGES = {check: "tab-environments", lab: "tab-lab", about: "tab-about"};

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
    if (page === "lab") window.RCAI_lab.route(parts.slice(1).map(decodeURIComponent));
}

const THEMES = {terminal: "Black", dark: "Dark", light: "Light"};

function setTheme(name) {
    const theme = THEMES[name] ? name : "terminal";
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("rcai_theme", theme);
    document.getElementById("theme-toggle-btn").textContent = `Colors: ${THEMES[theme]}`;
}

document.addEventListener("DOMContentLoaded", () => {
    setTheme(localStorage.getItem("rcai_theme"));
    document.getElementById("theme-toggle-btn").addEventListener("click", () => {
        const names = Object.keys(THEMES);
        setTheme(names[(names.indexOf(document.documentElement.dataset.theme) + 1) % names.length]);
    });
    window.addEventListener("hashchange", showPage);
    showPage();
});
