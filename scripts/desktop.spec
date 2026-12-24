# Build: pyinstaller scripts/desktop.spec  (on Windows: dist/RCAI.exe, on a Mac: dist/RCAI.app)
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
sys.path[:0] = [str(root), str(root / "scripts")]
from licenses import collect
licences = Path(workpath) / "licences.txt"
licences.parent.mkdir(parents=True, exist_ok=True)
licences.write_text(collect(), encoding="utf-8")
packages = ["agent", "backend", "benchmark", "discovery", "integrations", "observability", "simulator", "tools"]
datas = [(str(root / "frontend"), "frontend"), (str(licences), "frontend"), (str(root / "LICENSE"), "."), (str(root / "benchmark/datasets"), "benchmark/datasets")]
# the test runner records a fingerprint of these files with every run
datas += [(str(root / f), str(Path(f).parent)) for f in
          ("agent/hypothesis/generator.py", "agent/playbooks/selector.py", "agent/investigator/evidence_rules.py")]

a = Analysis([str(root / "scripts/desktop.py")], pathex=[str(root)], datas=datas,
             hiddenimports=[m for p in packages for m in collect_submodules(p)], excludes=["pytest", "_pytest", "tkinter"])
pyz = PYZ(a.pure)
if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, exclude_binaries=True, name="RCAI", console=False)
    app = BUNDLE(COLLECT(exe, a.binaries, a.datas, name="RCAI"), name="RCAI.app", icon=str(root / "scripts/logo.icns"), bundle_identifier="io.github.vaibhav20k.rcai",
                 info_plist={"NSHighResolutionCapable": True, "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="RCAI", console=False, icon=str(root / "scripts/logo.ico"))
