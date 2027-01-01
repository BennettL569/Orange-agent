"""Data-flow registry (plan §5.18): per-config statements, the egress allow-list, and the drift test
that keeps the registry in step with the request URLs the code uses."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from orange_core.config import (
    ApiConfig,
    AppConfig,
    ComputeBackendConfig,
    ComputeSection,
    ProjectConfig,
    ProviderConfig,
)
from orange_core.i18n import t
from orange_core.mirrors import InstallRecord
from orange_core.models.catalog import ModelCatalog
from orange_core.privacy.dataflow import (
    DataFlowEntry,
    DataFlowReport,
    data_flow,
    egress_allowlist,
    host_of,
    registry_hosts,
)

DS = "deepseek:deepseek-v4-pro"
GPT = "openai:gpt-5.1"
LOCAL = "ollama:qwen3:8b"


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def _entry(report: DataFlowReport, feature: str) -> DataFlowEntry:
    return next(e for e in report.entries if e.feature == feature)


def _project(**literature: object) -> ProjectConfig:
    cfg = ProjectConfig()
    for key, value in literature.items():
        setattr(cfg.literature, key, value)
    return cfg


def _app() -> AppConfig:
    return AppConfig(
        providers={
            "deepseek": ProviderConfig(kind="openai-compatible", preset="deepseek"),
            "openai": ProviderConfig(kind="openai-compatible", preset="openai", zero_data_retention=True),
            "ollama": ProviderConfig(kind="local", preset="ollama"),
        }
    )


def test_keywords_only_default(catalog: ModelCatalog) -> None:
    report = data_flow(_app(), _project(), catalog=catalog)
    assert report.scope == "project" and report.external_search == "keywords_only"
    assert report.telemetry == "none" and not report.crash_reports
    search = _entry(report, "literature.search.openalex")
    assert (
        search.status == "active"
        and search.sends == ["keywords"]
        and search.endpoints == ["api.openalex.org"]
    )
    assert _entry(report, "literature.semantic_search").status == "off"
    assert _entry(report, "literature.semantic_search").reason == "needs_full"
    refs = _entry(report, "literature.reference_checks")
    assert refs.sends == ["identifiers", "title_keywords"] and "doi.org" in refs.endpoints
    # dblp: title lookups for reference checks, but no keyword search unless switched on
    assert "sparql.dblp.org" in refs.endpoints
    assert _entry(report, "literature.search.dblp").reason == "dblp_keyword_search_off"
    assert not search.contact_email  # no mailto configured


def test_full_mode_and_dblp_keyword_search(catalog: ModelCatalog) -> None:
    report = data_flow(
        _app(),
        _project(external_search="full", dblp_keyword_search=True, mailto="me@example.org"),
        catalog=catalog,
    )
    assert _entry(report, "literature.search.crossref").sends == ["search_text"]
    assert _entry(report, "literature.semantic_search").status == "active"
    assert _entry(report, "literature.reference_checks").sends == ["identifiers", "titles_full"]
    assert _entry(report, "literature.search.dblp").status == "active"
    # the contact e-mail goes only to the polite pools that use it (Crossref, OpenAlex, Unpaywall)
    assert _entry(report, "literature.search.crossref").contact_email
    assert not _entry(report, "literature.search.arxiv").contact_email
    assert _entry(report, "literature.open_access").status == "active"  # Unpaywall: needs the e-mail


def test_external_search_off_sends_nothing(catalog: ModelCatalog) -> None:
    project = _project(external_search="off")
    report = data_flow(_app(), project, catalog=catalog)
    for entry in report.entries:
        if entry.group == "literature" or entry.feature == "venues.facts":
            assert entry.status == "off", entry.feature
            assert entry.reason in {"external_search_off", "source_disabled"}, entry.feature
    allow = egress_allowlist(_app(), project)
    assert not allow & {"api.openalex.org", "api.crossref.org", "export.arxiv.org", "doi.org"}


def test_disabled_source(catalog: ModelCatalog) -> None:
    app = _app()
    app.apis["cr"] = ApiConfig(kind="crossref", enabled=False)
    project = _project(sources=["openalex", "arxiv"])
    report = data_flow(app, project, catalog=catalog)
    assert _entry(report, "literature.search.crossref").reason == "source_disabled"
    assert _entry(report, "literature.search.dblp").reason == "source_disabled"
    assert "api.crossref.org" not in _entry(report, "literature.reference_checks").endpoints
    assert "api.crossref.org" not in egress_allowlist(app, project)


def test_models_local_remote_and_privacy_modes(catalog: ModelCatalog) -> None:
    app = _app()
    project = ProjectConfig()
    project.models.roles.update({"explorer": DS, "orchestrator": GPT, "novelty_critic": LOCAL})
    report = data_flow(app, project, catalog=catalog)
    explorer = _entry(report, "model.explorer")
    assert explorer.status == "active" and explorer.endpoints == ["api.deepseek.com"]
    model = explorer.models[0]
    assert model.locality == "remote" and not model.zdr and model.data_policy is not None
    critic = _entry(report, "model.novelty_critic").models[0]
    assert critic.locality == "this_machine" and critic.zdr
    assert critic.data_policy is not None and critic.data_policy.basis == "local_inference"
    assert _entry(report, "model.writer").reason == "not_routed"

    project.privacy.zdr_only = True
    report = data_flow(app, project, catalog=catalog)
    assert _entry(report, "model.explorer").status == "refused"
    assert _entry(report, "model.explorer").reason == "zdr_only"
    assert _entry(report, "model.explorer").endpoints == []  # nothing is sent to a refused model
    assert _entry(report, "model.orchestrator").status == "active"  # attested
    assert report.refused_roles() == ["explorer"] and report.zdr_only

    project.privacy.local_models_only = True
    report = data_flow(app, project, catalog=catalog)
    assert set(report.refused_roles("local_only")) == {"explorer", "orchestrator"}
    assert _entry(report, "model.novelty_critic").status == "active"


def test_the_users_reasons_go_to_the_explorer_only(catalog: ModelCatalog) -> None:
    project = ProjectConfig()
    project.models.roles.update({"explorer": LOCAL, "orchestrator": DS, "novelty_critic": DS})

    def receivers() -> list[str]:
        report = data_flow(_app(), project, catalog=catalog)
        return [e.feature for e in report.entries if "judgement_notes" in e.sends]

    assert receivers() == ["model.explorer"]  # also with a local model: the entry says where the text goes
    # a named work is sent without a reason too
    for locale, words in (("en", "works you named as existing"), ("zh-CN", "你写出的已有工作")):
        assert words in t("privacy.sends.judgement_notes", locale)
        assert words in t("web.settings.research.use_my_reasons_hint", locale)
    project.privacy.local_models_only = True
    assert receivers() == ["model.explorer"]
    explorer = _entry(data_flow(_app(), project, catalog=catalog), "model.explorer")
    assert explorer.status == "active" and [m.locality for m in explorer.models] == ["this_machine"]
    project.models.roles["explorer"] = DS
    refused = _entry(data_flow(_app(), project, catalog=catalog), "model.explorer")
    assert refused.status == "refused" and refused.endpoints == []
    project.explore.use_my_reasons = False
    assert receivers() == []


def test_app_scope_compute_and_telemetry(catalog: ModelCatalog) -> None:
    app = _app()
    app.compute = ComputeSection(
        backends={
            "gpu": ComputeBackendConfig(
                host="gpu.lab.example.org", jump_host="alice@bastion.example.org:2222"
            )
        }
    )
    app.telemetry.crash_reports = True
    report = data_flow(app, catalog=catalog)
    assert report.scope == "app" and not report.local_models_only
    ssh = _entry(report, "compute.ssh.gpu")
    assert ssh.endpoints == ["gpu.lab.example.org", "bastion.example.org"] and ssh.when == "on_request"
    crash = _entry(report, "telemetry.crash_reports")
    assert crash.status == "local" and crash.reason == "kept_locally" and crash.endpoints == []
    assert _entry(report, "telemetry.usage").status == "off"
    tests = _entry(report, "connections.provider_test")
    assert set(tests.endpoints) == {"api.deepseek.com", "api.openai.com"}  # not the local Ollama


def test_egress_allowlist_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORANGE_UPDATE_FEED", raising=False)  # the tests' local feed: the default one here
    app = AppConfig(providers={"deepseek": ProviderConfig(kind="openai-compatible", preset="deepseek")})
    assert egress_allowlist(app, _project()) == {
        "api.deepseek.com",
        # the default search sources
        "api.openalex.org",
        "api.crossref.org",
        "export.arxiv.org",
        "sparql.dblp.org",
        "api2.openreview.net",
        "www.ebi.ac.uk",
        # the identifier helpers (Unpaywall only with a contact e-mail)
        "doi.org",
        "api.datacite.org",
        "api.opencitations.net",
    }
    with_mail = _project(mailto="me@example.org")
    assert "api.unpaywall.org" in egress_allowlist(app, with_mail)
    app.providers["deepseek"].enabled = False
    assert "api.deepseek.com" not in egress_allowlist(app, _project())
    wide = egress_allowlist(app, _project(), include_on_request=True)
    assert {"www.ccf.org.cn", "doaj.org", "pypi.org", "huggingface.co", "docker.io"} <= wide
    assert {"arxiv.org", "openreview.net", "api.github.com", "github.com"} <= wide  # full texts, updates
    assert "api.github.com" not in egress_allowlist(app, _project())
    app.updates.auto_check = True  # the daily check of the release list
    assert "api.github.com" in egress_allowlist(app, _project())


def test_updates_entries(catalog: ModelCatalog, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORANGE_UPDATE_FEED", raising=False)  # the tests' local feed: the default one here
    app = _app()
    report = data_flow(app, catalog=catalog)
    check = _entry(report, "updates.check")
    assert check.endpoints == ["api.github.com"] and check.when == "on_request" and check.status == "active"
    install = _entry(report, "updates.install")
    # the release files (GitHub and its file storage), then the installer's packages (PyPI), uv and Python
    assert install.endpoints == [
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
        "pypi.org",
        "files.pythonhosted.org",
    ]
    app.updates.auto_check = True
    assert _entry(data_flow(app, catalog=catalog), "updates.check").when == "daily"
    # the installer's remembered mirrors are used again
    cn = data_flow(app, catalog=catalog, install_record=InstallRecord(mirror="cn"))
    assert _entry(cn, "updates.install").endpoints == [
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
        "pypi.tuna.tsinghua.edu.cn",
        "registry.npmmirror.com",
    ]
    app.updates.feed_url = "/srv/orange/releases.json"
    local = data_flow(app, catalog=catalog)
    assert _entry(local, "updates.check").status == "local" and _entry(local, "updates.check").endpoints == []
    # a local release list: checking contacts nothing, but the update's installer still downloads packages
    local_install = _entry(local, "updates.install")
    assert local_install.status == "active" and local_install.reason is None
    assert {"pypi.org", "files.pythonhosted.org"} <= set(local_install.endpoints)
    assert "api.github.com" not in egress_allowlist(app, include_on_request=True)
    assert "files.pythonhosted.org" in egress_allowlist(app, include_on_request=True)


def test_embedder_and_scope_similarity(catalog: ModelCatalog) -> None:
    """The embedding model gets a research point's text for the venue scope comparison (venue
    assessments), not only knowledge-base passages; without a usable embedder the comparison requests
    nothing."""
    app = _app()
    project = ProjectConfig()
    report = data_flow(app, project, catalog=catalog)
    assert _entry(report, "model.embedder").status == "off"
    similarity = _entry(report, "venues.scope_similarity")
    assert similarity.status == "off" and similarity.reason == "no_embedder"

    project.models.roles["embedder"] = "openai:text-embedding-3-small"
    report = data_flow(app, project, catalog=catalog)
    embedder = _entry(report, "model.embedder")
    assert embedder.status == "active" and embedder.endpoints == ["api.openai.com"]
    assert embedder.sends == ["knowledge_text", "point_text"] and embedder.when == "knowledge_and_venues"
    assert _entry(report, "model.reranker").sends == ["knowledge_text"]
    similarity = _entry(report, "venues.scope_similarity")
    assert similarity.status == "active" and similarity.when == "while_jobs_run"

    project.privacy.local_models_only = True  # the cloud embedder is refused: nothing is compared
    report = data_flow(app, project, catalog=catalog)
    assert _entry(report, "model.embedder").status == "refused"
    assert _entry(report, "venues.scope_similarity").reason == "no_embedder"


def test_unpaywall_is_asked_while_agents_work(catalog: ModelCatalog) -> None:
    """The agents' get_work tool asks Unpaywall on its own (jobs, chat), not only ``orange ref fetch``."""
    report = data_flow(_app(), _project(mailto="me@example.org"), catalog=catalog)
    open_access = _entry(report, "literature.open_access")
    assert open_access.status == "active" and open_access.when == "while_jobs_run"


