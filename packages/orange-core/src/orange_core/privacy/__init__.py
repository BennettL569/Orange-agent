"""Privacy (plan §5.18): what leaves this computer, and local crash reports.

* :mod:`orange_core.privacy.dataflow` — the data-flow registry: every feature that can contact
  something outside this computer, the hosts it contacts, what it sends and when, given the current
  configuration (``GET /api/privacy/dataflow``, ``orange privacy dataflow``, the web Privacy section),
  and the egress allow-list the CI egress test checks against.
* :mod:`orange_core.privacy.crash` — opt-in crash reports that stay on this computer and never contain
  prompts, research content, file paths or error messages.

Developer documentation: ``docs/dev/PRIVACY.md``.
"""

from __future__ import annotations
