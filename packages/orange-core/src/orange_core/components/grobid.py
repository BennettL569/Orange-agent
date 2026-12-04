"""GROBID: bibliographic metadata of PDFs from the ``grobid`` Docker component (plan D8).

Container lifecycle (through the component manager's :class:`CommandRunner`)::

    docker run -d --rm --pull never --name orange-grobid-<home>-<pid> \\
      --label orange.component=grobid --label orange.home=<home hash> \\
      -p 127.0.0.1::8070 --memory 4g --cap-drop ALL --security-opt no-new-privileges <image@digest>

The port is published on the loopback interface only (a random host port, read back with ``docker
port``); ``--pull never`` keeps a missing image from being downloaded behind the user's back (only
``orange component install grobid`` pulls). The service starts on first use, is stopped after
``[components] worker_idle_s`` without requests and when Orange exits; containers a previous Orange
left behind (same home label) are removed before a new one starts.

Requests go to ``/api/processHeaderDocument`` and ``/api/processReferences`` with **consolidation
off** (``consolidateHeader=0``, ``consolidateCitations=0``): with it on, GROBID would send the paper's
metadata to Crossref. ``httpx`` runs with ``trust_env=False`` so no proxy is ever involved. The TEI
answers are parsed with :mod:`xml.etree.ElementTree` (documents with a DOCTYPE are refused).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.components.definitions import docker_reference
from orange_core.components.docker import docker_env
from orange_core.components.errors import DockerUnavailable, GrobidFailed
from orange_core.components.manager import ComponentManager, default_manager
from orange_core.components.pdf import BibAuthor, BibHeader, BibReference
from orange_core.components.worker import add_shutdown_hook
from orange_core.config import AppConfig

if TYPE_CHECKING:
    import httpx

__all__ = [
    "GROBID_COMPONENT",
    "GrobidService",
    "docker_run_argv",
    "parse_tei_header",
    "parse_tei_references",
    "pdf_metadata_source",
    "service_for",
    "stop_all",
]

log = logging.getLogger(__name__)

GROBID_COMPONENT = "grobid"
TEI_NS = {"tei": "http://www.tei-c.org/ns/1.0"}
START_TIMEOUT_S = 120.0
REQUEST_TIMEOUT_S = 180.0
#: After the container failed to start, further requests fail at once for this long (an index update
#: over many PDFs must not wait for a broken GROBID once per file).
RETRY_AFTER_S = 600.0
MAX_TEI_BYTES = 20 * 1024 * 1024
_YEAR_RE = re.compile(r"(1[5-9]\d\d|20\d\d|21\d\d)")


def _home_label(home: Path) -> str:
    return hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]


def docker_run_argv(docker: str, reference: str, *, name: str, home_label: str, port: int) -> list[str]:
    """``docker run`` of the GROBID service (module docstring)."""
    return [
        docker,
        "run",
        "-d",
        "--rm",
        "--pull",
        "never",
        "--name",
        name,
        "--label",
        f"orange.component={GROBID_COMPONENT}",
        "--label",
        f"orange.home={home_label}",
        "-p",
        f"127.0.0.1::{port}",
        "--memory",
        "4g",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        reference,
    ]


class GrobidService:
    """The GROBID container of one Orange home and its HTTP client (:class:`PdfMetadataSource`)."""

    def __init__(self, manager: ComponentManager) -> None:
        self.manager = manager
        self.spec = manager.spec(GROBID_COMPONENT)
        self.home_label = _home_label(manager.home)
        self.name = f"orange-grobid-{self.home_label[:8]}-{os.getpid()}"
        self._lock = threading.RLock()
        self._base_url: str | None = None
        self._cleaned = False
        self._last_used = time.monotonic()
        self._reaper: threading.Thread | None = None
        self._failed: tuple[float, str] | None = None
        """``(monotonic time, reason)`` of the last failed start (:data:`RETRY_AFTER_S`)."""
        record = manager.read_record(GROBID_COMPONENT)
        self.source_id = f"grobid-{record.version if record else self.spec.version}"

    # --- container ----------------------------------------------------------------------------
    def _docker(self) -> str:
        docker, reason = self.manager.docker_probe.check()
        if docker is None or reason is not None:
            raise DockerUnavailable(
                "Docker is not available",
                details={"component": GROBID_COMPONENT, "reason": reason or "not_found"},
            )
        return docker

    def _reference(self) -> str:
        record = self.manager.require_installed(GROBID_COMPONENT)
        if record.docker is not None:
            return record.docker.image
        assert self.spec.docker is not None
        return docker_reference(self.spec.docker)

    def _remove_stale(self, docker: str) -> None:
        code, out, _err = self.manager.runner.capture(
            [
                docker,
                "ps",
                "-aq",
                "--filter",
                f"label=orange.home={self.home_label}",
                "--filter",
                f"label=orange.component={GROBID_COMPONENT}",
            ],
            env=docker_env(),
            timeout=30,
        )
        ids = [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []
        if ids:
            log.info("removing %d GROBID container(s) left by an earlier Orange", len(ids))
            self.manager.runner.capture([docker, "rm", "-f", *ids], env=docker_env(), timeout=60)

    def ensure_running(self) -> str:
        """Base URL of the running service (started when needed; a start that failed less than
        :data:`RETRY_AFTER_S` ago fails again at once)."""
        with self._lock:
            self._last_used = time.monotonic()
            if self._base_url is not None:
                return self._base_url
            if self._failed is not None and time.monotonic() - self._failed[0] < RETRY_AFTER_S:
                raise GrobidFailed(
                    "GROBID failed to start a moment ago",
                    details={"component": GROBID_COMPONENT, "reason": self._failed[1]},
                )
            try:
                base = self._start()
            except (GrobidFailed, DockerUnavailable) as exc:
                self._failed = (time.monotonic(), str(exc.details.get("reason") or exc.code))
                raise
            self._failed = None
            return base

    def _start(self) -> str:
        with self._lock:
            assert self.spec.docker is not None and self.spec.docker.port is not None
            reference = self._reference()
            docker = self._docker()
            if not self._cleaned:
                self._remove_stale(docker)
                self._cleaned = True
            argv = docker_run_argv(
                docker, reference, name=self.name, home_label=self.home_label, port=self.spec.docker.port
            )
            code, _out, err = self.manager.runner.capture(argv, env=docker_env(), timeout=120)
            if code != 0:
                raise GrobidFailed(
                    "the GROBID container did not start",
                    details={
                        "component": GROBID_COMPONENT,
                        "reason": err.strip()[-300:] or f"exit code {code}",
                    },
                )
            try:
                base = self._published_url(docker, self.spec.docker.port)
                self._wait_alive(base)
            except Exception:
                self._stop_container(docker)
                raise
            self._base_url = base
            self._ensure_reaper()
            return base

    def _published_url(self, docker: str, port: int) -> str:
        code, out, err = self.manager.runner.capture(
            [docker, "port", self.name, f"{port}/tcp"], env=docker_env(), timeout=30
        )
        for line in out.splitlines():
            host, _, host_port = line.strip().rpartition(":")
            if host in ("127.0.0.1", "localhost") and host_port.isdigit():
                return f"http://127.0.0.1:{host_port}"
        raise GrobidFailed(
            "the GROBID port is not published on 127.0.0.1",
            details={
                "component": GROBID_COMPONENT,
                "reason": (out + err).strip()[-300:] or f"exit code {code}",
            },
        )

    def _client(self, timeout: float) -> httpx.Client:
        import httpx  # lazily: importing orange_core.components stays light

        return httpx.Client(trust_env=False, timeout=timeout, follow_redirects=False)

    def _wait_alive(self, base: str) -> None:
        import httpx

        deadline = time.monotonic() + START_TIMEOUT_S
        last = ""
        with self._client(5.0) as client:
            while time.monotonic() < deadline:
                try:
                    res = client.get(f"{base}/api/isalive")
                    if res.status_code == 200 and res.text.strip().lower() == "true":
                        return
                    last = f"HTTP {res.status_code}"
                except httpx.HTTPError as exc:
                    last = type(exc).__name__
                time.sleep(1.0)
        raise GrobidFailed(
            f"GROBID did not come up within {START_TIMEOUT_S:.0f} s",
            details={"component": GROBID_COMPONENT, "reason": last or "timeout"},
        )

    def _stop_container(self, docker: str | None = None) -> None:
        try:
            docker = docker or self.manager.docker_probe.check()[0]
        except Exception:
            docker = None
        if docker is None:
            return
        self.manager.runner.capture([docker, "rm", "-f", self.name], env=docker_env(), timeout=60)

    def stop(self) -> None:
        """Stop the container (no-op when none runs)."""
        with self._lock:
            if self._base_url is None:
                return
            self._base_url = None
            self._stop_container()

    @property
    def running(self) -> bool:
        return self._base_url is not None

    def _ensure_reaper(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._reaper = threading.Thread(target=self._reap_loop, name="orange-grobid-reaper", daemon=True)
        self._reaper.start()

    def _reap_loop(self) -> None:
        while True:
            idle_s = float(self.manager.app_config().components.worker_idle_s)
            time.sleep(max(1.0, min(30.0, idle_s / 2)))
            with self._lock:
                if self._base_url is None:
                    return
                if time.monotonic() - self._last_used > idle_s:
                    log.info("stopping the idle GROBID container")
                    self._base_url = None
                    self._stop_container()
                    return

    # --- requests -----------------------------------------------------------------------------
    def _post(self, endpoint: str, path: Path, data: dict[str, str]) -> bytes:
        import httpx

        base = self.ensure_running()
        try:
            with self._client(REQUEST_TIMEOUT_S) as client, open(path, "rb") as fh:
                res = client.post(
                    f"{base}{endpoint}",
                    files={"input": (Path(path).name, fh, "application/pdf")},
                    data=data,
                    headers={"Accept": "application/xml"},
                )
        except httpx.HTTPError as exc:
            raise GrobidFailed(
                f"GROBID request failed: {type(exc).__name__}",
                details={"component": GROBID_COMPONENT, "reason": type(exc).__name__},
            ) from exc
        finally:
            with self._lock:
                self._last_used = time.monotonic()
        if res.status_code == 204:
            return b""
        if res.status_code != 200:
            raise GrobidFailed(
                f"GROBID answered HTTP {res.status_code}",
                details={"component": GROBID_COMPONENT, "reason": f"HTTP {res.status_code}"},
            )
        return res.content[:MAX_TEI_BYTES]

    def header_or_raise(self, path: Path) -> BibHeader | None:
        tei = self._post("/api/processHeaderDocument", path, {"consolidateHeader": "0"})
        return parse_tei_header(tei) if tei else None

    def header(self, path: Path) -> BibHeader | None:
        """:class:`BibHeader` of ``path``; ``None`` (logged) on any failure."""
        try:
            return self.header_or_raise(path)
        except Exception as exc:
            log.warning("GROBID could not read the header of %s: %s", path, exc)
            return None

    def references(self, path: Path) -> list[BibReference]:
        """The reference list of ``path`` (raises ``components.grobid_failed``)."""
        tei = self._post(
            "/api/processReferences", path, {"consolidateCitations": "0", "includeRawCitations": "1"}
        )
        return parse_tei_references(tei) if tei else []

    def probe(self) -> dict[str, Any]:
        """Start the service if needed and ask it whether it is alive (``orange component status --check``)."""
        import httpx

        was_running = self.running
        with self._lock:
            self._failed = None  # an explicit check always tries again
        base = self.ensure_running()
        version = ""
        try:
            with self._client(10.0) as client:
                res = client.get(f"{base}/api/version")
                if res.status_code == 200:
                    version = res.text.strip()[:100]
        except httpx.HTTPError:
            version = ""
        if not was_running:
            self.stop()
        return {"alive": True, "version": version}


# --- TEI ----------------------------------------------------------------------------------------


def _parse_xml(data: bytes | str) -> ET.Element:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():
        raise GrobidFailed(
            "GROBID answered with a DOCTYPE", details={"component": GROBID_COMPONENT, "reason": "doctype"}
        )
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise GrobidFailed(
            "GROBID answered with malformed XML", details={"component": GROBID_COMPONENT, "reason": "xml"}
        ) from exc


def _text(el: ET.Element | None) -> str:
    if el is None:
        return ""
    return " ".join("".join(el.itertext()).split())


def _authors(parent: ET.Element | None) -> list[BibAuthor]:
    if parent is None:
        return []
    out: list[BibAuthor] = []
    for author in parent.findall("tei:author", TEI_NS):
        pers = author.find("tei:persName", TEI_NS)
        if pers is None:
            continue
        given = " ".join(_text(f) for f in pers.findall("tei:forename", TEI_NS) if _text(f))
        family = _text(pers.find("tei:surname", TEI_NS))
        if given or family:
            out.append(BibAuthor(given=given, family=family))
    return out


def _year(bibl: ET.Element | None) -> int | None:
    if bibl is None:
        return None
    for date in bibl.iterfind(".//tei:imprint/tei:date", TEI_NS):
        for value in (date.get("when") or "", _text(date)):
            m = _YEAR_RE.search(value)
            if m:
                return int(m.group(1))
    return None


def _idno(bibl: ET.Element | None, kind: str) -> str | None:
    if bibl is None:
        return None
    for idno in bibl.iter(f"{{{TEI_NS['tei']}}}idno"):
        if (idno.get("type") or "").lower() == kind.lower():
            value = _text(idno)
            if value:
                return value
    return None


def parse_tei_header(data: bytes | str) -> BibHeader:
    """:class:`BibHeader` from GROBID's ``processHeaderDocument`` TEI."""
    root = _parse_xml(data)
    file_desc = root.find("tei:teiHeader/tei:fileDesc", TEI_NS)
    title = ""
    if file_desc is not None:
        title_el = file_desc.find("tei:titleStmt/tei:title[@type='main']", TEI_NS)
        if title_el is None:
            title_el = file_desc.find("tei:titleStmt/tei:title", TEI_NS)
        title = _text(title_el)
    bibl = file_desc.find("tei:sourceDesc/tei:biblStruct", TEI_NS) if file_desc is not None else None
    analytic = bibl.find("tei:analytic", TEI_NS) if bibl is not None else None
    if not title and analytic is not None:
        title = _text(analytic.find("tei:title", TEI_NS))
    abstract = _text(root.find("tei:teiHeader/tei:profileDesc/tei:abstract", TEI_NS))
    return BibHeader(
        title=title,
        authors=_authors(analytic),
        year=_year(bibl),
        doi=_idno(bibl, "DOI"),
        abstract=abstract,
    )


