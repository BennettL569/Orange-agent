"""Repository-wide pytest configuration: shared Orange fixtures (isolated ORANGE_HOME, workspace,
fake runtime) from :mod:`orange_core.testing_fixtures`, the TeX test markers ``needs_tex`` /
``uses_tex`` (``ORANGE_REQUIRE_TEX=1``: a TeX test that does not run fails) from
:mod:`orange_core.testing_tex`, ``needs_pandoc`` for the external Word converter from
:mod:`orange_core.testing_pandoc`, and the ``egress_guard`` fixture (no connection leaves the machine
during the test; plan §5.18) from :mod:`orange_core.testing_egress`."""

pytest_plugins = [
    "orange_core.testing_fixtures",
    "orange_core.testing_tex",
    "orange_core.testing_pandoc",
    "orange_core.testing_egress",
]
