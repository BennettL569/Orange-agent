"""Repository-wide pytest configuration: shared Orange fixtures (isolated ORANGE_HOME, workspace,
fake runtime) from :mod:`orange_core.testing_fixtures`, and the TeX test markers ``needs_tex`` /
``uses_tex`` (``ORANGE_REQUIRE_TEX=1``: a TeX test that does not run fails) from
:mod:`orange_core.testing_tex`."""

pytest_plugins = ["orange_core.testing_fixtures", "orange_core.testing_tex"]
