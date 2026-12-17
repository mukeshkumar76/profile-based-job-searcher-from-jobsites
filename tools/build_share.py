"""Build a Windows folder that runs the app without Python or the source files.

    pip install pyinstaller
    python tools/build_share.py

Output: ``dist/RealRole/`` and ``dist/RealRole.zip``. The app's own modules are
stored compiled, without comments or docstrings. That deters copying; it does
not make recovery impossible. ``.env``, ``secrets.toml`` and ``var/`` are never
included: only the files named below are.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAGE = ROOT / "build" / "share"
DIST = ROOT / "dist"
NAME = "RealRole"

# Streamlit needs a script on disk; this one only starts the compiled page.
PAGE = """\
import importlib.util
exec(importlib.util.find_spec("realrole_ui").loader.get_code("realrole_ui"), globals())
"""

LAUNCHER = '''\
import os, socket, sys, threading, time, urllib.request, webbrowser
from pathlib import Path

HOME = Path(sys.executable).resolve().parent
BUNDLE = Path(sys._MEIPASS)

from dotenv import load_dotenv
load_dotenv(HOME / "settings.txt", encoding="utf-8-sig")
os.environ["DATA_DIR"] = str(HOME / "my-data")
os.chdir(BUNDLE)


def free_port():
    for port in range(8501, 8600):
        # Windows lets two programs bind one port, so also check nobody answers.
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("No free port found.")


def open_when_ready(url):
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "/_stcore/health", timeout=2)
            break
        except OSError:
            time.sleep(0.5)
    if not os.getenv("NO_BROWSER"):
        webbrowser.open(url)


if __name__ == "__main__":
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    print(f"RealRole is starting at {url}\\nKeep this window open. Close it to stop the app.", flush=True)
    threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    from streamlit.web import cli
    sys.argv = ["streamlit", "run", str(BUNDLE / "page.py"), "--global.developmentMode=false",
                f"--server.port={port}", "--server.address=127.0.0.1", "--server.headless=true",
                "--server.fileWatcherType=none"]
    sys.exit(cli.main())
'''

SETTINGS = """\
# Paste your own free Groq key after the = sign (get one at https://console.groq.com).
# Or leave it blank and type the key in the app's left pane each time.
GROQ_API_KEY=
"""

READ_ME = """\
REALROLE - TEST VERSION (Windows)

1. Extract the whole ZIP first. Don't run the app from inside the ZIP.
2. Get a free Groq key at https://console.groq.com. Open settings.txt and paste
   it after GROQ_API_KEY=, then save.
3. Double-click RealRole.exe. Your browser opens in a short while.
   Windows may show "Windows protected your PC", because this test version isn't
   signed. If you trust the person who sent it, choose More info > Run anyway.
4. In the left pane, enter your Preferred location. Then upload your resume
   and start a search. A search can take 5 to 8 minutes on a free Groq key.
5. To stop, close the black window.

Your resume's text is sent to Groq for analysis. Your saved profile and
applications stay on this PC, in the my-data folder. Delete it to remove them.
"""


def stage_source(source: Path, target: Path) -> None:
    """Copy a module without its comments and docstrings."""
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                node.body = node.body[1:] or [ast.Pass()]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(ast.unparse(tree), encoding="utf-8")


def main() -> None:
    shutil.rmtree(STAGE, ignore_errors=True)
    stage_source(ROOT / "app.py", STAGE / "realrole_ui.py")
    stage_source(ROOT / "config.py", STAGE / "config.py")
    modules = ["realrole_ui", "config"]
    for package in ("core", "utils"):
        for path in (ROOT / package).rglob("*.py"):
            relative = path.relative_to(ROOT)
            if "scrapers" in relative.parts:  # legacy, never enabled here
                continue
            stage_source(path, STAGE / relative)
            modules.append(".".join(relative.with_suffix("").parts).removesuffix(".__init__"))
    (STAGE / "page.py").write_text(PAGE, encoding="utf-8")
    (STAGE / "launcher.py").write_text(LAUNCHER, encoding="utf-8")

    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
        "--name", NAME, "--paths", str(STAGE), "--specpath", str(STAGE),
        "--workpath", str(STAGE / "work"), "--distpath", str(DIST),
        "--collect-all", "streamlit", "--collect-submodules", "uvicorn",
        "--exclude-module", "core.scrapers", "--exclude-module", "tkinter",
        "--add-data", f"{STAGE / 'page.py'};.",
        "--add-data", f"{ROOT / 'data'};data",
        "--add-data", f"{ROOT / '.streamlit' / 'config.toml'};.streamlit",
    ]
    for module in modules:
        command += ["--hidden-import", module]
    subprocess.run([*command, str(STAGE / "launcher.py")], check=True, cwd=STAGE)

    out = DIST / NAME
    (out / "settings.txt").write_text(SETTINGS, encoding="utf-8")
    (out / "READ ME FIRST.txt").write_text(READ_ME, encoding="utf-8")
    private = [p for p in out.rglob("*") if p.name in {".env", "secrets.toml", "app.db"}]
    if private:
        raise SystemExit(f"Private files found in the build: {private}")
    archive = shutil.make_archive(str(DIST / NAME), "zip", DIST, NAME)
    print(f"Built {out}\nBuilt {archive}")


if __name__ == "__main__":
    main()
