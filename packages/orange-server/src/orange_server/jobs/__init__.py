"""Durable background jobs on DBOS (plan D5, §5.5, §5.6; ARCHITECTURE.md §6).

* :mod:`.dbos_setup` - DBOS configuration / launch / shutdown (pinned version, single executor);
* :mod:`.context` - :class:`~.context.DbosJobContext`, the DBOS implementation of
  :class:`orange_core.jobs.JobContext`;
* :mod:`.workflows` - the ``@DBOS.workflow`` functions (explore, verify, scan, analyze);
* :mod:`.runner` - :func:`~.runner.jobs_lifespan`, :func:`~.runner.start_job`,
  :func:`~.runner.control_job`, answer delivery, orphan decisions, reconciliation;
* :mod:`.host` - the process-wide bridge between workflows and the server state;
* :mod:`.reminders`, :mod:`.notify`, :mod:`.keep_awake`, :mod:`.orphans`, :mod:`.runtime_select`.

Importing this package does not import DBOS; the submodules do.
"""
