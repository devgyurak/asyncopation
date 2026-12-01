"""Layer 6 - async ``Collector`` for cascading deletes (ADR-0013).

``collect`` (the collect core, driven by ``run_scopeless_core``) builds an immutable ``plan``
(``DeletionPlan``) and ``delete`` (the delete core, driven by ``run_core``) executes it with the
engine's write requests; ``api.delete_queryset`` is ``QuerySet.delete`` around them, which
``aq(qs).adelete()`` calls.
"""