def parse_tei_references(data: bytes | str) -> list[BibReference]:
    """:class:`BibReference` list from GROBID's ``processReferences`` TEI."""
    root = _parse_xml(data)
    out: list[BibReference] = []
    for bibl in root.iter(f"{{{TEI_NS['tei']}}}biblStruct"):
        analytic = bibl.find("tei:analytic", TEI_NS)
        monogr = bibl.find("tei:monogr", TEI_NS)
        title = _text(analytic.find("tei:title", TEI_NS)) if analytic is not None else ""
        venue = ""
        if monogr is not None:
            mono_title = _text(monogr.find("tei:title", TEI_NS))
            if title:
                venue = mono_title
            else:
                title = mono_title
        authors = _authors(analytic) or _authors(monogr)
        raw = ""
        for note in bibl.findall("tei:note", TEI_NS):
            if note.get("type") == "raw_reference":
                raw = _text(note)
        out.append(
            BibReference(
                title=title,
                authors=authors,
                year=_year(bibl),
                doi=_idno(bibl, "DOI"),
                arxiv=_idno(bibl, "arXiv"),
                venue=venue,
                raw=raw,
            )
        )
    return out


# --- process-wide services ----------------------------------------------------------------------

_SERVICES: dict[str, GrobidService] = {}
_SERVICES_LOCK = threading.Lock()


