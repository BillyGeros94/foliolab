"""The test suite as a regular package (2026-11-28): arelle-release installs a top-level `tests` package of its own in
site-packages, which shadowed this folder while it was a namespace package ("No module named tests.test_templates")."""
