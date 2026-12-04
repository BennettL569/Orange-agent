"""Orange component runner — executed by an optional component's OWN interpreter, never imported by Orange.

    <component>/env/bin/python -I -X utf8 orange_component_runner.py MODE --task TASK --component-dir DIR …

It uses the standard library plus the packages of the component's environment (imported lazily, inside
the backends). Modes:

* ``download --spec JSON`` (install step, network allowed): fetch the files ``spec["files"]`` of one model
  from Hugging Face or ModelScope at a fixed revision into ``<DIR>/models/<name>`` (nothing else of the
  repository); prints one JSON result line. Orange checks every file's SHA-256 afterwards.
* ``selftest`` (install step and ``orange component status --check``; offline): load the model, run one
  small request, print one JSON line ``{"ok": true, …}``.
* ``serve``: the worker. Prints ``{"type": "ready", "protocol": 1, …}`` after loading, then answers one
  JSON request per line (``embed``, ``rerank``, ``parse``, ``ping``, ``shutdown``) until stdin closes.

Before anything else the runner duplicates its stdout for the protocol and points file descriptor 1 at
stderr, so prints and progress bars of the libraries end up in the worker log, never in the protocol.

Tasks: ``embed`` (sentence-transformers ``SentenceTransformer``, Qwen3-Embedding; queries get the model's
"query" prompt), ``rerank`` (sentence-transformers ``CrossEncoder``, Qwen3-Reranker; its pinned revision configures a
``LogitScore`` module — the log-odds of "yes" against "no" under the model's instruction template — so the
sigmoid of the score is P(yes), in 0..1), ``parse`` (MinerU's parser SDK ``mineru.parser.MinerUParser``, tier ``basic``, per-page Markdown —
never the ``mineru`` CLI, whose telemetry is on by default; ``docs/dev/PDF-PARSER-BENCH.md``; with
``--device cpu`` MinerU's ``MINERU_DEVICE_MODE`` / ``MINERU_TABLE_DEVICE`` / ``MINERU_LLAMA_CPP_BACKEND``
are set to ``cpu`` before it is imported).
``--backend fake`` (tests only) needs no third-party package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

PROTOCOL = 1
QUERY_INSTRUCTION = (
    "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"
)
_VERSIONED = ("torch", "transformers", "sentence-transformers", "mineru", "huggingface-hub", "modelscope")


# --- protocol output ----------------------------------------------------------------------------------
def _protocol_out() -> Any:
    """A text stream on a duplicate of fd 1; fd 1 itself now points at stderr."""
    fd = os.dup(1)
    os.dup2(2, 1)
    try:  # stray prints reach the worker log promptly (fd 1 is the log now, not a terminal)
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
    return os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def _send(stream: Any, message: dict[str, Any]) -> None:
    stream.write(json.dumps(message, ensure_ascii=False) + "\n")
    stream.flush()


def _versions() -> dict[str, str]:
    from importlib import metadata

    out: dict[str, str] = {}
    for name in _VERSIONED:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return out


def _device(requested: str | None) -> str:
    if requested and requested != "auto":
        return requested
    try:
        import torch
    except ImportError:
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


# --- fake backends (tests) ----------------------------------------------------------------------------
def _fake_vector(text: str, dims: int) -> list[float]:
    vector = [0.0] * dims
    words = re.findall(r"\w+", text.lower())
    features = list(words) + [w[i : i + 3] for w in words for i in range(max(1, len(w) - 2))]
    for feature in features:
        value = int.from_bytes(hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "big")
        vector[value % dims] += 1.0 if (value >> 63) & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


class FakeEmbed:
    def __init__(self, dims: int) -> None:
        print("fake embedding backend loading")  # goes to stderr: the protocol stays clean
        self.dimensions = dims

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        print(f"fake embedding of {len(texts)} text(s)")  # stray output while serving: still stderr
        prefix = "query: " if kind == "query" else ""
        return [_fake_vector(prefix + t if prefix else t, self.dimensions) for t in texts]


class FakeRerank:
    dimensions = None

    def __init__(self) -> None:
        print("fake reranking backend loading")

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        q = set(re.findall(r"\w+", query.lower()))
        scores = []
        for doc in documents:
            d = set(re.findall(r"\w+", doc.lower()))
            scores.append(len(q & d) / len(q) if q else 0.0)
        return scores


class FakeParse:
    dimensions = None

    def __init__(self) -> None:
        print("fake parser backend loading")

    def parse(self, path: str) -> dict[str, Any]:
        if not Path(path).is_file():
            raise FileNotFoundError(path)
        return {"pages": [f"[fake tier 1] {Path(path).name}"], "title": ""}


# --- real backends ------------------------------------------------------------------------------------
class RealEmbed:
    def __init__(self, model_dir: Path, device: str) -> None:
        from sentence_transformers import SentenceTransformer

        try:
            self.model = SentenceTransformer(str(model_dir), device=device, local_files_only=True)
        except TypeError:
            self.model = SentenceTransformer(str(model_dir), device=device)
        prompts = getattr(self.model, "prompts", None) or {}
        self._query_prompt = "query" if "query" in prompts else None
        dim_fn = getattr(self.model, "get_sentence_embedding_dimension", None) or getattr(
            self.model, "get_embedding_dimension", None
        )
        dims = dim_fn() if callable(dim_fn) else None
        self.dimensions = int(dims) if dims else len(self.embed(["dimension probe"], "document")[0])

    def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        kwargs: dict[str, Any] = {
            "normalize_embeddings": True,
            "convert_to_numpy": True,
            "batch_size": 16,
            "show_progress_bar": False,
        }
        if kind == "query":
            if self._query_prompt:
                kwargs["prompt_name"] = self._query_prompt
            else:
                kwargs["prompt"] = QUERY_INSTRUCTION
        rows = self.model.encode(list(texts), **kwargs)
        return [[float(x) for x in row] for row in rows]


class RealRerank:
    dimensions = None

    def __init__(self, model_dir: Path, device: str) -> None:
        from sentence_transformers import CrossEncoder

        try:
            self.model = CrossEncoder(str(model_dir), device=device, local_files_only=True)
        except TypeError:
            self.model = CrossEncoder(str(model_dir), device=device)

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        import torch

        pairs = [(query, doc) for doc in documents]
        try:
            scores = self.model.predict(
                pairs, activation_fn=torch.nn.Sigmoid(), batch_size=8, show_progress_bar=False
            )
            return [float(s) for s in scores]
        except TypeError:
            raw = self.model.predict(pairs, batch_size=8)
            return [1.0 / (1.0 + math.exp(-float(s))) for s in raw]


class RealParse:
    dimensions = None

    def __init__(self, device: str | None = None) -> None:
        if device == "cpu":  # MinerU picks CUDA / MPS by itself unless told (mineru.model.runtime.device)
            for key in ("MINERU_DEVICE_MODE", "MINERU_TABLE_DEVICE", "MINERU_LLAMA_CPP_BACKEND"):
                os.environ[key] = "cpu"
        from mineru.parser import MinerUParser

        self.parser = MinerUParser(tier="basic", parse_mode="auto", image_analysis=False)

    def parse(self, path: str) -> dict[str, Any]:
        result = self.parser.parse(path)
        return {"pages": _mineru_pages(result), "title": ""}


def _mineru_pages(result: Any) -> list[str]:
    """Per-page Markdown of a MinerU ``ParseResult`` (the whole document as one page if that fails)."""
    try:
        from mineru.render import render_markdown

        middle = result.middle_json
        pages = [render_markdown(middle.model_copy(update={"pages": [page]})) for page in list(middle.pages)]
        if pages:
            return [str(p) for p in pages]
    except Exception as exc:
        print(
            f"per-page markdown failed ({type(exc).__name__}: {exc}); using the whole document",
            file=sys.stderr,
        )
    return [str(result.markdown())]


# --- helpers ------------------------------------------------------------------------------------------
def _model_dir(args: argparse.Namespace) -> Path:
    return Path(args.component_dir) / "models" / (args.model or "model")


def _load(args: argparse.Namespace, device: str) -> Any:
    if args.backend == "fake":
        if args.task == "embed":
            return FakeEmbed(args.dimensions or 1024)
        if args.task == "rerank":
            return FakeRerank()
        return FakeParse()
    if args.task == "embed":
        return RealEmbed(_model_dir(args), device)
    if args.task == "rerank":
        return RealRerank(_model_dir(args), device)
    return RealParse(args.device)


def _tiny_pdf(text: str) -> bytes:
    """A one-page PDF with one line of Helvetica text (for the parser self-test)."""
    content = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
        b"/Contents 5 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


# --- modes --------------------------------------------------------------------------------------------
def _download(args: argparse.Namespace, out: Any) -> int:
    spec = json.loads(args.spec)
    source, repo, revision = spec["source"], spec["repo"], spec["revision"]
    files = [str(f) for f in spec.get("files") or []] or None  # exact paths: only the pinned files
    local_dir = str(Path(args.component_dir) / "models" / spec["name"])
    Path(local_dir).mkdir(parents=True, exist_ok=True)
    if source == "huggingface":
        from huggingface_hub import snapshot_download

        path = snapshot_download(repo_id=repo, revision=revision, local_dir=local_dir, allow_patterns=files)
    elif source == "modelscope":
        try:
            from modelscope.hub.snapshot_download import snapshot_download as ms_download
        except ImportError:
            from modelscope import snapshot_download as ms_download
        path = ms_download(repo, revision=revision, local_dir=local_dir, allow_patterns=files)
    else:
        raise ValueError(f"unknown model source {source!r}")
    _send(out, {"ok": True, "source": source, "repo": repo, "revision": revision, "path": str(path)})
    return 0


def _selftest(args: argparse.Namespace, out: Any) -> int:
    device = "cpu" if args.backend == "fake" else _device(args.device)
    backend = _load(args, device)
    result: dict[str, Any] = {"ok": True, "task": args.task, "device": device, "versions": _versions()}
    if args.task == "embed":
        docs = backend.embed(["Orange self-test.", "橙子自检。"], "document")
        query = backend.embed(["What is Orange?"], "query")
        dims = {len(v) for v in docs + query}
        if len(dims) != 1:
            raise RuntimeError(f"vectors of different sizes: {sorted(dims)}")
        norms = [math.sqrt(sum(x * x for x in v)) for v in docs + query]
        if any(abs(n - 1.0) > 1e-2 for n in norms):
            raise RuntimeError(f"the vectors are not normalised: {norms}")
        result["dimensions"] = dims.pop()
    elif args.task == "rerank":
        scores = backend.rerank("What is Orange?", ["Orange is a research agent.", "Bananas are yellow."])
        if len(scores) != 2:
            raise RuntimeError("wrong number of scores")
        if not scores[0] > scores[1]:
            # a model loaded without its scoring head gives arbitrary scores: refuse it here, at install
            raise RuntimeError(f"the reranker ranks an unrelated text first: {scores}")
        result["scores"] = scores
    else:
        cache = Path(args.component_dir) / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            pdf = Path(tmp) / "orange-selftest.pdf"
            pdf.write_bytes(_tiny_pdf("Orange self test"))
            parsed = backend.parse(str(pdf))
        pages = parsed.get("pages") or []
        if not pages:
            raise RuntimeError("the parser returned no page")
        result["pages"] = len(pages)
        result["sample"] = str(pages[0])[:200]
    _send(out, result)
    return 0


def _serve(args: argparse.Namespace, out: Any) -> int:
    device = "cpu" if args.backend == "fake" else _device(args.device)
    backend = _load(args, device)
    _send(
        out,
        {
            "type": "ready",
            "protocol": PROTOCOL,
            "task": args.task,
            "model": args.model or args.task,
            "dimensions": getattr(backend, "dimensions", None),
            "device": device,
            "versions": _versions(),
        },
    )
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        mid: Any = None
        try:
            message = json.loads(line.decode("utf-8"))
            mid = message.get("id")
            op = message.get("op")
            if op == "shutdown":
                break
            if op == "embed":
                result: dict[str, Any] = {
                    "vectors": backend.embed(list(message["texts"]), str(message.get("kind") or "document"))
                }
            elif op == "rerank":
                result = {"scores": backend.rerank(str(message["query"]), list(message["documents"]))}
            elif op == "parse":
                result = backend.parse(str(message["path"]))
            elif op == "ping":
                result = {}
            else:
                raise ValueError(f"unknown op {op!r} for task {args.task}")
            _send(out, {"id": mid, "ok": True, **result})
        except Exception as exc:
            traceback.print_exc()
            _send(
                out,
                {"id": mid, "ok": False, "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}},
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    out = _protocol_out()
    parser = argparse.ArgumentParser(prog="orange_component_runner")
    parser.add_argument("mode", choices=("download", "selftest", "serve"))
    parser.add_argument("--task", choices=("embed", "rerank", "parse"), required=True)
    parser.add_argument("--component-dir", required=True)
    parser.add_argument("--model", default=None, help="model folder name under <component-dir>/models")
    parser.add_argument("--backend", choices=("real", "fake"), default="real")
    parser.add_argument("--device", default=os.environ.get("ORANGE_COMPONENT_DEVICE", "auto"))
    parser.add_argument("--dimensions", type=int, default=None, help="fake backend only")
    parser.add_argument("--spec", default=None, help="download: JSON {name, source, repo, revision}")
    args = parser.parse_args(argv)
    try:
        if args.mode == "download":
            return _download(args, out)
        if args.mode == "selftest":
            return _selftest(args, out)
        return _serve(args, out)
    except Exception as exc:
        traceback.print_exc()
        _send(out, {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)[:2000]}})
        return 1


if __name__ == "__main__":
    sys.exit(main())