def service_for(manager: ComponentManager) -> GrobidService:
    """The GROBID service of ``manager``'s Orange home (one per home and process)."""
    key = str(manager.home)
    with _SERVICES_LOCK:
        service = _SERVICES.get(key)
        if service is None or service.manager is not manager:
            if service is not None:
                service.stop()
            service = GrobidService(manager)
            _SERVICES[key] = service
            manager.add_stop_hook(GROBID_COMPONENT, service.stop)
        return service


def stop_all() -> None:
    """Stop every GROBID container of this process."""
    with _SERVICES_LOCK:
        services = list(_SERVICES.values())
    for service in services:
        try:
            service.stop()
        except Exception:  # pragma: no cover - best effort at exit
            log.debug("stopping GROBID failed", exc_info=True)


add_shutdown_hook(stop_all)


def pdf_metadata_source(
    app_config: AppConfig | None = None, manager: ComponentManager | None = None
) -> GrobidService | None:
    """GROBID when ``[components] pdf_metadata = "auto"``, the component is installed and Docker runs."""
    manager = manager or default_manager()
    config = app_config if app_config is not None else manager.app_config()
    if config.components.pdf_metadata != "auto":
        return None
    if GROBID_COMPONENT not in manager.definitions or not manager.is_installed(GROBID_COMPONENT):
        return None
    if manager.docker_probe.check()[1] is not None:
        return None
    return service_for(manager)