def test_every_key_has_a_label(catalog: ModelCatalog) -> None:
    import json

    root = Path(__file__).resolve().parents[4] / "content" / "locales"
    project = ProjectConfig()
    project.models.roles["embedder"] = "openai:text-embedding-3-small"
    reports = [data_flow(_app(), project, catalog=catalog), data_flow(_app(), ProjectConfig(), catalog=catalog)]
    for locale in ("en", "zh-CN"):
        labels = json.loads((root / locale / "privacy.json").read_text(encoding="utf-8"))
        for report in reports:
            for e in report.entries:
                assert f"privacy.when.{e.when}" in labels, (locale, e.when)
                for key in e.sends:
                    assert f"privacy.sends.{key}" in labels, (locale, key)
                if e.reason:
                    assert f"privacy.reason.{e.reason}" in labels, (locale, e.reason)


# --- drift test ------------------------------------------------------------------------------------

PACKAGES = Path(__file__).resolve().parents[3]
#: Module-level URL constants that are not request targets (namespaces, patterns, links shown to the
#: user, record URLs), with the reason.
NOT_REQUESTS: dict[tuple[str, str], str] = {
    ("orange_core/components/definitions.py", "BUILTIN_COMPONENTS"): "homepage and licence links",
    ("orange_core/components/grobid.py", "TEI_NS"): "XML namespace",
    ("orange_core/config.py", "_URL_RE"): "validation pattern",
    ("orange_core/literature/identifiers.py", "_DOI_URL_PREFIXES"): "identifier parsing",
    ("orange_core/literature/identifiers.py", "_ARXIV_PREFIX_RE"): "identifier parsing",
    ("orange_core/literature/identifiers.py", "_OPENALEX_RE"): "identifier parsing",
    ("orange_core/literature/identifiers.py", "_DBLP_PREFIX_RE"): "identifier parsing",
    ("orange_core/literature/sources/arxiv.py", "NS"): "XML namespaces",
    ("orange_core/literature/sources/dblp.py", "_REC_PREFIX"): "RDF identifiers in SPARQL answers",
    ("orange_core/literature/sources/dblp.py", "_SCHEMA"): "RDF schema IRI",
    ("orange_core/literature/sources/dblp.py", "_RDF_TYPE"): "RDF IRI",
    ("orange_core/literature/sources/dblp.py", "_PREFIXES"): "SPARQL prefixes",
    ("orange_core/papers/_texpass.py", "_BCF_NAMESPACE"): "XML namespace",
    ("orange_core/papers/sanitize.py", "_LINK_OK_RE"): "pattern",
    ("orange_core/secrets.py", "_PATTERNS"): "redaction pattern",
    ("orange_core/venues/schema.py", "_URL_RE"): "validation pattern",
    ("orange_core/venues/systems.py", "SYSTEMS"): "official pages of rating systems, shown as links",
    ("orange_core/venues/ccf.py", "CCF_LANDING_URL"): "covered by CCF_HOSTS (asserted below)",
    ("orange_core/venues/ccf.py", "CCF7_PDF_URL"): "covered by CCF_HOSTS (asserted below)",
    ("orange_cli/sdk.py", "UDS_BASE_URL"): "the local server over a Unix socket",
    ("orange_cli/testing.py", "BASE_URL"): "the local test server",
    ("orange_core/papers/word.py", "_CSL_NS"): "XML namespace of CSL styles, never requested",
    ("orange_core/papers/worddoc.py", "_W"): "XML namespace of WordprocessingML, never requested",
    ("orange_core/papers/worddoc.py", "_M"): "XML namespace of Office math, never requested",
    ("orange_core/papers/worddoc.py", "_PIC"): "XML namespace of DrawingML pictures, never requested",
    ("orange_core/papers/wordfinish.py", "_NS"): "XML namespaces of a DOCX, never requested",
}


