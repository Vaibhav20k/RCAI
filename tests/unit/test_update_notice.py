import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


def shown(mine, tag, desktop=True, agreed=True, files=("RCAI-windows.exe", "RCAI-mac.dmg"), agent="Windows"):
    """Runs the real checkForUpdate() from app.js with a pretend page. Returns (addresses asked, message, download link)."""
    code = re.search(r"async function checkForUpdate\(\) \{.*?\n\}", (ROOT / "frontend" / "app.js").read_text(encoding="utf-8"), re.S).group()
    release = {"tag_name": tag, "assets": [{"name": f, "browser_download_url": f"https://github.com/{f}"} for f in files]}
    setup = f"""
        const asked = [], els = {{}}, API_BASE = "", window = {{pywebview: {json.dumps(desktop)}}}, agreement = () => {json.dumps(agreed)};
        const document = {{getElementById: (id) => els[id] ??= {{hidden: true}}}};
        Object.defineProperty(globalThis, "navigator", {{value: {{userAgent: {json.dumps(agent)}}}}});
        globalThis.fetch = async (url) => {{ asked.push(url); return {{json: async () => url === "/health" ? {{version: {json.dumps(mine)}}} : {json.dumps(release)}}}; }};
    """
    end = "checkForUpdate().then(() => console.log(JSON.stringify([asked, els['update-bar']?.hidden === false ? els['update-text'].textContent : null, els['update-get']?.href])));"
    out = subprocess.run(["node", "-"], input=setup + code + end, capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_only_a_newer_version_shows_the_message():
    _, text, link = shown("3.1.9", "v3.1.10")
    assert "RCAI 3.1.10 is available. You have 3.1.9." in text and link.endswith(".exe")
    assert shown("3.1.2", "v3.1.3", agent="Macintosh")[2].endswith(".dmg")
    for case in (("3.1.2", "v3.1.2"), ("3.1.10", "v3.1.9"), ("3.1.2", "v3.1.3", True, True, ())):  # same, older, no file to download
        assert shown(*case)[1] is None, case


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_github_is_not_asked_from_a_website_or_before_agreeing():
    assert shown("3.1.2", "v3.1.3", desktop=False)[0] == [] and shown("3.1.2", "v3.1.3", agreed=False)[0] == []


def test_the_app_version_is_written_the_way_the_release_check_reads_it():
    from backend.api.app import app
    assert "GITHUB_REF_NAME#v" in (ROOT / ".github" / "workflows" / "desktop.yml").read_text(encoding="utf-8")
    assert f'version="{app.version}"' in (ROOT / "backend" / "api" / "app.py").read_text(encoding="utf-8")
