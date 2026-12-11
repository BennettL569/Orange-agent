"""Cross-process safety of the event log lock (file lock), using real subprocesses."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest
from orange_core.workspace import open_workspace

CHILD = textwrap.dedent(
    """
    import sys
    from orange_core.events import Actor, NewEvent
    from orange_core.workspace import open_workspace

    ws = open_workspace(sys.argv[1], register=False)
    for _ in range(int(sys.argv[2])):
        with ws.transaction():
            pid = ws.allocate_display_id("P")
            ws.commit(NewEvent(type="point.created", actor=Actor.system(sys.argv[3]), subject=pid,
                               data={"display_id": pid,
                                     "point": {"origin": "agent", "status": "candidate", "title": "T"}}))
    ws.close()
    """
)


@pytest.mark.slow
def test_processes_never_duplicate_seq_or_display_ids(workspace, orange_home):
    per_process, n_procs = 25, 3
    env = {**os.environ, "ORANGE_HOME": str(orange_home)}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", CHILD, str(workspace.root), str(per_process), f"proc{i}"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for i in range(n_procs)
    ]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode()
    ws = open_workspace(workspace.root)
    events = ws.events.read_all()
    total = per_process * n_procs
    assert [e.seq for e in events] == list(range(1, total + 2))
    display_ids = [e.subject for e in events if e.type == "point.created"]
    assert sorted(display_ids) == [f"P{i:04d}" for i in range(1, total + 1)]
    assert ws.state.counters["P"] == total
    ws.close()
