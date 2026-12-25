"""Support for the `asyncopation.testing` query-capture tests (issue #9): scenarios that run
executor calls under `capture_queries()` / `assert_num_queries()` (`scenarios`), the query counts
the differential runners compare (`counts`), the PostgreSQL parity script against Django's
`assertNumQueries` (`parity`) and a transaction whose connection the server ended (`broken`)."""
