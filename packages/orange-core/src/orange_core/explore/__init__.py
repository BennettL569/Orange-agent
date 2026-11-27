"""Exploration engine: direction intake, domain scan, multi-round exploration and verification.

Design: docs/dev/EXPLORE-PIPELINE.md. Public contract (used by orange-server): :mod:`.contracts`.

* :mod:`.events` — slices ``direction``, ``jobs``, ``memory``, ``report`` (``direction.*``, ``job.*``,
  ``memory.finding_added``, ``report.generated``)
* :mod:`.jobs` — :class:`~orange_core.explore.jobs.JobService` (create / state / progress / control)
* :mod:`.direction` — :class:`~orange_core.explore.direction.DirectionService` (``direction/`` files)
* :mod:`.schemas` — structured outputs of every LLM step
* :mod:`.services` — :class:`~orange_core.explore.services.ExploreServices`, ``build_services``
* :mod:`.pipelines` — ``analyze_direction_pipeline``, ``scan_pipeline``, ``explore_pipeline``,
  ``verify_pipeline``
* :mod:`.report` — the localized explore report
* :mod:`.demo` — DEMO runtime / routing / offline literature (``ORANGE_RUNTIME=demo``)
* :mod:`.testing` — job contexts for tests (auto-answering, record / replay, double execution)
"""
