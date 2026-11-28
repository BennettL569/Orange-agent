"""Regression: transient provider errors flagged by orange_runtime (details["transient"]) are retried."""

from __future__ import annotations

from orange_core.runtime_api import AgentTimeout, ModelUnavailable, OutputValidationFailed
from orange_server.jobs.context import _is_transient


def test_details_flag_is_transient() -> None:
    assert _is_transient(ModelUnavailable("429", details={"transient": True}))


def test_non_transient_errors_are_not_retried() -> None:
    assert not _is_transient(ModelUnavailable("no key", details={"transient": False}))
    assert not _is_transient(OutputValidationFailed("bad output"))
    assert not _is_transient(ValueError("boom"))


def test_timeouts_are_transient() -> None:
    assert _is_transient(AgentTimeout("slow"))
