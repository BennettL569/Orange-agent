"""Terminal job bookkeeping shared by workflows, control routes and recovery. No DBOS steps."""

from __future__ import annotations

import logging
from typing import Any

from orange_core.clock import utcnow

from orange_server.jobs.host import TERMINAL_STATES, JobHost
from orange_server.jobs.runtime_select import job_services

log = logging.getLogger(__name__)


def record_receipt(host: JobHost, ows: Any, job_id: str) -> None:
    """The verification receipt of a job that reached a terminal state
    (:mod:`orange_core.explore.acceptance`): its acceptance criteria checked against the workspace
    state, appended once as ``job.receipt_recorded`` (idempotency key ``<job_id>:receipt``). Outside
    the DBOS step sequence like the other bookkeeping: a replay of a finished job records nothing new.
    Never fails the job — an evaluation error is logged and recorded as a receipt with status
    ``error``."""
    from orange_core.explore.acceptance import Receipt, evaluate_receipt

    try:
        job = ows.jobs.get(job_id)
        if job.state not in TERMINAL_STATES or job.receipt is not None:
            return
        try:
            services = job_services(host.state, ows)
            receipt = evaluate_receipt(services, job)
        except Exception as exc:
            log.warning(
                "job %s: the acceptance criteria could not be checked (%s)", job_id, type(exc).__name__
            )
            receipt = Receipt(state=job.state.value, checked_at=utcnow(), status="error")
        ows.jobs.record_receipt(job_id, receipt.model_dump(mode="json"))
    except Exception:  # pragma: no cover - bookkeeping must never fail the job
        log.warning("job %s: cannot record its verification receipt", job_id, exc_info=True)
