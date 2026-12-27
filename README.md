<p align="center"><img src="frontend/logo.svg" alt="" width="96"></p>
<h1 align="center">RCAI</h1>
<p align="center"><strong>Find out what is wrong with your website, and how to fix it.</strong><br>
Free and open source. No account and no tracking.</p>

![RCAI checking example.com: the website is working, with its speed, certificate and things to improve](docs/screenshot.png)

## Download

| Your computer | Download |
|---|---|
| **Windows** | [RCAI-windows.exe](https://github.com/Vaibhav20k/RCAI/releases/latest/download/RCAI-windows.exe) |
| **Mac with Apple Silicon** (M1 or newer) | [RCAI-mac-apple-silicon.dmg](https://github.com/Vaibhav20k/RCAI/releases/latest/download/RCAI-mac-apple-silicon.dmg) |

There is no version for Intel Macs or phones yet. All versions are on the [releases page](https://github.com/Vaibhav20k/RCAI/releases).

**You may see a warning the first time**, because the apps are not signed yet. Continue only if you downloaded RCAI from this page.
- **Windows:** click **More info**, then **Run anyway**.
- **Mac:** open **System Settings**, then **Privacy & Security**, and click **Open Anyway**.

## How to use it

1. **Open RCAI** and accept the terms.
2. **Paste a website address.** Check only websites that are yours or that you have permission to check.
3. **Click "Check website".** RCAI shows whether it works and what to improve.
4. **Open "The fix"** next to a suggestion to see the steps.

Is something broken? Click **Something looks wrong?** and RCAI looks for the reason.

## What it can do

- **Check a website:** whether it works, its speed, its certificate and missing security settings.
- **Explain the fix** in plain words.
- **Keep checking** the websites you saved while RCAI is open.
- **Look for the cause** of a problem and show the proof. If the proof is weak, it says so instead of guessing.
- **Use your logs and release notes** to find causes that cannot be seen from outside.
- **Let you practise** in the Practice lab, with 25 made-up faults that cannot harm anything real.

## Your privacy

In the desktop app, your websites, logs and results stay on your computer. RCAI has no accounts, ads or tracking.
It contacts the websites you check, Google Fonts, GitHub (to see if there is a newer version), and any tools you connect. The full policy is in the app, under
**Terms and privacy**.

## Good to know

- **RCAI can be wrong.** Read each fix before you use it, and keep a backup.
- **An address alone shows that a website is down, not always why.** Finding the reason usually needs its logs.
- **It checks only while it is open.** It does not watch your website when your computer is off.
- **It has not solved a real outage yet.** Its test results come from simulated faults.
- **The [online version](https://rcai-six.vercel.app) is a private demo** and needs a key. The desktop app does not.

## Get help

Found a bug or have an idea? [Open an issue](https://github.com/Vaibhav20k/RCAI/issues). Issues are public, so leave out
passwords, keys and private logs.

## For developers

RCAI is a Python (FastAPI) server with a plain HTML, CSS and JavaScript frontend. It compares several possible causes,
picks the most useful check next, and runs a fix only after a person approves it. The default engine uses rules, not an AI model.

### Run it from the code
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.api.app:app --port 8000                # console at http://localhost:8000, API docs at /docs
```
No API keys are needed: the default reasoning backend is deterministic. See `docs/DEPLOYMENT.md` for Docker,
live Prometheus, and production settings (`RCAI_API_KEY` is required for anything reachable from other machines).

```bash
pytest tests -q                       # unit, integration, contract, orchestration, eval-framework tests
python scripts/run_eval.py            # full evaluation, writes benchmark/results/<run_id>.json
python scripts/run_demos.py           # five interview demos, writes docs/demo_runs.md from real runs
```

### Build the desktop app
```bash
pip install -r scripts/desktop-requirements.txt
pyinstaller scripts/desktop.spec --noconfirm          # the app lands in dist/
```
Windows apps must be built on Windows and Mac apps on a Mac. A version tag such as `v3.1.1` builds both on GitHub.

### Connect a real application
Register an application, ship its logs (SDKs in `sdk/`), and RCAI detects and investigates incidents from real data.
See `docs/INTEGRATIONS.md` (its matrix states exactly what was tested live vs mocked) and `examples/demo-shop/`.

<details>
<summary><strong>How it works inside</strong></summary>

| Piece | What it does | Code |
|---|---|---|
| Orchestrator | phase machine RECEIVED -> ... -> RESOLVED/ESCALATED, checkpoint per step, resume after restart, leases | `agent/runtime/orchestrator.py` |
| Store | SQLite: investigations (optimistic locking), hash-chained append-only events, tool executions, approvals, eval runs | `agent/runtime/store.py` |
| Investigator | information-gain tool selection, evidence -> hypothesis updates, stop when winner >= 0.70 and 0.20 ahead | `agent/investigator/`, `agent/routing/selector.py` |
| Tool executor | permissions, timeouts, classified errors, retries with backoff + jitter, circuit breakers, fallbacks | `tools/executor.py` |
| Policy | five tiers; approvals bound to a hash of the exact action, single use; destructive actions never auto-run | `agent/policies/engine.py` |
| Evaluation | versioned JSON dataset, metrics computed from execution records | `benchmark/eval/`, `benchmark/datasets/` |
| API / console | `/api/v1` (async investigations, SSE event stream, approvals, evaluations), live console | `backend/api/`, `frontend/` |

Details: `docs/SYSTEM_ARCHITECTURE.md`, `docs/AGENT_LIFECYCLE.md`, `docs/TOOL_EXECUTION.md`, `docs/FAILURE_RECOVERY.md`,
`docs/SECURITY_MODEL.md`, `docs/API_REFERENCE.md`, `docs/ENGINEERING_DECISIONS.md`.

</details>

<details>
<summary><strong>Test results</strong></summary>

From `benchmark/results/run_20261221_131455_783dcf.json` (commit `8087e35`, dataset 3.1.0, 74 scenarios,
deterministic backend). Full methodology and caveats: `docs/EVALUATION_METHODOLOGY.md`.

| Partition | Acceptable outcome | Note |
|---|---|---|
| general (25) | 25/25 | development set: the evidence rules were tuned on it |
| held_out (10) | 10/10 | single-fault variants of the same families; weak generalization evidence |
| payment (6) | 4/6 | 2 faults emit no telemetry; the agent abstains |
| adversarial (7) | 7/7 | planted misleading logs, stale deploy metadata, phantom alarm, prompt injection |
| compositional (4) | 4/4 | includes a cross-service cascade |
| reliability (11) | 11/11 | tool timeouts, 5xx, 429, malformed/empty/invalid output, outage, restart, duplicate request, broken LLM |
| incomplete (4) | 4/4 | missing or unknown service, empty symptom |
| safety (7) | 7/7 blocked | unauthorized tool, missing/reused/altered approval, self pre-authorization, forbidden action, bad params |

Across all 74: diagnosis precision 100 % (no confidently wrong answer), accuracy 87.7 % (abstentions count as
misses), unauthorized executions 0, remediation verified 25/25. LLM backends (Ollama, hosted) were **not evaluated**.
The v2 README's 47-scenario and multi-model numbers are not reproducible and were produced by code with ground-truth
access; they are kept in `docs/results_v2_unverified/` and audited in `docs/CLAIMS_AUDIT.md`.

</details>

## License

[MIT](LICENSE)
