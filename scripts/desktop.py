"""RCAI as a desktop app: runs the normal server on this computer only and shows it in its own window.

python scripts/desktop.py            open the app
python scripts/desktop.py --check    no window: start, solve one practice fault, exit 0 if it worked
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

PORT = 47615  # fixed so the window keeps its color setting; any free port is used when this one is taken


def data_folder() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "RCAI"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "RCAI"
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "RCAI"


def lock(folder: Path):
    """The open file while this is the only running copy, else None. The system frees it even after a crash."""
    f = open(folder / "app.lock", "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def secret_key(service: str):
    """Key for saved credentials, kept in Windows Credential Manager or the Mac Keychain, never in a file."""
    try:
        import keyring
        key = keyring.get_password(service, "secret-key")
        if not key:
            from cryptography.fernet import Fernet
            key = Fernet.generate_key().decode()
            keyring.set_password(service, "secret-key", key)
        return key
    except Exception as exc:  # without a key RCAI refuses to save credentials; everything else works
        print(f"no system password store: {exc}", file=sys.stderr)
        return None


def free_socket() -> socket.socket:
    for port in (PORT, 0):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
            return s
        except OSError:
            s.close()
    raise RuntimeError("no free port")


def serve(folder: Path, key):
    os.chdir(folder)  # an optional .env with settings is read from here
    os.environ["RCAI_DB_PATH"] = str(folder / "rcai.db")
    if key:
        os.environ["RCAI_SECRET_KEY"] = key
    import uvicorn
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from backend.api.app import app
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])  # a web page must not reach RCAI through a fake domain
    sock = free_socket()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("the RCAI server did not start")
        time.sleep(0.05)
    return server, thread, f"http://127.0.0.1:{sock.getsockname()[1]}"


def check(url: str) -> None:
    def call(path, body=None):
        req = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode()

    def wait(get, done):
        for _ in range(300):
            got = get()
            if done(got):
                return got
            time.sleep(0.2)
        raise RuntimeError(f"timed out, last answer: {str(got)[:300]}")

    assert 'id="simple-home"' in call("/") and "RCAI_words" in call("/lab-words.js")
    if getattr(sys, "frozen", False):
        assert "FastAPI" in call("/licences.txt") or "fastapi" in call("/licences.txt")
    incident = json.loads(call("/api/scenarios/inject/scenario_bad_deploy_payment", {}))["incident"]["incident_id"]
    call("/api/v1/investigations", {"incident_id": incident})
    case = wait(lambda: json.loads(call(f"/api/incidents/{incident}")), lambda c: c["report"])
    assert case["report"]["root_cause_decision"]["root_cause_category"] == "deployment", case["report"]
    call("/api/v1/evaluations", {"scenario_ids": ["scenario_bad_deploy_payment"]})
    run = wait(lambda: json.loads(call("/api/v1/evaluations"))["data"], lambda d: d and d[0]["status"] != "RUNNING")[0]
    assert run["status"] == "COMPLETED", run


def main() -> int:
    checking = "--check" in sys.argv
    folder = Path(tempfile.mkdtemp(prefix="rcai-check-")) if checking else data_folder()
    folder.mkdir(parents=True, exist_ok=True)
    held = lock(folder)
    if sys.stderr is None and held:  # a windowed app has no console
        sys.stdout = sys.stderr = open(folder / "rcai.log", "w", encoding="utf-8", buffering=1)
    import webview  # before serve() changes the folder: it looks up its own path when loaded
    if checking:
        server, thread, url = serve(folder, None)
        check(url)
        import keyring
        print("window library ok, password store:", keyring.get_keyring())
        server.should_exit = True
        thread.join(10)
        return 0
    if not held:
        webview.create_window("RCAI", html="<body style='font:18px sans-serif;padding:24px'>RCAI is already open.</body>", width=360, height=160)
        webview.start()
        return 0
    server, thread, url = serve(folder, secret_key("RCAI"))
    webview.create_window("RCAI", url, width=1200, height=860, min_size=(380, 560), text_select=True)
    webview.start(private_mode=False, storage_path=str(folder / "window"))
    server.should_exit = True
    thread.join(10)
    return 0


if __name__ == "__main__":
    if not getattr(sys, "frozen", False):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    code = 1
    try:
        code = main()
    except Exception:
        import traceback
        traceback.print_exc()
    sys.exit(code)
