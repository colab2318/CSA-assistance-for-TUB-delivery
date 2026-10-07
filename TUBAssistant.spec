# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the CSA TUB Assistant.
# Build with:  pyinstaller TUBAssistant.spec --noconfirm --clean

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

ROOT = Path(SPECPATH).resolve()
WEB_STATIC = ROOT / "webapp" / "static"
APP_DATA = ROOT / "app" / "data"

if not (WEB_STATIC / "index.html").exists():
    raise SystemExit(
        "webapp/static/index.html not found. Run 'npm run build' in web\\ first."
    )

datas = []

# Bundle the built React UI under webapp/static so FastAPI's StaticFiles mount
# resolves to the same path it does in development.
for p in WEB_STATIC.rglob("*"):
    if p.is_file():
        rel = p.parent.relative_to(ROOT)
        datas.append((str(p), str(rel)))

# Bundle the app's data YAMLs (topics map, etc.) at app/data/.
if APP_DATA.exists():
    for p in APP_DATA.rglob("*"):
        if p.is_file():
            rel = p.parent.relative_to(ROOT)
            datas.append((str(p), str(rel)))

# Data files shipped inside dependencies that ship templates / certificates.
datas += collect_data_files("uvicorn")
datas += collect_data_files("azure.identity", include_py_files=False)
datas += collect_data_files("azure.core", include_py_files=False)
datas += collect_data_files("msal", include_py_files=False)
datas += collect_data_files("certifi")
datas += collect_data_files("pptx")
datas += collect_data_files("openpyxl")

hiddenimports = []
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("uvicorn.lifespan")
hiddenimports += collect_submodules("uvicorn.loops")
hiddenimports += collect_submodules("uvicorn.protocols")
hiddenimports += collect_submodules("uvicorn.protocols.http")
hiddenimports += collect_submodules("uvicorn.protocols.websockets")
hiddenimports += collect_submodules("anyio")
hiddenimports += collect_submodules("msal")
hiddenimports += collect_submodules("msal_extensions")
hiddenimports += collect_submodules("azure.identity")
hiddenimports += collect_submodules("azure.core")
hiddenimports += collect_submodules("openai")
hiddenimports += [
    "webapp",
    "webapp.main",
    "webapp.models",
    "webapp.history",
    "webapp.jobs",
    "webapp.paths",
    "app",
    "app.auth",
    "app.aoai_client",
    "app.azure_updates",
    "app.cli",
    "app.decisions",
    "app.demo",
    "app.demo_docs",
    "app.demo_examples",
    "app.errors",
    "app.generator",
    "app.inventory",
    "app.logging_utils",
    "app.pipeline",
    "app.pptx_io",
    "app.schema",
    "app.sharepoint",
    "app.style_index",
    "app.toc",
    "app.topics",
    "sse_starlette",
    "sse_starlette.sse",
    "pymsalruntime",
]

a = Analysis(
    ["desktop.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "PIL.ImageTk"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TUBAssistant",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # keep a console so users can see logs and press Ctrl+C
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TUBAssistant",
)
