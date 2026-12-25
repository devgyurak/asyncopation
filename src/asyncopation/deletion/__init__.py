"""Layer 6 - async ``Collector`` for cascading deletes (ADR-0013).

``collect`` (the collect core, driven by ``run_scopeless_core``) builds an immutable ``plan``
(``DeletionPlan``) and ``delete`` (the delete core, driven by ``run_core``) executes it with the
engine's write requests; ``api`` is ``QuerySet.delete`` (``aq(qs).adelete()``) and ``Model.delete``
(``adelete(obj)``, exported here and from the package root) around them.
"""

from asyncopation.deletion.api import adelete, adelete_base

__all__ = ["adelete", "adelete_base"]
