# Sample workspace written by Orange 0.1.0

Frozen data for `packages/orange-core/tests/foundation/test_sample_workspaces.py` (plan §5.19:
every release's sample workspace is opened and migrated to the current format in CI). Do not edit
or regenerate it with newer code.

Made with `scripts/make_sample_workspace.py v0.1.0` and the CLI of Orange 0.1.0 (commit 5371c8d) in demo
mode (`ORANGE_RUNTIME=demo`: deterministic offline scripts instead of a model, built-in literature
samples): direction set, field scan, sub-directions 1 and 2 selected, target
`tier/ccf-b-ai-ml-conf`, a one-round exploration, an own point verified and the first open question
answered with option 1. `workspace/` leaves out what `orange export` leaves out (`.orange-cache/`,
`.git/`, lock files). `expected.json` is what Orange 0.1.0 itself projects from this log.
