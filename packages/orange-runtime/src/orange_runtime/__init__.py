"""Orange AgentRuntime implementation on Pydantic AI v2 + Harness.

This is the only package allowed to import ``pydantic_ai`` / ``pydantic_ai_harness`` (plan §3
principle 4, enforced by import-linter). Everything else talks to LLMs through
:class:`orange_core.runtime_api.AgentRuntime`.

Modules:

* :mod:`orange_runtime.models` - ``(ModelRef, ResolvedProvider) -> pydantic_ai Model`` (never lets an
  SDK read API keys or base URLs from the environment) and a fingerprinted model cache.
* :mod:`orange_runtime.runtime` - :class:`~orange_runtime.runtime.PydanticAIRuntime` (structured calls).
* :mod:`orange_runtime.limits` - process-wide per-provider limits for job, chat and embedding requests.
* :mod:`orange_runtime.tools` - framework-agnostic ``ToolSpec`` -> pydantic_ai ``Tool``.
* :mod:`orange_runtime.embeddings` - ``Embedder`` implementations (provider-backed and a hash fake).
* :mod:`orange_runtime.chat` / :mod:`orange_runtime.agui` / :mod:`orange_runtime.conversations` -
  the foreground chat agent, its AG-UI endpoint helper and the SQLite conversation store.
* :mod:`orange_runtime.durable` - JSON-safe step payloads for orange-server's DBOS jobs.
* :mod:`orange_runtime.testing` - FunctionModel-backed runtimes and fakes for tests.

Importing this package switches off the pydantic-ai first-run banner (it would corrupt CLI output).
"""

from __future__ import annotations

import os

# Must happen before pydantic_ai is imported anywhere in the process (ARCHITECTURE.md §9: no noise,
# no telemetry). Setting the env var also covers subprocesses started later.
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

import pydantic_ai as _pydantic_ai

_pydantic_ai.BANNER_ENABLED = False

__version__ = "0.1.0"
