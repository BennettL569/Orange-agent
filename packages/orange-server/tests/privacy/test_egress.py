"""CI egress assertion (plan §5.18 "CI 里有一项出网断言测试：只允许访问你配置过的模型 Provider 和文献 API").

``test_demo_flow_stays_inside_the_allowlist`` runs ``egress_flow.py`` in a **fresh interpreter** with a
temporary ``ORANGE_HOME``, demo runtime and no proxy variables: the egress guard
(:mod:`orange_core.testing_egress`) is installed before any Orange or third-party import, the real server
app starts with jobs enabled (DBOS), and the flow covers an exploration, a verification, knowledge-base
indexing and search, the doctor, the data-flow report and the demo chat. The test fails if anything
tried to reach a host outside :func:`~orange_core.privacy.dataflow.egress_allowlist` — and checks the
flow really ran, so it cannot pass vacuously.

Limits (docs/dev/PRIVACY.md): Python sockets only; native code (LanceDB's Rust core) is covered by
``packages/orange-core/tests/kb/test_telemetry.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from orange_core.config import AppConfig, ProjectConfig, ProviderConfig
from orange_core.privacy.dataflow import egress_allowlist

FLOW = Path(__file__).with_name("egress_flow.py")
_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy")


def _env(home: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.lower() not in _PROXY_VARS and not k.startswith("ORANGE_SECRET_")
    }
    env.update(
        {
            "ORANGE_HOME": str(home),
            "ORANGE_RUNTIME": "demo",
            "ORANGE_SECRETS_BACKEND": "memory",
            "ORANGE_DOCKER": "off",
            "ORANGE_UV": "off",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def test_demo_flow_stays_inside_the_allowlist(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    out = tmp_path / "egress.json"
    proc = subprocess.run(
        [sys.executable, str(FLOW), str(out), str(tmp_path)],
        env=_env(home),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert out.exists(), f"the flow wrote no result\nstdout:\n{proc.stdout[-3000:]}\nstderr:\n{proc.stderr[-3000:]}"
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["ok"], result.get("error")

    # the flow really happened
    assert result["explore_state"] == "completed", result
    assert result["points"] > 0
    assert result["verify_state"] in ("completed", "paused"), result
    assert result["kb_hits"] >= 1
    assert result["doctor_status"] == 200 and result["dataflow_entries"] > 0
    assert result["chat_finished"] and result["chat_events"] > 2

    # nothing tried to leave the machine outside the configured allow-list
    allow = set(result["allowlist"])
    outside = [a for a in result["attempts"] if a["host"] not in allow]
    assert not outside, f"egress outside the allow-list {sorted(allow)}: {outside}"


def test_allowlist_is_exactly_the_configured_hosts() -> None:
    """A cloud provider plus the default ``keywords_only`` literature: exactly those hosts."""
    app = AppConfig(
        providers={
            "deepseek": ProviderConfig(kind="openai-compatible", preset="deepseek"),
            "ollama": ProviderConfig(kind="local", preset="ollama"),
        }
    )
    project = ProjectConfig()
    assert egress_allowlist(app, project) == {
        "api.deepseek.com",  # not the local Ollama server: loopback is never egress
        # the default search sources
        "api.openalex.org",
        "api.crossref.org",
        "export.arxiv.org",
        "sparql.dblp.org",
        "api2.openreview.net",
        "www.ebi.ac.uk",
        # the identifier helpers (Unpaywall only with a contact e-mail)
        "doi.org",
        "api.datacite.org",
        "api.opencitations.net",
    }
    project.literature.external_search = "off"
    assert egress_allowlist(app, project) == {"api.deepseek.com"}
