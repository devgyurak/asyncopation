"""Layer 4 - evaluation engine: pipeline contracts, materializer and the sans-I/O runners.

Defines ``CompiledQuery`` and builds it with the compile-only wrapper, adapts executor output and
materializes it through Django's ``results_iter(results=...)`` (ADR-0002). Drives the sans-I/O
generator cores of ported orchestration against the current executor (ADR-0007).

Stages: ``compiled`` (QuerySet -> ``CompiledQuery``), ``execute`` (rows from an executor),
``materialize`` (rows -> instances, ported post-execute iterable code), ``evaluate`` (the three in
order), ``runner`` (``run_core`` for the cores that compile and execute, #6, PR #67;
``run_scopeless_core`` for the cores that evaluate QuerySets, #15), ``cores`` (count, exists,
aggregation), ``prefetch`` (``prefetch_related_objects``, #17) with ``deferred`` and ``content_types`` (the
loads it runs first), and ``write`` (the cores of the write statements: raw DELETE, ``delete_batch``, the minimal UPDATE, ``update_batch``; #22, ADR-0013).
"""
