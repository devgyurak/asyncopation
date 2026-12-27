"""Serves the example project `examples/api_frameworks` from a test database of its own."""

# Not the harness's test database: the example has contrib.auth, whose content types would stay there.
# On Oracle the name has no effect: both use the schema of the one user, so the content types do stay (`test-db` skill).
DATABASE = "test_asyncopation_examples"
