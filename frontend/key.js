// API key box for an RCAI server on the internet, which answers 401 without a key. The key stays in this browser and goes only to that server.
// RCAI on your own computer never answers 401, so the box never shows there.
async function rcaiFetch(url, opts = {}) {
    const key = localStorage.getItem("rcai_api_key");
    const r = await fetch(url, key ? {...opts, headers: {...(opts.headers || {}), "X-API-Key": key}} : opts);
    if (r.status === 401) {
        const text = await r.clone().text();
        const bar = document.getElementById("key-bar");
        bar.hidden = false;
        document.getElementById("key-text").textContent = text.includes("not configured")
            ? "This RCAI is locked. Its owner has not set an API key on the server yet."
            : key ? "The saved API key no longer works. Enter the current one." : "This RCAI is locked. Enter the API key to use it.";
    }
    return r;
}

document.addEventListener("DOMContentLoaded", () => {
    const $ = (id) => document.getElementById(id), lock = $("key-lock");
    lock.hidden = !localStorage.getItem("rcai_api_key");
    lock.addEventListener("click", () => { localStorage.removeItem("rcai_api_key"); location.reload(); });
    $("key-bar").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const key = $("key-input").value.trim(), btn = $("key-save"), say = (t) => { $("key-text").textContent = t; };
        if (!key) { say("Type the API key first."); return; }
        if (!/^[\x21-\x7e]+$/.test(key)) { say("That key has characters a key cannot have. Copy it again."); return; }
        btn.disabled = true;
        try {
            // try the key before saving it
            const r = await fetch(`${API_BASE}/api/v1/environments`, {headers: {"X-API-Key": key}});
            if (r.ok) { localStorage.setItem("rcai_api_key", key); location.reload(); return; }
            const text = await r.text();
            say(text.includes("not configured") ? "The server has no API key set yet, so no key can work. Set RCAI_API_KEY on the server first."
                : r.status === 401 ? "That key is not right. Try again." : `RCAI could not check the key (error ${r.status}).`);
        } catch { say("RCAI did not answer. Wait a minute and try again."); }
        btn.disabled = false;
    });
});
