"""End-to-end flow under the egress guard, run by ``test_egress.py`` in a fresh interpreter.

``python egress_flow.py <out.json> <workdir>`` — the guard is installed **before** any Orange or
third-party module is imported (telemetry a dependency starts at import time is caught), then the
real server app runs with jobs enabled in demo mode (``ORANGE_RUNTIME=demo``; ``create_app`` applies
the privacy environment and the lifespan launches DBOS) and the flow below goes through the HTTP API.
The result (attempts, the configuration's allow-list, what the flow did) is written as JSON.

Not a test module (no ``test_`` prefix): pytest never imports it.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from orange_core.testing_egress import EgressGuard  # noqa: E402 - stdlib-only module, imported first

GUARD = EgressGuard().install()

import asyncio  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

DIRECTION = "Machine learning surrogates for fatigue crack growth in composite laminates."


async def _drive(client: Any, ws: str, jid: str, limit_s: float = 45.0) -> dict[str, Any]:
    """Answer every blocking question (first option) until the job reaches a final state."""
    deadline = time.monotonic() + limit_s
    job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = (await client.get(f"/api/workspaces/{ws}/jobs/{jid}")).json()
        if job.get("state") in ("completed", "failed", "cancelled", "paused"):
            return job
        questions = (await client.get(f"/api/workspaces/{ws}/questions", params={"status": "open"})).json()
        for q in questions.get("items", []):
            if not q.get("blocking"):
                continue
            body: dict[str, Any] = {"answer": q["options"][0] if q.get("options") else "Use your judgement."}
            if q.get("options"):
                body["option_index"] = 0
            await client.post(f"/api/workspaces/{ws}/questions/{q['id']}/answer", json=body)
        await asyncio.sleep(0.05)
    raise AssertionError(f"job {jid} did not finish: {job}")


async def flow(workdir: Path) -> dict[str, Any]:
    import httpx
    from orange_core.paths import orange_home
    from orange_server.app import create_app
    from orange_server.settings import ServerSettings

    settings = ServerSettings(
        port=8765, home=orange_home(), web_root=workdir / "web", runtime_mode="demo", dbos_enabled=True
    )
    app = create_app(settings, enable_jobs=True)
    app.state.orange.extras["dbos_polling_interval_s"] = 0.02
    app.state.orange.extras["kb_watch"] = False
    out: dict[str, Any] = {}
    lifespan = app.router.lifespan_context(app)
    await lifespan.__aenter__()
    try:
        token = app.state.orange.auth.token
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8765",
            headers={"Authorization": f"Bearer {token}", "X-Orange-Client": "cli"},
            timeout=30.0,
        ) as client:
            r = await client.post(
                "/api/workspaces", json={"path": str(workdir / "proj"), "init": True, "name": "Egress"}
            )
            assert r.status_code in (200, 201), r.text
            ws = r.json()["id"]
            rev = (await client.get(f"/api/workspaces/{ws}/direction")).json().get("revision", 0)
            r = await client.put(f"/api/workspaces/{ws}/direction", json={"text": DIRECTION, "revision": rev})
            assert r.status_code == 200, r.text

            # an exploration to the end
            r = await client.post(
                f"/api/workspaces/{ws}/jobs",
                json={
                    "kind": "explore",
                    "params": {"max_rounds": 1, "hours": 1, "budget": 20, "depth": "quick", "prevent_sleep": False},
                },
            )
            assert r.status_code == 202, r.text
            explore = await _drive(client, ws, r.json()["id"])
            out["explore_state"] = explore["state"]
            points = (await client.get(f"/api/workspaces/{ws}/points", params={"archived": "false"})).json()["items"]
            out["points"] = len(points)

            # a verification of one point
            if points:
                r = await client.post(
                    f"/api/workspaces/{ws}/jobs", json={"kind": "verify", "params": {"point_ids": [points[0]["id"]]}}
                )
                assert r.status_code == 202, r.text
                out["verify_state"] = (await _drive(client, ws, r.json()["id"]))["state"]

            # the knowledge base: add a file, index it, search it
            notes = workdir / "notes" / "crack-growth.md"
            notes.parent.mkdir(parents=True, exist_ok=True)
            notes.write_text(
                "# Paris law\n\nFatigue crack growth rate da/dN follows a power law of the stress intensity range.\n",
                encoding="utf-8",
            )
            r = await client.post(
                "/api/kb", json={"path": str(notes), "workspace": ws, "scope": "project", "kind": "files"}
            )
            assert r.status_code == 201, r.text
            r = await client.post("/api/kb/refresh", json={"workspace": ws, "wait": True})
            assert r.status_code == 200, r.text
            hits = await app.state.orange.workspaces.get(ws).kb.search("crack growth power law", k=3)
            out["kb_hits"] = len(hits)

            r = await client.get("/api/doctor")
            out["doctor_status"] = r.status_code
            r = await client.get("/api/privacy/dataflow", params={"workspace": ws})
            out["dataflow_entries"] = len(r.json()["entries"]) if r.status_code == 200 else 0

            r = await client.post(
                f"/api/workspaces/{ws}/chat",
                json={
                    "threadId": "egress",
                    "runId": "run-1",
                    "state": {},
                    "messages": [{"id": "u1", "role": "user", "content": "What do we have so far?"}],
                    "tools": [],
                    "context": [],
                    "forwardedProps": {},
                },
                headers={"Accept": "text/event-stream"},
            )
            out["chat_events"] = sum(1 for line in r.text.splitlines() if line.startswith("data: "))
            out["chat_finished"] = "RUN_FINISHED" in r.text

            from orange_core.privacy.dataflow import egress_allowlist

            ow = app.state.orange.workspaces.get(ws)
            out["allowlist"] = sorted(egress_allowlist(app.state.orange.app_config, ow.workspace.config))
    finally:
        await lifespan.__aexit__(None, None, None)
    return out


def main() -> int:
    out_path, workdir = Path(sys.argv[1]), Path(sys.argv[2])
    result: dict[str, Any] = {}
    try:
        result = asyncio.run(flow(workdir))
        result["ok"] = True
    except BaseException:
        result["ok"] = False
        result["error"] = traceback.format_exc()[-4000:]
    result["attempts"] = [a.to_json() for a in GUARD.attempts]
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
