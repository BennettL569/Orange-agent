"""Compute servers, run import / list / mark and self-hosted model servers over the REST API."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import load_app_config
from orange_core.events import Actor
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.shared_types import Dimension, RigorItem
from orange_core.workspace import ARTIFACTS_GITIGNORE_LINE

PROBE = """orange-probe-begin 1
uname Linux x86_64
python Python 3.11.9
nproc 32
meminfo MemTotal: 263856428 kB
gpu NVIDIA H100 80GB HBM3, 81559 MiB, 550.90.07
orange-probe-end
"""


@pytest.fixture
def fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    out = tmp_path / "probe.txt"
    out.write_text(PROBE, encoding="utf-8")
    script = bindir / "ssh"
    script.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$@" > "{tmp_path}/argv.txt"\ncat >/dev/null\ncat "{out}"\n', "utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return tmp_path


GPU = {
    "host": "gpu-box.lab.example.org",
    "user": "alice",
    "port": 2222,
    "jump_host": "alice@bastion.example.org",
    "remote_workdir": "/scratch/alice",
    "label": "Lab H100",
}


def test_compute_backends_crud(api: Any, err: Any, state: Any) -> None:
    listed = api.get("/api/compute/backends").json()
    assert [b["id"] for b in listed["items"]] == ["local"]
    assert listed["items"][0]["builtin"] and listed["items"][0]["execution"] == "planned"
    assert {k["kind"] for k in listed["kinds"]} >= {"local", "ssh"}

    saved = api.put("/api/compute/backends/gpu", GPU)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (
        body["id"] == "gpu" and body["kind"] == "ssh" and body["host"] == GPU["host"] and body["configured"]
    )
    cfg = load_app_config().compute.backends["gpu"]
    assert cfg.port == 2222 and cfg.jump_host == "alice@bastion.example.org"
    assert state.app_config.compute.backends["gpu"].user == "alice"

    err(api.put("/api/compute/backends/gpu", {**GPU, "replace": False}), 409, "compute.backend_exists")
    err(api.put("/api/compute/backends/local", GPU), 422, "compute.builtin_backend")
    bad = err(
        api.put("/api/compute/backends/gpu2", {"host": "-oProxyCommand=x"}), 422, "compute.invalid_backend"
    )
    assert bad["details"]["field"] == "host"
    err(api.put("/api/compute/backends/gpu2", {"host": "x", "kind": "slurm"}), 422, "compute.unknown_kind")
    err(api.put("/api/compute/backends/gpu2", {"host": "x", "password": "p"}), 422, "validation_failed")
    err(api.put("/api/compute/backends/Bad", {"host": "x"}), 422, "compute.invalid_backend")

    assert api.delete("/api/compute/backends/gpu").status_code == 204
    assert "gpu" not in load_app_config().compute.backends
    err(api.delete("/api/compute/backends/gpu"), 404, "compute.backend_not_found")
    err(api.delete("/api/compute/backends/local"), 422, "compute.builtin_backend")


def test_compute_via_app_config_patch_is_validated(api: Any, err: Any) -> None:
    ok = api.patch("/api/config", {"compute": {"backends": {"lab": {"host": "lab-ws"}}}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["compute"]["backends"]["lab"]["host"] == "lab-ws"
    err(api.patch("/api/config", {"compute": {"backends": {"x": {"host": "a b"}}}}), 422, "config.invalid")
    err(
        api.patch("/api/config", {"compute": {"backends": {"x": {"host": "h", "password": "p"}}}}),
        422,
        "config.secret_not_allowed",
    )


def test_compute_test_ssh_and_local(api: Any, fake_ssh: Path, err: Any) -> None:
    api.put("/api/compute/backends/gpu", GPU)
    report = api.post("/api/compute/backends/gpu/test").json()
    assert report["ok"] and report["cpus"] == 32 and report["gpus"][0]["name"] == "NVIDIA H100 80GB HBM3"
    assert (
        report["details"]["ssh_command"]
        == "ssh -p 2222 -J alice@bastion.example.org alice@gpu-box.lab.example.org"
    )
    argv = (fake_ssh / "argv.txt").read_text(encoding="utf-8").splitlines()
    assert "BatchMode=yes" in argv and "--" in argv and not any("StrictHostKeyChecking" in a for a in argv)
    # the jump hop is built by Orange, so it gets BatchMode and a connect timeout too
    proxy = next(a for a in argv if a.startswith("ProxyCommand="))
    assert "-J" not in argv and "BatchMode=yes" in proxy and "ConnectTimeout=10" in proxy
    local = api.post("/api/compute/backends/local/test").json()
    assert local["ok"] and local["backend_id"] == "local"
    err(api.post("/api/compute/backends/nope/test"), 404, "compute.backend_not_found")


def test_compute_test_reports_ssh_failures_as_results(
    api: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "bin2"
    bindir.mkdir()
    script = bindir / "ssh"
    script.write_text(
        "#!/bin/sh\ncat >/dev/null\necho 'Host key verification failed.' >&2\nexit 255\n", "utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    api.put("/api/compute/backends/gpu", {"host": "gpu-box"})
    res = api.post("/api/compute/backends/gpu/test")
    assert res.status_code == 200
    report = res.json()
    assert not report["ok"] and report["code"] == "compute.ssh_host_key_unknown"
    assert report["details"]["ssh_command"] == "ssh gpu-box"


def test_project_default_backend(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    api.put("/api/compute/backends/gpu", GPU)
    res = api.put(f"/api/workspaces/{ws_id}/compute/default", {"backend": "gpu"})
    assert res.status_code == 200 and res.json() == {"default": "gpu"}
    assert ow.workspace.config.executors.default == "gpu"
    listed = api.get("/api/compute/backends", params={"workspace": ws_id}).json()
    assert listed["default"] == "gpu"
    assert [b["is_default"] for b in listed["items"]] == [False, True]
    err(
        api.put(f"/api/workspaces/{ws_id}/compute/default", {"backend": "nope"}),
        404,
        "compute.backend_not_found",
    )
    assert api.put(f"/api/workspaces/{ws_id}/compute/default", {"backend": "local"}).json() == {
        "default": "local"
    }


# --- runs ---------------------------------------------------------------------------------------


def _source(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "run.json").write_text(json.dumps({"seed": 1, "exit_code": 0}), "utf-8")
    (root / "metrics.jsonl").write_text('{"step": 1, "acc": 0.5}\n{"step": 2, "acc": 0.75}\n', "utf-8")
    (root / "stdout.log").write_text("done\n", "utf-8")
    return root


def test_run_import_list_detail_mark(api: Any, ws_id: str, ow: Any, tmp_path: Path, err: Any) -> None:
    api.put("/api/compute/backends/gpu", GPU)
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Rank matters"}).json()
    src = _source(tmp_path / "downloads" / "run-1")
    res = api.post(
        f"/api/workspaces/{ws_id}/runs:import",
        {
            "path": str(src),
            "title": "Rank sweep",
            "point": point["id"],
            "backend": "gpu",
            "mark": "for_paper",
        },
    )
    assert res.status_code == 201, res.text
    out = res.json()
    run = out["run"]
    assert out["experiment_created"] and out["experiment"]["id"] == "E0001" and out["ledger_entries"] == 1
    assert run["id"] == "R0001" and run["point_id"] == point["id"] and run["mark"] == "for_paper"
    assert (
        run["backend_id"] == "gpu" and run["backend_host"] == GPU["host"] and run["provenance"] == "partial"
    )
    assert "contract_sha256" not in run["missing_provenance"] and "git_commit" in run["missing_provenance"]
    assert run["citable"] and run["metrics"] == {"acc": 0.75}
    assert ARTIFACTS_GITIGNORE_LINE in (ow.workspace.root / ".gitignore").read_text(encoding="utf-8")

    runs = api.get(f"/api/workspaces/{ws_id}/runs", params={"point": point["id"]}).json()
    assert [r["id"] for r in runs["items"]] == ["R0001"] and runs["total"] == 1
    assert api.get(f"/api/workspaces/{ws_id}/runs", params={"mark": "void"}).json()["items"] == []
    exps = api.get(f"/api/workspaces/{ws_id}/experiments").json()["items"]
    assert exps[0]["id"] == "E0001" and exps[0]["runs"] == 1 and exps[0]["title"] == "Rank sweep"

    detail = api.get(f"/api/workspaces/{ws_id}/runs/R0001").json()
    assert detail["record"]["run_id"] == "R0001" and detail["record"]["provenance_status"] == "partial"
    assert "contract_sha256" not in detail["record"]["missing_provenance"]
    assert "git_commit" in detail["record"]["missing_provenance"]
    assert [e["value"] for e in detail["ledger"]] == [0.75]
    err(api.get(f"/api/workspaces/{ws_id}/runs/R0099"), 404, "run.not_found")

    err(
        api.post(f"/api/workspaces/{ws_id}/runs/R0001/mark", {"mark": "void"}),
        422,
        "run.void_reason_required",
    )
    voided = api.post(f"/api/workspaces/{ws_id}/runs/R0001/mark", {"mark": "void", "reason": "bug in eval"})
    assert voided.status_code == 200 and voided.json()["mark"] == "void" and not voided.json()["citable"]
    err(api.post(f"/api/workspaces/{ws_id}/runs/R0001/mark", {"mark": "for_paper"}), 409, "run.void_final")
    err(api.post(f"/api/workspaces/{ws_id}/runs/R0001/mark", {"mark": "maybe"}), 422, "run.invalid_mark")


def test_run_import_errors(api: Any, ws_id: str, tmp_path: Path, err: Any) -> None:
    url = f"/api/workspaces/{ws_id}/runs:import"
    bad = err(api.post(url, {"path": "relative/dir"}), 422, "run.import_path_invalid")
    assert bad["details"]["reason"] == "not_absolute"
    err(api.post(url, {"path": str(tmp_path / "missing")}), 422, "run.import_path_invalid")
    src = _source(tmp_path / "evil")
    os.symlink("/etc/hosts", src / "hosts")
    err(api.post(url, {"path": str(src)}), 422, "run.import_symlink_escape")
    err(
        api.post(url, {"path": str(_source(tmp_path / "ok")), "backend": "nope"}),
        404,
        "compute.backend_not_found",
    )
    err(
        api.post(url, {"path": str(_source(tmp_path / "ok2")), "experiment": "E0042"}),
        404,
        "experiment.not_found",
    )
    err(api.post(url, {"path": str(_source(tmp_path / "ok3")), "mark": "void"}), 422, "validation_failed")
    assert api.get(f"/api/workspaces/{ws_id}/runs").json()["items"] == []


# --- self-hosted model servers ------------------------------------------------------------------


def test_self_hosted_model_server(api: Any, ws_id: str, err: Any) -> None:
    plain = api.post(
        "/api/providers", {"id": "shared", "kind": "local", "base_url": "http://10.0.0.9:8000/v1"}
    )
    assert plain.status_code == 201, plain.text
    assert plain.json()["locality"] == "remote" and not plain.json()["local"]
    own = api.post(
        "/api/providers",
        {
            "id": "lab",
            "kind": "local",
            "base_url": "http://gpu-box:8000/v1",
            "self_hosted": True,
            "api_key": "vllm-key-123",
        },
    )
    assert own.status_code == 201, own.text
    info = own.json()
    assert info["locality"] == "own_server" and info["server_host"] == "gpu-box" and info["local"]
    assert info["self_hosted"] and info["key_present"] and "vllm-key-123" not in own.text
    assert load_app_config().providers["lab"].self_hosted is True

    # [privacy] local_models_only accepts the flagged server only
    api.patch(f"/api/workspaces/{ws_id}/config", {"privacy": {"local_models_only": True}})
    routed = api.put(
        "/api/models/routing",
        {"scope": "project", "workspace": ws_id, "roles": {"explorer": "lab:qwen3-32b"}},
    )
    assert routed.status_code == 200, routed.text
    explorer = next(r for r in routed.json()["roles"] if r["role"] == "explorer")
    assert explorer["model"] == "lab:qwen3-32b" and explorer["warnings"] == []
    refused = api.put(
        "/api/models/routing",
        {"scope": "project", "workspace": ws_id, "roles": {"explorer": "shared:qwen3-32b"}},
    ).json()
    explorer = next(r for r in refused["roles"] if r["role"] == "explorer")
    assert explorer["model"] is None and [w["code"] for w in explorer["warnings"]] == [
        "errors.models.local_only"
    ]

    flipped = api.put("/api/providers/shared/self_hosted", {"self_hosted": True}).json()
    assert flipped["locality"] == "own_server" and flipped["server_host"] == "10.0.0.9"
    off = api.put("/api/providers/lab/self_hosted", {"self_hosted": False}).json()
    assert off["locality"] == "remote"
    vendor = err(
        api.post(
            "/api/providers",
            {
                "id": "fake",
                "kind": "openai-compatible",
                "base_url": "https://api.deepseek.com",
                "self_hosted": True,
                "api_key": "k-123456",
            },
        ),
        422,
        "models.self_hosted_invalid",
    )
    assert vendor["details"]["reason"] == "vendor_host"
    err(api.put("/api/providers/nope/self_hosted", {"self_hosted": True}), 404, "models.provider_not_found")


def test_run_import_duplicates_and_odd_folders(api: Any, ws_id: str, tmp_path: Path, err: Any) -> None:
    url = f"/api/workspaces/{ws_id}/runs:import"
    src = _source(tmp_path / "retry")
    assert api.post(url, {"path": str(src)}).status_code == 201
    dup = err(api.post(url, {"path": str(src)}), 409, "run.already_imported")
    assert dup["details"] == {"run": "R0001", "experiment": "E0001"}
    again = api.post(url, {"path": str(src), "allow_duplicate": True})
    assert again.status_code == 201 and "duplicate_of:R0001" in again.json()["warnings"]
    # values that used to crash the import (HTTP 500) are warnings now
    odd = _source(tmp_path / "odd")
    (odd / "run.json").write_text(json.dumps({"notes": "n" * 30_000, "command": ["x"] * 5000}), "utf-8")
    (odd / "x.txt").write_text("root", "utf-8")
    (odd / "artifacts").mkdir()
    (odd / "artifacts" / "x.txt").write_text("artifact", "utf-8")
    res = api.post(url, {"path": str(odd)})
    assert res.status_code == 201, res.text
    warnings = res.json()["warnings"]
    assert {"notes_truncated", "invalid_field:command", "renamed:artifacts/_renamed/x.txt"} <= set(warnings)
    # a filter that is not an id is an error, not "every run without a point"
    err(api.get(f"/api/workspaces/{ws_id}/runs", params={"point": "garbage"}), 404, "experiment.point_not_found")
    assert api.get(f"/api/workspaces/{ws_id}/runs", params={"point": "P0099"}).json()["items"] == []


def test_self_hosted_flag_follows_the_host(api: Any, err: Any) -> None:
    own = api.post(
        "/api/providers",
        {"id": "lab", "kind": "openai-compatible", "base_url": "https://llm.my-lab.org/v1", "self_hosted": True},
    ).json()
    assert own["locality"] == "own_server" and own["self_hosted_issue"] is None
    assert load_app_config().providers["lab"].self_hosted_host == "llm.my-lab.org"
    # repointing the URL through PATCH /config keeps the flag, but it no longer counts
    api.patch("/api/config", {"providers": {"lab": {"base_url": "https://api.groq.com/openai/v1"}}})
    lab = next(p for p in api.get("/api/providers").json()["items"] if p["id"] == "lab")
    assert lab["locality"] == "remote" and not lab["local"] and lab["self_hosted_issue"] == "stale"
    assert lab["server_host"] is None and lab["can_self_host"]
    # plain http across the internet cannot be marked as your own server
    api.post("/api/providers", {"id": "pub", "kind": "local", "base_url": "http://8.8.8.8:8000/v1"})
    refused = err(api.put("/api/providers/pub/self_hosted", {"self_hosted": True}), 422, "models.self_hosted_invalid")
    assert refused["details"]["reason"] == "plain_http_public"
    # a lab server added from the vLLM preset can be marked (the web offers the toggle)
    added = api.post("/api/providers", {"id": "vllm", "preset": "vllm", "base_url": "http://gpu-box:8000/v1"})
    assert added.status_code == 201, added.text
    vllm = next(p for p in api.get("/api/providers").json()["items"] if p["id"] == "vllm")
    assert vllm["preset"] == "vllm" and vllm["can_self_host"] and vllm["locality"] == "remote"


# --- voiding a run used as evidence (design §5, test 25) --------------------------------------------


def _evidence_run(ow: Any, tmp_path: Path, name: str, value: float, seed: int, pid: str) -> str:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (src / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
    )
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return str(ow.experiments.import_run(src, point_id=pid).run.id)


def test_void_run_updates_the_evidence_conclusion_in_the_same_transaction(
    api: Any, ws_id: str, ow: Any, tmp_path: Path
) -> None:
    svc = ow.points
    pid = svc.add_user_point("Evidence idea", actor=Actor.user()).id
    if svc.get(pid).status.value == "unverified":
        svc.transition(pid, "request_verify")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "verified", evidence_type="reasoning", upgrade_experiment="Run it.")
    judges = [{"provider": f"p{i}", "model": "m", "family": f"f{i}", "value": 4.0} for i in (1, 2, 3)]
    svc.record_scores(
        pid,
        {
            d: {"value": 4.0, "evidence": ["10.1234/example"], "judges": judges, "judge_spread": 0.0}
            for d in "NSFVC"
        },
    )
    mids = [_evidence_run(ow, tmp_path, f"m{i}", 0.9 + 0.05 * i, i, pid) for i in range(1, 4)]
    bids = [_evidence_run(ow, tmp_path, f"b{i}", 0.5 + 0.05 * i, i, pid) for i in range(1, 4)]
    svc.record_evidence(
        pid,
        EvidenceRequest(
            metric="acc", better="higher", method=mids, baseline=bids,
            rigor={item: True for item in RigorItem},
        ),
    )
    before = svc.get(pid)
    assert before.experiment_evidence.valid and before.experiment_evidence.passes
    assert before.conclusion.value.value == "recommend"
    assert before.scores[Dimension.E].value == 3.0

    # void a used run through the route: the conclusion changes with the mark, in one transaction
    voided = api.post(f"/api/workspaces/{ws_id}/runs/{mids[0]}/mark", {"mark": "void", "reason": "bug"})
    assert voided.status_code == 200, voided.text
    after = svc.get(pid)
    assert not after.experiment_evidence.valid
    assert after.experiment_evidence.void_runs == [mids[0]]
    assert Dimension.E not in after.scores
    assert after.conclusion.reason_key == "points.reason.evidence_void"
    assert after.conclusion.value.value == "doable_with_gaps"
    assert after.conclusion.next_step_key == "points.next_step.record_evidence"
    assert after.flags.stale and "evidence_run_void" in after.flags.stale_reasons
    # the REST detail agrees without any further refresh call
    detail = api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()
    assert detail["experiment_evidence"]["valid"] is False
    assert detail["conclusion"]["reason_key"] == "points.reason.evidence_void"
    # the mark and the conclusion are one batch: run.marked immediately followed by point.concluded
    types = [e.type for e in ow.workspace.events.iter_events()]
    assert types[-2:] == ["run.marked", "point.concluded"]