def _url_constants() -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for pkg in ("orange-core", "orange-server", "orange-runtime", "orange-capabilities", "orange-cli"):
        src = PACKAGES / pkg / "src"
        for path in sorted(src.rglob("*.py")):
            rel = path.relative_to(src).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    value = node.value
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
                    names, value = [node.target.id], node.value
                else:
                    continue
                for sub in ast.walk(value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and "://" in sub.value:
                        for name in names:
                            found.append((rel, name, sub.value))
    return found


def test_drift_every_request_url_is_in_the_registry() -> None:
    """A new request URL constant (a new API, mirror or download) must be covered by the registry —
    or listed in NOT_REQUESTS with the reason it is not a request target."""
    known = registry_hosts()
    missing: list[str] = []
    seen_ignored: set[tuple[str, str]] = set()
    for rel, name, url in _url_constants():
        if (rel, name) in NOT_REQUESTS:
            seen_ignored.add((rel, name))
            continue
        host = host_of(url)
        if host is None or host in {"127.0.0.1", "localhost"}:
            continue
        if host not in known:
            missing.append(f"{rel} {name} {url}")
    assert not missing, "request URLs not covered by orange_core.privacy.dataflow:\n" + "\n".join(missing)
    stale = set(NOT_REQUESTS) - seen_ignored
    assert not stale, f"NOT_REQUESTS lists constants that no longer exist: {sorted(stale)}"


def test_drift_venue_constants_covered() -> None:
    from orange_core.venues.ccf import CCF7_PDF_URL, CCF_HOSTS, CCF_LANDING_URL
    from orange_core.venues.doaj import DOAJ_CSV_URL, DOAJ_HOSTS

    assert host_of(CCF7_PDF_URL) in CCF_HOSTS and host_of(CCF_LANDING_URL) in CCF_HOSTS
    assert host_of(DOAJ_CSV_URL) in DOAJ_HOSTS
    assert set(CCF_HOSTS) | set(DOAJ_HOSTS) <= registry_hosts()


@pytest.mark.parametrize("host", ["127.0.0.1", "relay.example.org"])
def test_compatible_relay_is_third_party_even_on_loopback(host: str, catalog: ModelCatalog) -> None:
    app = AppConfig(providers={"relay": ProviderConfig(kind="openai-compatible", base_url=f"https://{host}/v1")})
    project = ProjectConfig()
    project.models.roles["explorer"] = "relay:claude-opus-5.5"
    report = data_flow(app, project, catalog=catalog)
    entry = _entry(report, "model.explorer")
    assert entry.endpoints == [host] and entry.models[0].locality == "remote"
    assert catalog.with_providers(app.providers).price_info("relay:claude-opus-5.5")[1] == "reference"
    assert not entry.models[0].zdr and not entry.detail.get("local")
    assert host in _entry(report, "connections.provider_test").endpoints
    project.privacy.local_models_only = True
    assert _entry(data_flow(app, project, catalog=catalog), "model.explorer").status == "refused"
