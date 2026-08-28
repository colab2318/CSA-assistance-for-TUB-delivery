"""Desktop launcher for the CSA TUB Assistant.

Starts the bundled FastAPI backend (which also serves the built React UI under
webapp/static), opens the default browser to it, and keeps the process alive
until the console window is closed.

This is what PyInstaller bundles into TUBAssistant.exe.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def _find_free_port(preferred: int = 8765) -> int:
    for port in (preferred, 8766, 8767, 8768, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 0


def _load_env_file() -> None:
    """Load a .env located next to the executable (so users can edit it)."""
    exe_dir = (
        Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else Path(__file__).parent
    )
    base = Path(getattr(sys, "_MEIPASS", exe_dir))
    for candidate in (exe_dir / ".env", base / ".env"):
        if candidate.is_file():
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            return


def main() -> None:
    _load_env_file()
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}/"

    # Defer imports until after env is set so dotenv overrides take effect.
    import uvicorn
    from webapp.main import app  # noqa: F401  (ensures the static mount runs)

    def _open_browser() -> None:
        time.sleep(1.2)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open_browser, daemon=True).start()

    print("=" * 60)
    print(" CSA TUB Assistant")
    print(f"  Open in browser: {url}")
    print("  Close this window to stop the app.")
    print("=" * 60)

    uvicorn.run("webapp.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
