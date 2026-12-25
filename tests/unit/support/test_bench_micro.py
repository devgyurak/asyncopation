"""The micro-benchmark runner: what ``--only`` accepts."""

from bench.micro import known_suffixes


def test_only_accepts_the_declared_queries_and_what_they_are_compared_with():
    # when
    suffixes = known_suffixes()
    # then
    assert {"declared_aget", "aget", "declared_list20", "filtered_list20"} <= suffixes
