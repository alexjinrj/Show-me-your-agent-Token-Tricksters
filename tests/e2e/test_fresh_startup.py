"""End-to-end startup smoke test verifying fresh DB seeding, 3-page SPA, and core APIs."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen


def test_fresh_startup_smoke_without_llm() -> None:
    """Boot a clean uvicorn server against an empty temp SQLite DB and verify all 3 pages' APIs."""

    root = Path(__file__).resolve().parents[2]

    # Step 1: Allocate a free ephemeral port on loopback so parallel tests never collide.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    # Step 2: Build an isolated environment stripped of caller BC_* / OPENAI_* variables.
    with tempfile.TemporaryDirectory(prefix="business-coordinator-check-") as temporary:
        env = dict(os.environ)
        for name in tuple(env):
            if name.startswith("BC_") or name.startswith("OPENAI_"):
                env.pop(name)
        env["BC_DB_PATH"] = str(Path(temporary) / "fresh.db")
        # Override key to empty string so local .env does not enable live LLM during offline E2E.
        env["OPENAI_API_KEY"] = ""
        env["BC_VALIDATE_LLM_ON_STARTUP"] = "0"
        src_path = str(root / "src")
        env["PYTHONPATH"] = (
            f"{src_path}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_path
        )

        # Step 3: Launch the real FastAPI ASGI server as a subprocess and wait for /healthz.
        log_path = Path(temporary) / "server.log"
        with log_path.open("w+") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "api.main:app",
                    "--app-dir",
                    "src",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:

                def read(path: str) -> bytes:
                    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as response:
                        assert response.status == 200, path
                        return bytes(response.read())

                def data(path: str) -> dict[str, Any]:
                    return dict(json.loads(read(path)))

                deadline = time.monotonic() + 60
                while True:
                    try:
                        read("/healthz")
                        break
                    except (URLError, TimeoutError):
                        if process.poll() is not None or time.monotonic() > deadline:
                            log.seek(0)
                            raise RuntimeError(f"Server failed to start:\n{log.read()}") from None
                        time.sleep(0.2)

                # Step 4: Verify static SPA exposes all 3 pages (overview, operations, assistant).
                html = read("/").decode()
                for page in ("overview", "operations", "assistant"):
                    assert f'data-page="{page}"' in html
                assert 'data-page="simulation"' not in html
                assert 'data-page="crm"' not in html
                read("/app.js")
                read("/styles.css")
                snapshot = data("/api/snapshot")["manifest"]

                # Step 5: Verify Page 1 (Data & BI) and Page 2 (Process Model) APIs bind cleanly.
                overview = data("/api/overview")
                assert overview["snapshot_id"] == snapshot["snapshot_id"]
                assert data("/api/v1/data/tables")["schema_version"] == "data-tables-v1"
                assert len(data("/api/v1/data/schemas")["canonical_tables"]) == 8
                assert len(data("/api/processes")["processes"]) == 2
                op_model = data("/api/v1/operation-model")
                assert op_model["snapshot_id"] == snapshot["snapshot_id"]

                # Step 6: Verify Page 3 (AI Insights) status and Actual State immutability.
                assert data("/api/assistant/status")["enabled"] is False
                assert data("/api/snapshot")["manifest"]["content_hash"] == snapshot["content_hash"]
            finally:
                # Step 7: Always shut down the subprocess server cleanly before temp cleanup.
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
