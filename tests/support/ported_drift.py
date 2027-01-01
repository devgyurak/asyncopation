"""AST pins of the Django functions the `afetch()` work (ADR-0010 Decision 9), `async_atomic`
(ADR-0011) and the engine write path (ADR-0013 Decisions 7 and 8) port or rely on.

A ported function is split at its I/O seam, so its AST cannot be compared with ours (the MySQL
wrapper's ports can, ``mysql_source_drift``). Instead each Django function's AST (no line numbers,
no comments; docstrings included) is pinned by digest. ``PORTED`` holds the functions we ported,
``REUSED`` the ones we call as they are because they run no I/O on the paths we accept (a change
could add some). Django's source is parsed, never executed, so the pins run in the ``django-main``
canary too. The dump is the same on every supported Python (3.13 stopped dumping empty fields by
default).

Each pin is the set of digests that have been reviewed: the first is the version the ledger's
``verified_against`` names, the next ones are upstream (Django main) versions someone read the diff
of and found harmless for the port or the no-I/O claim. The drift test passes when the installed
function's digest is in its set and otherwise fails naming the function and its digest, so a red
canary means only an upstream change nobody has reviewed yet. When the installed Django is the
``verified_against`` version, the first digest must be the installed one, and that version must be
the Django ``uv.lock`` pins (so a lock bump fails until the ledger and the pins are moved too).

- The canary reports an unreviewed digest (Django main changed a pinned function; leave
  ``verified_against`` alone): read the upstream diff. If the port and the no-I/O claim still hold,
  add the digest (``function_digest(path, qualname, root=<scratch copy of that Django's package>)``,
  the same on Python 3.12 and 3.13+; never change the locked environment) with a comment: review
  date, upstream commit, what changed, why it is harmless. If they do not hold, do not add it: the
  canary stays red until the port is adapted so that it holds on both versions, or (a ``REUSED``
  function that now does I/O) ported and moved to ``PORTED``, possibly with the next Django minor;
  tell the maintainer.
- The ledger's ``verified_against`` moves to a new Django version (an upgrade): re-read the ports
  against the diff, then keep only the new version's digest in each set (reviewed main digests go
  too, unless the function is the same in both versions; the canary reports main again and it is reviewed
  against the new base).
- Port or rely on another function: add its pin here, list the module that carries its
  ``# Ported from`` header in ``PORT_FILES``, and record it in the ledger. A private helper that a
  ``REUSED`` function calls (``_run_parallel`` behind ``Signal.asend``) has no ledger entry of its
  own: ``CALLED_BY`` names the function whose entry covers it.

A port that takes one of two branches by the release (``_django.release.AFTER_6_1``) is in
``BY_RELEASE`` too. ``ABSENT`` is the digest of a function that a reviewed version no longer has, and
``MOVED`` has the new place of one that main keeps in another module.

Known gap: a digest covers the function's own AST, not the module-level names it uses (an upstream
change that only rebinds an imported name, as 816ea69cb8d2 rebound ``cached_property``, would not
move it); read the module's import changes when reviewing a diff.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import django

from asyncopation._django.release import AFTER_6_1

_DJANGO = Path(django.__file__).resolve().parent
_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "asyncopation"
_LEDGER = _ROOT / "docs" / "django-api-ledger.toml"
_DESCRIPTORS = "db/models/fields/related_descriptors.py"
_RELATED = "db/models/fields/related.py"
_QUERY_UTILS = "db/models/query_utils.py"
_GENERIC = "contrib/contenttypes/fields.py"
_CONTENT_TYPES = "contrib/contenttypes/models.py"
_ORACLE = "db/backends/oracle/base.py"
# Python 3.13 leaves empty lists and `None` fields out of `ast.dump` unless asked.
_DUMP_OPTIONS: dict[str, bool] = {"show_empty": True} if sys.version_info >= (3, 13) else {}

type Pins = dict[tuple[str, str], tuple[str, ...]]

ABSENT = "absent"
"""The digest of a function the installed Django does not have. In a pin set: read, and harmless."""

# Where Django main keeps a function that is pinned (and ledgered) by its place in the locked release.
MOVED: dict[tuple[str, str], tuple[str, str]] = {
    ("utils/deprecation.py", "MiddlewareMixin.__acall__"): (
        "middleware/__init__.py",
        "MiddlewareMixin.__acall__",
    ),
}

# (path below the django package, qualified name) -> the reviewed digests of its AST, the ledger's
# `verified_against` version first.
PORTED: Pins = {
    # The Oracle driver (ADR-0024, `_django/oracle_params.py`, `drivers/oracle/`).
    (_ORACLE, "FormatStylePlaceholderCursor.execute"): ("32d9b079c9663ba1",),
    (_ORACLE, "FormatStylePlaceholderCursor.executemany"): ("ee09b7dfb794e2ce",),
    (_ORACLE, "DatabaseWrapper.init_connection_state"): ("6b42fb3219e31d26",),
    (_ORACLE, "DatabaseWrapper.get_connection_params"): ("8e801e80241918c3",),
    (_ORACLE, "DatabaseWrapper.get_new_connection"): ("e8378a41b0fba4a1",),
    (_ORACLE, "DatabaseWrapper._savepoint_commit"): ("1cd7f8a066be491b",),
    (_ORACLE, "wrap_oracle_errors"): ("79cc9cbb9df52a18",),
    ("db/backends/oracle/operations.py", "DatabaseOperations.fetch_returned_rows"): (
        "334fc67a16f909bb",
    ),
    ("db/backends/oracle/operations.py", "DatabaseOperations.quote_name"): ("523873211306a5e7",),
    ("db/backends/base/base.py", "BaseDatabaseWrapper.check_settings"): ("973e7318d7ed532a",),
    ("db/models/query.py", "prefetch_related_objects"): ("56fa6d54d7b718b8",),
    ("db/models/query.py", "prefetch_one_level"): ("4636afedc5bd1d80",),
    # `KeyIn` writes the SQL of a one-column key itself (#117, `_django/lookups.py`).
    ("db/models/fields/tuple_lookups.py", "TupleIn.process_rhs"): ("79b874005888518a",),
    ("db/models/expressions.py", "Value.as_sql"): ("98873d888ab6ba0f",),
    ("db/models/expressions.py", "Func.as_sql"): ("0299b5002f7ff835",),
    # A plain model's instances are built without them (ADR-0017, `_django/instances.py`).
    ("db/models/base.py", "Model.__init__"): ("7e0d1f2104c82d20",),
    ("db/models/base.py", "Model.from_db"): ("1a2359023b78e7e5",),
    # The ASGI handler and its middlewares (ADR-0018, `_django/handler.py`, `_django/middleware.py`).
    ("core/handlers/asgi.py", "ASGIHandler.handle"): ("7176e53b491e48c7",),
    ("http/response.py", "HttpResponseBase.close"): ("374aba0edd3dcfc7",),
    ("utils/deprecation.py", "MiddlewareMixin.__acall__"): ("186e808d973874ba",),
    # The session engine and its middleware (ADR-0026, `sessions/db.py`, `_django/middleware.py`).
    ("contrib/sessions/backends/db.py", "SessionStore._aget_session_from_db"): (
        "ac4159b75d727a83",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.aexists"): ("fe41dfaa4e83999c",),
    ("contrib/sessions/backends/db.py", "SessionStore.asave"): ("68e9ce5e04d3933c",),
    ("contrib/sessions/backends/db.py", "SessionStore.adelete"): ("f2ae9a5ba1024dba",),
    ("contrib/sessions/backends/db.py", "SessionStore.aclear_expired"): ("c114b265882eab25",),
    ("contrib/sessions/middleware.py", "SessionMiddleware.process_response"): ("c0e04d2ef912bad2",),
    # The authentication backend (ADR-0026, `auth/backends.py`, `_django/passwords.py`, `_django/user_model.py`).
    ("contrib/auth/backends.py", "ModelBackend.aauthenticate"): ("034797b9a8845517",),
    ("contrib/auth/backends.py", "ModelBackend._aget_permissions"): (
        "68e0d87a49b5ebe3",
        # Django main, reviewed 2026-12-29 (main at 5f877541b405): closes the iterator of its `async for` (9e06baf); ours
        # is an `alist()`, which leaves none.
        "5d399b16bab751bc",
    ),
    ("contrib/auth/backends.py", "ModelBackend.aget_user"): ("1e97ed2334b399e1",),
    ("contrib/auth/base_user.py", "AbstractBaseUser.acheck_password"): ("13c931eb5539582e",),
    ("contrib/auth/checks.py", "check_user_model"): ("5ec4cb28324471eb",),
    # The logins of the test client (ADR-0026, `_django/client.py`).
    ("test/client.py", "ClientMixin._alogin"): ("a9b1b33c6fe971c1",),
    # The ports named by the `_django/query.py` header: `aget` / a querying `afirst` (#6) and the
    # `populate` of the populators of a model that overrides from_db(), which keeps a None out of
    # the peers list (#15, PR #85, ADR-0006 Decision 4).
    ("db/models/query.py", "QuerySet.get"): ("be0e06fdd7ff7cd4",),
    ("db/models/query.py", "QuerySet.first"): ("f7060eb84d25d0cb",),
    ("db/models/query.py", "RelatedPopulator.populate"): ("2564666f090a9f1d",),
    # The engine write path of #22 (ADR-0013 Decisions 7 and 8): `_django/update.py`,
    # `_django/deletion.py`, `engine/write.py` and `transaction/atomic.py`.
    ("db/models/query.py", "QuerySet._raw_delete"): ("4ddce080db3f95d8",),
    ("db/models/query.py", "QuerySet.update"): ("71509f490573c17a",),
    ("db/models/sql/subqueries.py", "DeleteQuery.delete_batch"): ("2af8db7dba3d6d75",),
    ("db/models/sql/subqueries.py", "DeleteQuery.do_query"): ("d5eb9a0150dee377",),
    ("db/models/sql/subqueries.py", "UpdateQuery.update_batch"): ("a4b159e19d2e2cbf",),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.pre_sql_setup"): (
        "4514db359f38d2b7",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): `query.extra = {}` is gone (775ec03); so it is
        # from the port there (`_django.query.drop_extra`).
        "1e39afe8f215be48",
    ),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.execute_sql"): ("e7866e42f4c6657b",),
    ("db/transaction.py", "mark_for_rollback_on_error"): ("97fafcb60e9d6bdf",),
    # The async Collector and `aq(qs).adelete()` of #22 (ADR-0013 Decisions 1 to 9): the pure half
    # of `Collector` (the class digest covers `add`, `can_fast_delete`, `related_objects`, `sort`
    # and every other method) and the handlers in `_django/deletion.py`, `collect` and the
    # handlers it runs inline in `deletion/collect.py`, `delete` in `deletion/delete.py` and the
    # `QuerySet.delete` preamble in `_django/deletion.py` and `deletion/api.py`.
    ("db/models/deletion.py", "Collector"): ("4cb617842235cfe0",),
    ("db/models/deletion.py", "Collector.collect"): ("b8a105fc95b69269",),
    ("db/models/deletion.py", "Collector.delete"): ("0f9645fad2546588",),
    ("db/models/deletion.py", "Collector.get_del_batches"): ("21f47d9022e3159f",),
    ("db/models/deletion.py", "Collector.clear_restricted_objects_from_queryset"): (
        "628a33b92026cddb",
    ),
    ("db/models/deletion.py", "CASCADE"): ("1518ee1fd8217909",),
    ("db/models/deletion.py", "PROTECT"): ("311d1d8ccf1ac7c6",),
    ("db/models/deletion.py", "RESTRICT"): ("f6f3023454e5068b",),
    ("db/models/deletion.py", "SET"): ("318aedd500447be5",),
    ("db/models/deletion.py", "SET_NULL"): ("b5d9df5e853bc213",),
    ("db/models/deletion.py", "SET_DEFAULT"): ("a470956f858ff819",),
    ("db/models/query.py", "QuerySet.delete"): ("a9112844062ea6c1",),
    ("db/models/base.py", "Model.delete"): ("bf45308c4ebe3694",),
    (_GENERIC, "GenericRelation.bulk_related_objects"): ("184b7dc0b3434c32",),
    # The ADR-0011 ports in `transaction/atomic.py` (#19), named by its headers.
    ("db/transaction.py", "atomic"): ("5de3dcc9cb68e09e",),
    ("db/transaction.py", "Atomic"): ("24571586fe91b3b0",),
    ("db/backends/base/base.py", "BaseDatabaseWrapper.on_commit"): ("2817346f60fbe424",),
    ("db/backends/base/base.py", "BaseDatabaseWrapper.run_and_clear_commit_hooks"): (
        "4fd8ba344ddd4034",
    ),
    # The relation fetchers of `afetch()` (#15, PR 3; `_django/fetch.py`, `fetch/`).
    ("db/models/fetch_modes.py", "FetchPeers.fetch"): ("d85aed872e9725d2",),
    (_DESCRIPTORS, "_traverse_ancestors"): ("e81342348d84da9e",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.__get__"): ("7b00a12b8649a03f",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.fetch_one"): ("10d1730ae548c295",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.fetch_many"): ("0b17df4a0ce276cb",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_object"): ("fd1b31549cdb8ecd",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_prefetch_querysets"): ("fedfffcb541eb995",),
    (_DESCRIPTORS, "ForwardOneToOneDescriptor.get_object"): ("fbd534f17637b31f",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.__get__"): ("b8cee7a6a919862e",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.fetch_one"): ("9e0299b1f959855b",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.fetch_many"): ("171501f5d8fdccbd",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.get_prefetch_querysets"): ("0be7db77372ee4a1",),
    # The deferred-field fetcher and the nested attname loads of `afetch()` (#15, PR 4;
    # `_django/deferred.py`, `fetch/field.py`, `_django/fetch.py`'s `deferred_read`). The same digests
    # on 6.1.3, stable/6.1.x (6.1.4 alpha) and main, checked 2026-12-01.
    (_QUERY_UTILS, "DeferredAttribute.__get__"): ("1654febd11992b7c",),
    (_QUERY_UTILS, "DeferredAttribute._check_parent_chain"): ("5280494f4eb4fa72",),
    (_QUERY_UTILS, "DeferredAttribute.fetch_one"): ("74c2007e5ebdfc3e",),
    (_QUERY_UTILS, "DeferredAttribute.fetch_many"): ("637931d7efc09554",),
    ("db/models/base.py", "Model.refresh_from_db"): ("0069ebaa6af9ec14",),
    # The read methods of `_django/reads.py`, `_django/in_bulk.py` and `engine/iterate.py`.
    ("db/models/query.py", "QuerySet.in_bulk"): (
        "92897af0c210b2c5",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): the `extra()` columns come from
        # `_partition_extra_annotation_select()`, in the port too (`_django.query.selected_names`).
        "9aab5c4cd8dbc9d3",
    ),
    ("db/models/query.py", "QuerySet.last"): ("bfb60236d483eb19",),
    ("db/models/query.py", "QuerySet._earliest"): ("ababc192f768d75e",),
    ("db/models/query.py", "QuerySet.earliest"): ("6208157aa599ae52",),
    ("db/models/query.py", "QuerySet.latest"): ("86be092034e3dceb",),
    ("db/models/query.py", "QuerySet.contains"): (
        "f833ba3b51bdadb3",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): another message for an object without a pk
        # (9e2e5a3); the port has both.
        "9326eab3c9e8cd94",
    ),
    ("db/models/query.py", "QuerySet.aggregate"): ("5c25050c8ae25a96",),
    ("db/models/query.py", "QuerySet.aiterator"): (
        "df0b43e9e8550af8",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): `chunk_size=None` means 2000, with a deprecation
        # after `prefetch_related()`; ours is 2000 by default and warns of nothing (the rows are the same). The
        # iterator is closed with `aclosing`, which `iterate()` does with its stream already. An explicit `None` still raises here, as in 6.1.
        "ccaa57c92e90c6ee",
    ),
    ("db/models/sql/query.py", "Query.explain"): ("4ac459ddc84f6177",),
    ("db/models/query.py", "ModelIterable.__iter__"): ("cb6c4e695d18c42e",),
    # The rows of `values()` and `values_list(named=True)` (`_django/query.py`, `engine/materialize.py`).
    ("db/models/query.py", "ValuesIterable.__iter__"): (
        "15ec5e6cea88768f",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): the `extra()` columns come from
        # `_partition_extra_annotation_select()`, in the port too (`_django.query.selected_names`).
        "7caada5705098912",
    ),
    ("db/models/query.py", "NamedValuesListIterable.__iter__"): (
        "c99e2568f7d81596",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): as `ValuesIterable`.
        "bad8dae951d233cd",
    ),
    # `acount()` and `aexists()` (`engine/cores.py`). The same digests on 6.1.3 and 6.1.4, checked 2026-12-26.
    ("db/models/sql/query.py", "Query.get_count"): ("1a19a80e3f3b878b",),
    ("db/models/sql/query.py", "Query.has_results"): ("59869b86cfd8d896",),
    # `aaggregate()` and `acount()` (`_django/aggregation.py`).
    ("db/models/sql/query.py", "Query.get_aggregation"): (
        "9562e46ab583df11",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): `self.extra = {}` is gone (775ec03); so it is
        # from the port there (`_django.query.drop_extra`).
        "a660a60a364c63f5",
    ),
    ("db/models/sql/compiler.py", "SQLCompiler.explain_query"): ("34ed32c13c2cee63",),
    (_RELATED, "ForeignObject.get_instance_value_for_fields"): ("265db6bf3cb5f541",),
    # The generic foreign key fetcher of `afetch()` (#15, PR 5; `_django/generic.py`,
    # `_django/contenttypes.py`, `fetch/generic.py`, `engine/prefetch.py`). The same digests on
    # 6.1.3, stable/6.1.x and main, checked 2026-12-22.
    (_GENERIC, "GenericForeignKeyDescriptor.__get__"): ("1e9310cfcde0ea4b",),
    (_GENERIC, "GenericForeignKeyDescriptor.fetch_one"): ("092b2286b78e1217",),
    (_GENERIC, "GenericForeignKeyDescriptor.fetch_many"): ("2466857e246ff9f0",),
    (_GENERIC, "GenericForeignKeyDescriptor.get_prefetch_querysets"): ("a7bcf326cf296613",),
    (_GENERIC, "GenericForeignKey.get_content_type"): ("bfbfc95341b37455",),
    (_CONTENT_TYPES, "ContentTypeManager.get_for_id"): ("0f935048c4b9e162",),
    (_CONTENT_TYPES, "ContentTypeManager.get_for_model"): ("4d313a855e001499",),
    (_CONTENT_TYPES, "ContentTypeManager.get_for_models"): ("e92a16016c2ce84c",),
    # The many-valued relations of `prefetch_related` (#17; `_django/prefetch.py`). The same digests
    # on 6.1.3 and stable/6.1.x, checked 2026-12-22.
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.get_prefetch_querysets"): (
        "ce0f082cb0a6e001",
    ),
    (
        _DESCRIPTORS,
        "create_forward_many_to_many_manager.ManyRelatedManager.get_prefetch_querysets",
    ): (
        "63fb3e2c4cdb8e30",
        # Django main, reviewed 2026-12-22 (main at 75c356457b9c): the through table's columns are
        # annotated as `Col(join_table, f)` instead of `extra(select=...)`: the same names and
        # values, another place in the SELECT list. The port has both (2026-12-26).
        "0fe3dfcb6316e3e2",
    ),
    (
        _GENERIC,
        "create_generic_related_manager.GenericRelatedObjectManager.get_prefetch_querysets",
    ): ("4ef21c7d005807d0",),
    # `asave()`, `acreate()` and `abulk_create()` (#20; `_django/save.py`, `_django/create.py`,
    # `_django/returning.py`, `writes/`).
    ("db/models/base.py", "Model.save"): ("3d5665ceaecbcdbd",),
    ("db/models/base.py", "Model.save_base"): ("27331abaa15d82ec",),
    ("db/models/base.py", "Model._save_parents"): ("1a2c73104d695265",),
    ("db/models/base.py", "Model._save_table"): ("023ead2f6c317831",),
    ("db/models/base.py", "Model._do_update"): ("f106203ecd5f6760",),
    ("db/models/base.py", "Model._do_insert"): ("8d08aaed91815901",),
    ("contrib/auth/base_user.py", "AbstractBaseUser.save"): ("4f1c2f2fbd289b40",),
    ("db/models/query.py", "QuerySet.create"): ("2d6476a54db0fbc7",),
    ("db/models/query.py", "QuerySet.bulk_create"): ("b97abf8f8a85be6a",),
    ("db/models/query.py", "QuerySet._handle_order_with_respect_to"): ("013ddad9265e36a3",),
    ("db/models/query.py", "QuerySet._batched_insert"): ("b42872ddf635991a",),
    ("db/models/query.py", "QuerySet._insert"): ("1b6b7361cd4373cd",),
    ("db/models/query.py", "QuerySet._update"): ("ece71de506329eb0",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.execute_sql"): ("746f3cdabb4f4313",),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.execute_returning_sql"): ("b655d0854dcdeb69",),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.create"): (
        "f105acb297dc73ca",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.create"): (
        "315108d3c2595f81",
    ),
    # #21 (ADR-0014 Decision 12)
    ("db/models/query.py", "QuerySet.get_or_create"): ("5e97a934d530d773",),
    ("db/models/query.py", "QuerySet.update_or_create"): ("6693eee91f18299e",),
    ("db/models/query.py", "QuerySet.bulk_update"): ("1dd7b9dd184aab36",),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.get_or_create"): (
        "c47bf3619909f130",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.update_or_create"): (
        "8859546fca686929",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.get_or_create"): (
        "6a343349681a20a8",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.update_or_create"): (
        "601412b9f0001dad",
    ),
    # The writes of the related managers (#129, ADR-0021)
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager._clear"): (
        "1ce8aaeb53389970",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.add"): (
        "3c0198005d6d61d2",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.clear"): (
        "796db10a14d286ca",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.remove"): (
        "8d0e9122f5d9da3c",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.set"): (
        "cfc0a78e4483b5c8",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._add_base"): (
        "d6823b671881907d",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._add_items"): (
        "a974abade54195cb",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._clear_base"): (
        "424043eb6fe837ca",
    ),
    (
        _DESCRIPTORS,
        "create_forward_many_to_many_manager.ManyRelatedManager._get_missing_target_ids",
    ): ("70ecdab1d5b4a285",),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._remove_base"): (
        "6344ce7d8647b243",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._remove_items"): (
        "1634f61ffcdc5a12",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.add"): (
        "e3c681108db80417",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.clear"): (
        "5ac3c624704e0f93",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.create"): (
        "952c3f46ead05986",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.get_or_create"): (
        "9ce296bf5a35ba9a",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.remove"): (
        "fbe13ca0590af760",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.set"): (
        "28616eb3f6b907f2",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.set_base"): (
        "c6e3e5299ba5e480",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.update_or_create"): (
        "160f7bcff196825c",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager._clear"): (
        "5b9c1cdb4f8a61f7",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.add"): ("e4bef7380959eece",),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.clear"): (
        "b020649594a0598c",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.remove"): (
        "8a14dbd265a90891",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.set"): ("9acf8e2c0c8ed5fa",),
    # raw() (#130, ADR-0022)
    ("db/models/query.py", "RawModelIterable.__iter__"): ("5e935b7086a98487",),
    ("db/models/query.py", "RawQuerySet.columns"): ("28f1321d8134167c",),
    ("db/models/query.py", "RawQuerySet.model_fields"): ("433e7a2efcc5bd3c",),
    ("db/models/query.py", "RawQuerySet.resolve_model_init_order"): ("dcd11508713566d5",),
    ("db/models/sql/query.py", "RawQuery._execute_query"): ("41990cb99de202ff",),
    ("db/models/sql/query.py", "RawQuery.get_columns"): ("7e10eaa9a3c71ffd",),
    # a default with a declared async version (#132, ADR-0023)
    ("db/models/fields/related.py", "ForeignKey.get_default"): ("a89efb9c3e7133b0",),
}

# The functions whose port has a branch per release (`_django.release.AFTER_6_1`): the installed digest must be the
# one that branch was written for, so that a 6.1.x which takes the change over fails although both are reviewed.
BY_RELEASE: tuple[tuple[str, str], ...] = (
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.pre_sql_setup"),
    ("db/models/sql/query.py", "Query.get_aggregation"),
    ("db/models/query.py", "ValuesIterable.__iter__"),
    ("db/models/query.py", "NamedValuesListIterable.__iter__"),
    ("db/models/query.py", "QuerySet.in_bulk"),
    ("db/models/query.py", "QuerySet.contains"),
    (
        _DESCRIPTORS,
        "create_forward_many_to_many_manager.ManyRelatedManager.get_prefetch_querysets",
    ),
)


def is_the_selected_release(key: tuple[str, str]) -> bool:
    """Whether the installed ``key`` is the function that the branch of ``AFTER_6_1`` in use was written for."""
    locked, *later = PORTED[key]
    return function_digest(*key) in (later if AFTER_6_1 else [locked])


# Called as they are, with no I/O on the paths `_django/prefetch.py` accepts.
REUSED: Pins = {
    # The Oracle driver's parameters and values (ADR-0024 Decision 4): nothing in them may send.
    (_ORACLE, "FormatStylePlaceholderCursor"): ("7bf3848dd6e95e34",),
    (_ORACLE, "OracleParam"): ("8efeef6af85e4234",),
    ("db/backends/oracle/utils.py", "BoundVar"): ("29f2a9cd85a0d686",),
    ("db/backends/oracle/utils.py", "dsn"): ("3fb353def9f62207",),
    ("db/backends/utils.py", "truncate_name"): ("cf380b9dbaa3480f",),
    # Which lists Django splits, and when it writes none: `KeyIn` splits the others (ADR-0024 Decision 11).
    ("db/models/lookups.py", "In.as_sql"): ("f5c059e405b0fa81",),
    ("db/models/lookups.py", "In.split_parameter_list_as_sql"): ("7eb9e09104fcf60a",),
    ("db/models/fields/tuple_lookups.py", "TupleLookupMixin.as_sql"): ("7a66015ac5afacb2",),
    # The order of the columns of a row, which `values()` and the many-to-many prefetch rely on.
    ("db/models/sql/compiler.py", "SQLCompiler.get_select"): (
        "c238c105cb9bee8c",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): an `extra()` column comes first only for a
        # `values()` without names, otherwise behind the columns of the model; both read it by its name.
        "f85471518ee670ed",
    ),
    # Wraps the middlewares: an error response is built in a thread (docs/guide/api-frameworks.md).
    ("core/handlers/exception.py", "convert_exception_to_response"): (
        "08a5e5170cf1f218",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): `thread_sensitive=True` instead of False, the
        # thread of the request. `request_has_a_thread()` sees that one, so the end of the request uses it too.
        "02dc3e0c75a77e3c",
    ),
    # Called on the event loop by the ASGI handler, except where `_django/middleware.py` uses the
    # thread (ADR-0018 Decision 2): they read and write headers, cookies and attributes.
    ("http/request.py", "HttpRequest.close"): ("519d86e1f61fff02",),
    ("middleware/security.py", "SecurityMiddleware.process_request"): ("89b45c5cbb88fc50",),
    ("middleware/security.py", "SecurityMiddleware.process_response"): ("c671cebea8abf381",),
    ("middleware/common.py", "CommonMiddleware.process_request"): ("777884fa5e844fdc",),
    ("middleware/common.py", "CommonMiddleware.process_response"): ("956321dd04968196",),
    ("middleware/clickjacking.py", "XFrameOptionsMiddleware.process_response"): (
        "84a7d536f3aeabf8",
    ),
    ("middleware/csp.py", "ContentSecurityPolicyMiddleware.process_request"): ("578c979261f2d39a",),
    ("middleware/csp.py", "ContentSecurityPolicyMiddleware.process_response"): (
        "27c610c25b863199",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): the nonce of a streaming response is made
        # before the header is built (3d3d943): a random string, no I/O.
        "b1eea5f0c541e864",
    ),
    ("middleware/csrf.py", "CsrfViewMiddleware.process_request"): ("78c4b65f7ed579aa",),
    ("middleware/csrf.py", "CsrfViewMiddleware.process_view"): (
        "46164be9049b38ba",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): QUERY is a safe method (5c13b5a). `check_view` runs
        # it in the thread, as it does what it does not know.
        "136757af8953bca3",
    ),
    ("middleware/csrf.py", "CsrfViewMiddleware.process_response"): ("3fff28a8bed0cc28",),
    ("contrib/sessions/middleware.py", "SessionMiddleware.process_request"): ("8d3cd3cb79611eaa",),
    ("contrib/sessions/middleware.py", "SessionMiddleware.process_response"): ("c0e04d2ef912bad2",),
    ("contrib/messages/middleware.py", "MessageMiddleware.process_request"): ("39890a4dad29c973",),
    ("contrib/messages/middleware.py", "MessageMiddleware.process_response"): ("a25da5d5985833dd",),
    ("contrib/messages/storage/base.py", "BaseStorage.update"): ("bc6ee5df49d5b1b7",),
    ("contrib/auth/middleware.py", "AuthenticationMiddleware.process_request"): (
        "07dc686ce2f14109",
    ),
    # The receivers the handler does not call when they have nothing to do, and what runs on the loop
    # below the methods above.
    ("db/__init__.py", "reset_queries"): ("24277d2299c72fbf",),
    ("db/__init__.py", "close_old_connections"): ("6310ab4256fd92c7",),
    ("core/cache/__init__.py", "close_caches"): ("48bbbf01cc6ec555",),
    ("core/cache/backends/base.py", "BaseCache.close"): ("c09a03269beacbe5",),
    ("core/handlers/base.py", "reset_urlconf"): ("930fef080fb219c3",),
    ("core/handlers/asgi.py", "ASGIHandler.run_get_response"): ("71445b6680540711",),
    ("core/handlers/asgi.py", "ASGIRequest.close"): ("51a0bf50e1b422d6",),
    ("middleware/csrf.py", "CsrfViewMiddleware._accept"): ("2785bb065ed6b300",),
    ("middleware/csrf.py", "CsrfViewMiddleware._get_secret"): ("09b9f79cfde266a8",),
    ("middleware/csrf.py", "CsrfViewMiddleware._set_csrf_cookie"): ("95603b8682f63705",),
    ("contrib/sessions/backends/base.py", "SessionBase.__init__"): ("dfb052b2837a048b",),
    ("contrib/sessions/backends/base.py", "SessionBase.is_empty"): ("1c2d43ba8b39a620",),
    ("contrib/sessions/backends/cache.py", "SessionStore.__init__"): ("2a8e282e5ce42b3e",),
    ("contrib/sessions/backends/cached_db.py", "SessionStore.__init__"): ("2a8e282e5ce42b3e",),
    ("contrib/sessions/backends/file.py", "SessionStore.__init__"): ("89100974c833c6fa",),
    ("contrib/sessions/backends/db.py", "SessionStore.__init__"): ("bef1a5d194fa2546",),
    ("contrib/messages/storage/base.py", "BaseStorage.__init__"): ("192423f063683775",),
    ("contrib/messages/storage/cookie.py", "CookieStorage.__init__"): (
        "9081c44af84ae965",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): `signer` is called `_signer`.
        "e033986b2e18b7f3",
    ),
    ("contrib/messages/storage/fallback.py", "FallbackStorage.__init__"): ("c279e733d2ece194",),
    ("contrib/messages/storage/session.py", "SessionStorage.__init__"): ("b6dac869161029e4",),
    # What our session store inherits (ADR-0026): async methods over the ones it replaces, and its codec.
    ("contrib/sessions/backends/db.py", "SessionStore.aload"): ("73cb65b54f1179f5",),
    ("contrib/sessions/backends/db.py", "SessionStore.acreate"): ("fcbb832a250223b1",),
    ("contrib/sessions/backends/db.py", "SessionStore.acreate_model_instance"): (
        "b07d5acdc3f7e0d2",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.get_model_class"): ("855ecb6fae9eb58a",),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_new_session_key"): (
        "e74ee367207f96f5",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_or_create_session_key"): (
        "28ae5850695aef1f",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_session"): ("5623df3689691fe0",),
    ("contrib/sessions/backends/base.py", "SessionBase._set_session_key"): ("66efdbe99f719d1f",),
    ("contrib/sessions/backends/base.py", "SessionBase._validate_session_key"): (
        "14c2b4efa3080cc4",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expiry_age"): ("5ca7c042613a3907",),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expiry_date"): ("c344096c30659b55",),
    ("contrib/sessions/backends/base.py", "SessionBase.aset_expiry"): ("416b7829052ba278",),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expire_at_browser_close"): (
        "5da84ed50859f17d",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aflush"): ("47cd2f23663c0ced",),
    ("contrib/sessions/backends/base.py", "SessionBase.acycle_key"): ("a071bc612dbe8808",),
    ("contrib/sessions/backends/base.py", "SessionBase.encode"): ("56e030fd95ad6e7e",),
    ("contrib/sessions/backends/base.py", "SessionBase.decode"): ("e1e69fff468a6572",),
    # What calls our authentication backend, and what it inherits (ADR-0026).
    ("contrib/auth/__init__.py", "aauthenticate"): ("6be88f6ad7c027aa",),
    ("contrib/auth/__init__.py", "alogin"): ("9f59f6869eff041f",),
    ("contrib/auth/__init__.py", "aget_user"): ("2a9a70c1a59feb82",),
    ("contrib/auth/__init__.py", "acheck_password_with_timing_attack_mitigation"): (
        "0ef73efd43dec6b6",
    ),
    ("contrib/auth/backends.py", "ModelBackend.aget_user_permissions"): ("a9e6ff43920e2fd6",),
    ("contrib/auth/backends.py", "ModelBackend.aget_group_permissions"): ("36834d96752932bc",),
    ("contrib/auth/backends.py", "ModelBackend.ahas_perm"): ("d4171ed47910f1f6",),
    ("contrib/auth/backends.py", "ModelBackend.ahas_module_perms"): ("adfef219644a7a5b",),
    ("contrib/auth/backends.py", "ModelBackend._get_user_permissions"): ("da53a208440e6925",),
    ("contrib/auth/backends.py", "ModelBackend._get_group_permissions"): ("561fd68e0101f4e2",),
    ("contrib/auth/backends.py", "BaseBackend.aget_all_permissions"): ("ac6062596eec6cd9",),
    ("contrib/auth/backends.py", "BaseBackend.ahas_perm"): ("f707165c0d5a87ae",),
    ("contrib/auth/hashers.py", "acheck_password"): ("7c2b74d403654c4c",),
    ("contrib/auth/models.py", "update_last_login"): ("b0f51f0755ebd0b5",),
    # Connects the receiver whose place ours takes.
    ("contrib/auth/apps.py", "AuthConfig.ready"): ("12a3053f16311bf2",),
    ("contrib/auth/base_user.py", "BaseUserManager.aget_by_natural_key"): ("1180cf40fb0b46ff",),
    ("test/client.py", "ClientMixin._alogin"): ("a9b1b33c6fe971c1",),
    ("test/client.py", "ClientMixin.alogin"): ("cb8baa33b569ed44",),
    ("test/client.py", "ClientMixin.aforce_login"): ("a2774efd8343d5eb",),
    # What the handler leaves to Django: loading the middlewares, and the thread of the request.
    ("core/handlers/base.py", "BaseHandler.load_middleware"): ("5bd3dcfc4e050707",),
    ("core/handlers/base.py", "BaseHandler.adapt_method_mode"): ("9078530bbc693758",),
    ("db/models/query.py", "get_prefetcher"): (
        "7ecec15d124d64cc",
        # Django main, reviewed 2026-11-30 (main at 7028aa69a231): 816ea69cb8d2 "Refs #30949 --
        # Replaced django.utils.functional.cached_property with functools.cached_property".
        # `is_to_attr_fetched` now tests `isinstance(getattr(model, to_attr, None),
        # (functools.cached_property, functional.cached_property))` instead of Django's own class
        # alone; nothing else in the function changed (512b92a493f8 only adds a comment). Harmless:
        # it still reads a class attribute only (no I/O), and for the plain forward FK the class
        # attribute is the descriptor, which has `get_prefetch_querysets` with `through_attr ==
        # to_attr`, so `is_fetched` is still `descriptor.is_cached`; `prepare_level` answers a
        # concrete field before `get_prefetcher` is called.
        "cdd939f90f9a3b0a",
    ),
    ("db/models/query.py", "normalize_prefetch_lookups"): ("5af2f9557f18d99e",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.get_queryset"): ("5d79a247e186d98b",),
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.is_cached"): ("03d9517ebb1fc2fb",),
    # Called as it is by the ported Collector (`_django/deletion.py`, ADR-0013): reads `_meta`.
    ("db/models/deletion.py", "get_candidate_relations_to_delete"): ("6cebc2180138c461",),
    # Called by the `afetch()` fetchers (#15, PR 3). The relation-value readers run no I/O once the
    # attnames they read are loaded, which `afetch()` makes sure of first (ADR-0010 Decision 2's
    # nested loads: `_django.fetch.deferred_read`, the port of `get_instance_value_for_fields`'
    # attname choice, finds a deferred one).
    (_DESCRIPTORS, "ForwardManyToOneDescriptor.RelatedObjectDoesNotExist"): ("940012d5e2131e76",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.RelatedObjectDoesNotExist"): ("064c75b6acaed9d9",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.get_queryset"): ("5c2e4c991c6c2687",),
    (_DESCRIPTORS, "ReverseOneToOneDescriptor.is_cached"): ("b305faebd8f75797",),
    (_RELATED, "ForeignObject.get_local_related_value"): ("01f658cbfffd0231",),
    (_RELATED, "ForeignObject.get_foreign_related_value"): ("7a411ee6a573bf60",),
    (_RELATED, "RelatedField.get_reverse_related_filter"): ("8b801bedd6055065",),
    (_RELATED, "RelatedField.get_forward_related_filter"): ("5f71fd138f2cce85",),
    ("db/models/base.py", "Model._is_pk_set"): ("3b6c5663032cede6",),
    ("db/models/options.py", "Options.get_ancestor_link"): ("0a8da3b911ff418f",),
    # Called by the deferred-field fetcher (#15, PR 4): `get_deferred_fields` reads `__dict__` only;
    # `ImageField.contribute_to_class` connects the `post_init` handler that
    # `_django.fetch.refuse_image_field` refuses only with dimension fields (a behaviour pin).
    ("db/models/base.py", "Model.get_deferred_fields"): ("e675e19189791431",),
    ("db/models/fields/files.py", "ImageField.contribute_to_class"): ("a59a1577f27de1aa",),
    # Run through `getattr` / `setattr` on a loaded `FileField` / `ImageField` value, no I/O:
    # `FileDescriptor.__get__` builds the `FieldFile`, never opens it; `ImageFileDescriptor.__set__`
    # updates the dimensions only when a previous value was in `__dict__` (never for a deferred
    # load); `update_dimension_fields` returns at once without dimension fields (the condition
    # `refuse_image_field` mirrors). The same digests on 6.1.3, stable/6.1.x and main (2026-12-01).
    ("db/models/fields/files.py", "ImageField.update_dimension_fields"): ("9695b06b8fa3b366",),
    ("db/models/fields/files.py", "ImageFileDescriptor.__set__"): ("dc3a12cc840f6a6e",),
    ("db/models/fields/files.py", "FileDescriptor.__get__"): ("d2c9a84028dfc594",),
    # `FileDescriptor.__set__` (a `FileField`'s value written back): a plain `__dict__` write.
    ("db/models/fields/files.py", "FileDescriptor.__set__"): ("94868c699214908f",),
    # Run by the deferred-field loads' `setattr` of a foreign key attname: it drops the cached
    # relation when the value changes (no I/O). The same digest on 6.1.3, stable/6.1.x and main
    # (2026-12-01).
    (_DESCRIPTORS, "ForeignKeyDeferredAttribute.__set__"): ("a7ada39ac8228ad2",),
    # The relation cache the ported fetchers read and fill, and that `afetch` takes the key
    # write-back's copy off and puts back (`detach_copy` / `restore_copy`, which rely on
    # `get_cached_value(default=)`): `fields_cache` dict operations, no I/O. The same digests on
    # 6.1.3, stable/6.1.x and main (2026-12-01).
    ("db/models/fields/mixins.py", "FieldCacheMixin.get_cached_value"): ("ccd719be93575196",),
    ("db/models/fields/mixins.py", "FieldCacheMixin.is_cached"): ("eb1efcca2f1e8cde",),
    ("db/models/fields/mixins.py", "FieldCacheMixin.set_cached_value"): ("d36e536571c2bea4",),
    ("db/models/fields/mixins.py", "FieldCacheMixin.delete_cached_value"): ("35ce8278eb093e53",),
    # Called by the generic foreign key fetcher (#15, PR 5): the target's QuerySet and the model a
    # ContentType names, no I/O. `one_queryset` is `get_object_for_this_type` before its `get()`.
    # The same digests on 6.1.3, stable/6.1.x and main (2026-12-22).
    (_GENERIC, "GenericForeignKeyDescriptor.is_cached"): ("03d9517ebb1fc2fb",),
    (_CONTENT_TYPES, "ContentType.get_object_for_this_type"): ("a8f6ee79857d728e",),
    (_CONTENT_TYPES, "ContentType.get_all_objects_for_this_type"): ("50755cb7a0910145",),
    (_CONTENT_TYPES, "ContentType.model_class"): ("e6bf62a6e9a0cf2d",),
    # Awaited by the engine's SendSignal request (ADR-0013 Decisions 7 and 10, review m6 of #22).
    # What we rely on: `asend` returns `[]` early, without a thread hop, when no receiver is
    # connected (or the sender's cache says NO_RECEIVERS); the sync receivers run as one group in a
    # single `sync_to_async` call before the async ones, and with no sync receiver no thread hop at
    # all; `_run_parallel` runs the async receivers as `TaskGroup` children sharing ONE copy of the
    # caller's Context, copied back into the caller's context afterwards (`_restore_context`), so
    # `pin()` must never set a mapping read before an await (review M1).
    ("dispatch/dispatcher.py", "Signal.asend"): (
        "4058b8143e42e5fd",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): the async receivers are awaited one after the
        # other in the context of the caller (5af01c5), so `_run_parallel` and `_restore_context` are gone. What we
        # rely on holds: no receiver, no thread; the synchronous ones in one `sync_to_async` call before them.
        "3d5852cbcea01f66",
    ),
    ("dispatch/dispatcher.py", "_run_parallel"): (
        "a6479c1ea7bcf23b",
        # Django main: see `Signal.asend`.
        ABSENT,
    ),
    # The delete core yields SendSignal only while `has_listeners(model)` (ADR-0013 Decision 5).
    ("dispatch/dispatcher.py", "Signal.has_listeners"): ("174d2a13803c037b",),
    # A plain model's instance is built without sending (ADR-0017): without a receiver it calls nothing.
    ("dispatch/dispatcher.py", "Signal.send"): (
        "fc3b21c229d2e006",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): as `Signal.asend`; without a receiver it calls
        # nothing.
        "3276f81933250d15",
    ),
    ("dispatch/dispatcher.py", "_restore_context"): (
        "3a85a820bb82e978",
        # Django main: see `Signal.asend`.
        ABSENT,
    ),
    # A declared query (#121, ADR-0020) runs only `process_rhs` again for another value: outside it, the SQL of
    # these lookups reads the value for a boolean column only. The active time zone is read by `get_tzname` and,
    # for `__year` of a `TimezoneMixin`, by `year_lookup_bounds_for_datetime_field`; `compile` sees every
    # expression but those of an inner query (`get_qualify_sql`). `build_lookup` passes the resolved column, and
    # no part of the filter's structure depends on the value of these lookups but None.
    ("db/models/sql/query.py", "Query.build_lookup"): ("2b196c53056d44ec",),
    ("db/models/sql/query.py", "Query.resolve_lookup_value"): ("4ca508fd14a48a06",),
    # Where a declared query may write `IS NULL` for an empty string on Oracle (#157, ADR-0020 Decision 4): how
    # `filter()` treats the two in a negated filter and in the joins. Not ported: another rule here could turn an
    # accepted query into wrong rows.
    ("db/models/sql/query.py", "Query.build_filter"): (
        "1c7a118e45ebe820",
        # Django main, reviewed 2026-12-27 (main at bb4be85f88aa): `in` and a negated `isnull` have branches of their
        # own; `exact` and `isnull=True` do the same, negated or not, and so does `in` without None.
        "ca1894c556fb7dd8",
    ),
    # Where it puts the condition it adds, and which joins it starts with.
    ("db/models/sql/query.py", "Query.add_q"): ("a55df4374aeb455c",),
    ("db/models/sql/query.py", "Query._add_q"): ("11d1ba24d2e6ebb7",),
    ("db/models/sql/query.py", "Query.join"): ("dea1118f5cadda3e",),
    ("db/models/sql/query.py", "Query.setup_joins"): ("165a65cd4fbb901e",),
    ("utils/tree.py", "Node.add"): ("ffb33b54bcead6a6",),
    # The other conditions of such a query, which are false for a missing row (`params._PLAIN`).
    ("db/models/lookups.py", "In"): (
        "dd7da63aba08f7a7",
        # Django main, reviewed 2026-12-27: None in the list also means `IS NULL`; such a list is refused.
        "55943b592977d4b7",
        # Django main, reviewed 2026-12-31 (main at 448beca884b5): the same for a list with unhashable items, whose None
        # was dropped without `rhs_contains_none` before; such a list is refused through the flag now, too.
        "f2d77a02a6ec6233",
    ),
    ("db/models/lookups.py", "IsNull"): ("e9180bfcdcd90af8",),
    ("db/models/lookups.py", "IExact"): ("9327488950d4f12c",),
    ("db/models/lookups.py", "PatternLookup"): ("699428c659b51ae8",),
    ("db/models/lookups.py", "Range"): ("bd0d9bf1d1058b69",),
    ("db/models/lookups.py", "Regex"): ("07977201f528d31e",),
    ("db/models/lookups.py", "IRegex"): ("7b798abf51673ea1",),
    # What tells a lookup that was built by hand: a filter with a keyword does not resolve its own. `Param` notes there
    # what the query has when `resolve_lookup_value()` resolves it, before the comparison is built.
    ("db/models/expressions.py", "BaseExpression.resolve_expression"): ("bbc8a6689e5b9ac5",),
    # A condition in an expression chooses its own joins, not those of the filters.
    ("db/models/query_utils.py", "Q.resolve_expression"): ("625da59c57afff3c",),
    # What `qs1 & qs2` keeps of `qs2`: its filters and joins, not its annotations.
    ("db/models/sql/query.py", "Query.combine"): (
        "057079d477098784",
        # Django main, reviewed 2026-12-27: only `extra()` is gone.
        "e6c5ba3d7300ce20",
    ),
    # The note of `Param`: only these two give a filter a name that is no column, and a QuerySet that becomes an inner query
    # keeps its own filters, with their notes.
    ("db/models/sql/query.py", "Query.solve_lookup_type"): ("c44da47ceee3a4db",),
    ("db/models/sql/query.py", "Query.resolve_expression"): ("c799622a54f34a5a",),
    ("db/models/sql/where.py", "WhereNode._resolve_node"): ("e03e2280d5dd9a6b",),
    # The joins that are made while the query is compiled.
    ("db/models/sql/compiler.py", "SQLCompiler.get_related_selections"): ("3a85b8cb3ef5f42c",),
    ("db/models/sql/compiler.py", "SQLCompiler.find_ordering_name"): (
        "7f1237708da7f6d2",
        # Django main, reviewed 2026-12-27: another way to split the name.
        "b36a228ddb3eba47",
    ),
    ("db/models/sql/compiler.py", "SQLCompiler._setup_joins"): ("ca082f1fa97c4e92",),
    ("db/models/sql/compiler.py", "SQLCompiler.get_order_by"): ("a1a277b6d2e90b3f",),
    ("db/models/fields/related_lookups.py", "RelatedIn"): (
        "748ac82c8e1d3904",
        # Django main, reviewed 2026-12-27: prepares its list once.
        "99295948e8b2b997",
    ),
    ("db/models/sql/query.py", "Query.trim_joins"): ("d0c16b0c85ea23eb",),
    ("db/models/sql/query.py", "Query.promote_joins"): ("44ee371d97181eaf",),
    ("db/models/sql/query.py", "Query.demote_joins"): ("db85137514197a5e",),
    ("db/models/sql/query.py", "Query.is_nullable"): ("efe443c5d5add082",),
    ("db/models/sql/query.py", "JoinPromoter"): (
        "98f4eb858e18ec59",
        # Django main, reviewed 2026-12-27: only the joins of an XOR differ, which may be outer in more cases.
        "d34a5577f83ca410",
    ),
    ("db/models/sql/where.py", "WhereNode.as_sql"): ("9aabf33902709ddb",),
    ("db/models/expressions.py", "BaseExpression.select_format"): ("cc19d1a0a7ea857e",),
    ("db/models/expressions.py", "Value.as_sql"): ("98873d888ab6ba0f",),
    ("db/models/expressions.py", "OrderBy.as_sql"): ("3ff0546e30d070fd",),
    ("db/models/lookups.py", "Lookup.get_source_expressions"): ("f352ea122f72430f",),
    ("db/models/lookups.py", "Lookup.resolve_expression"): ("43d7003421b9feb8",),
    ("db/models/lookups.py", "YearLookup.as_sql"): ("8b8ca8bd67fcfff7",),
    ("db/models/lookups.py", "YearLookup.year_lookup_bounds"): ("184967eb0b5790d8",),
    (
        "db/backends/base/operations.py",
        "BaseDatabaseOperations.year_lookup_bounds_for_datetime_field",
    ): ("22dd5d095d943179",),
    ("db/models/lookups.py", "Lookup.__init__"): ("d873a84d465df0e2",),
    ("db/models/lookups.py", "Lookup.process_lhs"): ("04a0e2d8a45ec5ff",),
    ("db/models/lookups.py", "Lookup.process_rhs"): ("ce48bbc52059bd90",),
    ("db/models/lookups.py", "BuiltinLookup.process_lhs"): ("4e4ed9479c71f554",),
    ("db/models/lookups.py", "BuiltinLookup.as_sql"): ("97f6b3f47bd6373f",),
    ("db/models/lookups.py", "BuiltinLookup.get_rhs_op"): ("b0dc2f5aa1a75c14",),
    ("db/models/lookups.py", "FieldGetDbPrepValueMixin.get_db_prep_lookup"): ("29c5fe94f132720e",),
    ("db/models/lookups.py", "Exact.get_prep_lookup"): ("afc110107001bbb5",),
    ("db/models/lookups.py", "Exact.as_sql"): ("c69c3de72c38cf18",),
    ("db/models/lookups.py", "IntegerFieldOverflow.process_rhs"): ("34c3024487b39c91",),
    ("db/models/lookups.py", "IntegerFieldFloatRounding.get_prep_lookup"): ("c7bbf06abff6ec17",),
    ("db/models/fields/related_lookups.py", "RelatedLookupMixin.get_prep_lookup"): (
        "c0097de386bbf328",
    ),
    ("db/models/fields/related_lookups.py", "RelatedLookupMixin.as_sql"): ("029fab04c75d2ef3",),
    ("db/models/functions/datetime.py", "TimezoneMixin.get_tzname"): ("5362101306f3cdd5",),
    # A join runs `get_extra_restriction` of its relation, and reads the types of the two columns.
    ("db/models/sql/datastructures.py", "Join.as_sql"): ("093506cec27b31bb",),
    ("db/models/fields/reverse_related.py", "ForeignObjectRel.get_extra_restriction"): (
        "a4503191e1e9ebdd",
    ),
    ("db/models/sql/compiler.py", "SQLCompiler.compile"): ("87286a65318f7851",),
    ("db/models/sql/compiler.py", "SQLCompiler.get_qualify_sql"): ("326d2891d10ea622",),
    # Called by `prefetch_related` (#17): the related managers' own QuerySets and the filter of a
    # many-valued prefetch. No I/O once the caller loaded the deferred keys and cached the
    # ContentTypes (`relation_types`); `_filter_prefetch_queryset` compiles a sliced QuerySet's
    # ordering (inside `compile_scope`), `_apply_rel_filters` reads a feature flag of the connection.
    # The same digests on 6.1.3 and stable/6.1.x, checked 2026-12-22.
    (_DESCRIPTORS, "_filter_prefetch_queryset"): ("b91876158f410f9e",),
    (_DESCRIPTORS, "ReverseManyToOneDescriptor.__get__"): ("5835abf5528cd56d",),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.__init__"): (
        "b65957cd05806381",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager._apply_rel_filters"): (
        "bf23e30bb34a61f6",
        # Django main, reviewed 2026-12-22 (main at 75c356457b9c): `connections[db].features` is read
        # only when a key value is an empty string. Same result, still no I/O.
        "9a57c275df95986b",
    ),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager.get_queryset"): (
        "ba7d60c9a9deb64b",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.__init__"): (
        "f829bfba6a9f81fe",
        # Django main, reviewed 2026-12-22 (main at 75c356457b9c): the names the port reads (`through`,
        # `source_field_name`, `query_field_name`, `prefetch_cache_name`) moved from the instance to
        # the class; the same values.
        "75abeb85e8759578",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._apply_rel_filters"): (
        "46d1ba7a3d63b318",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager.get_queryset"): (
        "250e593d0ceb7476",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.__init__"): (
        "9872dcd55c1ab24b",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager._apply_rel_filters"): (
        "34a98cf25bb43d5e",
        # Django main, reviewed 2026-12-22 (main at 75c356457b9c): the instance is added as a router
        # hint and the alias is chosen when the QuerySet runs; the prefetch fills its cache instead.
        "4c040876a506e2b8",
    ),
    (_GENERIC, "create_generic_related_manager.GenericRelatedObjectManager.get_queryset"): (
        "9b8b856c30cccc7d",
    ),
    ("db/models/query.py", "Prefetch.get_current_querysets"): ("428fd894ad699fa2",),
    # What `evaluate_list` follows: when the lookups run and what marks them done.
    ("db/models/query.py", "QuerySet._fetch_all"): ("a2425d887580c46b",),
    ("db/models/query.py", "QuerySet._prefetch_related_objects"): ("879b6f7352249987",),
    # Called by the save and bulk-create cores (#20): no I/O. The INSERT compiler calls `pre_save()` of
    # each field (user code, inside `compile_scope`).
    # What they read on the instance is written down in `_django/save.py` (`read_by`, `order_attnames`).
    ("db/models/fields/__init__.py", "Field.pre_save"): ("067cf7726a58fbe0",),
    ("db/models/fields/__init__.py", "DateField.pre_save"): ("d965880a0469099d",),
    ("db/models/fields/__init__.py", "DateTimeField.pre_save"): ("cdd56296a99b302f",),
    ("db/models/fields/__init__.py", "TimeField.pre_save"): ("4f21b5cf9c953f5a",),
    ("db/models/fields/__init__.py", "Field.get_filter_kwargs_for_object"): ("3270aa581ff56d76",),
    ("contrib/contenttypes/fields.py", "GenericForeignKey.get_filter_kwargs_for_object"): (
        "f4a4ba5b51fc0232",
    ),
    ("db/models/base.py", "Model._prepare_related_fields_for_save"): (
        "82ea60a6f38c7fe6",
        # Django main, reviewed 2026-12-26 (main at bb4be85f88aa): a database default in the attname is replaced by the
        # pk of the related object too (cef2346): it reads two attributes, no I/O.
        "c130d66c0ba1cc63",
    ),
    ("db/models/base.py", "Model._validate_force_insert"): ("eafb75ab0d304ab9",),
    ("db/models/base.py", "Model._assign_returned_values"): ("d411abd61c35ab32",),
    ("db/models/query.py", "QuerySet._prepare_for_bulk_create"): ("2ecb7777876ba341",),
    ("db/models/query.py", "QuerySet._check_bulk_create_options"): ("04f59cd065de9882",),
    ("db/models/query.py", "QuerySet._extract_model_params"): ("25d3493d769e2348",),
    ("db/models/query.py", "QuerySet._has_filters"): ("d576ddd3000b671f",),
    ("db/models/utils.py", "resolve_callables"): ("35dd1f20100fb669",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.as_sql"): ("d3e06c27dfd29f92",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.pre_save_val"): ("1200e0374a8443f3",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.prepare_value"): ("ad54cbc3634b2155",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.field_as_sql"): ("d6c2d5fc72e36ed0",),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.assemble_as_sql"): ("200f16e13cb87e3a",),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.as_sql"): ("ec09297af921b8f2",),
    (_DESCRIPTORS, "create_reverse_many_to_one_manager.RelatedManager._check_fk_val"): (
        "8c7834d5a8ca88f6",
    ),
    (
        _DESCRIPTORS,
        "create_reverse_many_to_one_manager.RelatedManager._remove_prefetched_objects",
    ): ("07b23c8af012c7ac",),
    (
        _GENERIC,
        "create_generic_related_manager.GenericRelatedObjectManager._remove_prefetched_objects",
    ): ("5d020558444cc8fc",),
    (
        _DESCRIPTORS,
        "create_forward_many_to_many_manager.ManyRelatedManager._build_remove_filters",
    ): ("237e072f4397450f",),
    (
        _DESCRIPTORS,
        "create_forward_many_to_many_manager.ManyRelatedManager._remove_prefetched_objects",
    ): ("651785116b29669b",),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._get_target_ids"): (
        "c8b18f2c9da765d3",
    ),
    (_DESCRIPTORS, "create_forward_many_to_many_manager.ManyRelatedManager._get_add_plan"): (
        "5275e4acc1472fac",
    ),
    # raw() (#130, ADR-0022): `evaluate_raw` keeps the rows where it does, and `Prefetch` refuses the wrapper
    # by its `_iterable_class`
    ("db/models/query.py", "RawQuerySet._fetch_all"): ("915d3c16c8eeef80",),
    ("db/models/query.py", "Prefetch.__init__"): ("e3400d2ce1086aa2",),
}

# Private helpers a `REUSED` function calls: covered by that function's ledger entry (they are
# neither imported nor accessed as attributes, so they have none of their own).
CALLED_BY: dict[tuple[str, str], tuple[str, str]] = {
    (_ORACLE, "OracleParam"): (_ORACLE, "FormatStylePlaceholderCursor"),
    # `KeyIn` calls them as the `as_sql` of its base class.
    ("db/models/lookups.py", "In.as_sql"): ("db/models/fields/tuple_lookups.py", "TupleIn"),
    ("db/models/lookups.py", "In.split_parameter_list_as_sql"): (
        "db/models/fields/tuple_lookups.py",
        "TupleIn",
    ),
    ("db/models/fields/tuple_lookups.py", "TupleLookupMixin.as_sql"): (
        "db/models/fields/tuple_lookups.py",
        "TupleIn",
    ),
    # `Query._add_q` counts the joins of the filters with it, for the `filter()` that `build_filter` is a part of.
    ("db/models/sql/query.py", "JoinPromoter"): ("db/models/sql/query.py", "Query.build_filter"),
    # It puts the condition that `build_filter` adds right after the comparison.
    ("utils/tree.py", "Node.add"): ("db/models/sql/query.py", "Query.build_filter"),
    ("core/handlers/exception.py", "convert_exception_to_response"): (
        "core/handlers/base.py",
        "BaseHandler",
    ),
    ("db/models/lookups.py", "YearLookup.as_sql"): ("db/models/lookups.py", "Lookup.process_rhs"),
    ("db/models/lookups.py", "YearLookup.year_lookup_bounds"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    (
        "db/backends/base/operations.py",
        "BaseDatabaseOperations.year_lookup_bounds_for_datetime_field",
    ): ("db/models/lookups.py", "Lookup.process_rhs"),
    ("db/models/expressions.py", "Value.as_sql"): (
        "db/models/sql/compiler.py",
        "SQLCompiler.compile",
    ),
    ("db/models/sql/where.py", "WhereNode.as_sql"): (
        "db/models/sql/compiler.py",
        "SQLCompiler.compile",
    ),
    ("db/models/lookups.py", "BuiltinLookup.process_lhs"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/lookups.py", "BuiltinLookup.as_sql"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/lookups.py", "BuiltinLookup.get_rhs_op"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/lookups.py", "FieldGetDbPrepValueMixin.get_db_prep_lookup"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/lookups.py", "IntegerFieldOverflow.process_rhs"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/lookups.py", "IntegerFieldFloatRounding.get_prep_lookup"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/fields/related_lookups.py", "RelatedLookupMixin.get_prep_lookup"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("db/models/fields/related_lookups.py", "RelatedLookupMixin.as_sql"): (
        "db/models/lookups.py",
        "Lookup.process_rhs",
    ),
    ("dispatch/dispatcher.py", "_run_parallel"): ("dispatch/dispatcher.py", "Signal.asend"),
    ("dispatch/dispatcher.py", "_restore_context"): ("dispatch/dispatcher.py", "Signal.asend"),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.as_sql"): (
        "db/models/sql/compiler.py",
        "SQLInsertCompiler.execute_sql",
    ),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.pre_save_val"): (
        "db/models/sql/compiler.py",
        "SQLInsertCompiler.execute_sql",
    ),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.prepare_value"): (
        "db/models/sql/compiler.py",
        "SQLInsertCompiler.execute_sql",
    ),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.field_as_sql"): (
        "db/models/sql/compiler.py",
        "SQLInsertCompiler.execute_sql",
    ),
    ("db/models/sql/compiler.py", "SQLInsertCompiler.assemble_as_sql"): (
        "db/models/sql/compiler.py",
        "SQLInsertCompiler.execute_sql",
    ),
    ("db/models/sql/compiler.py", "SQLUpdateCompiler.as_sql"): (
        "db/models/sql/compiler.py",
        "SQLUpdateCompiler.execute_returning_sql",
    ),
    ("db/__init__.py", "reset_queries"): ("core/handlers/asgi.py", "ASGIHandler.handle"),
    ("db/__init__.py", "close_old_connections"): ("core/handlers/asgi.py", "ASGIHandler.handle"),
    ("core/cache/__init__.py", "close_caches"): ("core/handlers/asgi.py", "ASGIHandler.handle"),
    ("core/handlers/base.py", "reset_urlconf"): ("core/handlers/asgi.py", "ASGIHandler.handle"),
    ("core/handlers/asgi.py", "ASGIRequest.close"): ("core/handlers/asgi.py", "ASGIHandler.handle"),
    ("contrib/auth/__init__.py", "aauthenticate"): ("contrib/auth/backends.py", "ModelBackend"),
    ("contrib/auth/__init__.py", "aget_user"): ("contrib/auth/backends.py", "ModelBackend"),
    ("contrib/auth/backends.py", "BaseBackend.aget_all_permissions"): (
        "contrib/auth/backends.py",
        "ModelBackend",
    ),
    ("contrib/auth/backends.py", "BaseBackend.ahas_perm"): (
        "contrib/auth/backends.py",
        "ModelBackend",
    ),
    ("contrib/auth/apps.py", "AuthConfig.ready"): ("contrib/auth/models.py", "update_last_login"),
    ("test/client.py", "ClientMixin._alogin"): ("test/client.py", "AsyncClient"),
    ("test/client.py", "ClientMixin.alogin"): ("test/client.py", "AsyncClient"),
    ("test/client.py", "ClientMixin.aforce_login"): ("test/client.py", "AsyncClient"),
    ("contrib/sessions/backends/base.py", "SessionBase.__init__"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/cache.py", "SessionStore.__init__"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/cached_db.py", "SessionStore.__init__"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/file.py", "SessionStore.__init__"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.__init__"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.is_empty"): (
        "contrib/sessions/middleware.py",
        "SessionMiddleware",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.aload"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.acreate"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.acreate_model_instance"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/db.py", "SessionStore.get_model_class"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_new_session_key"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_or_create_session_key"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._aget_session"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._set_session_key"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase._validate_session_key"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expiry_age"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expiry_date"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aset_expiry"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aget_expire_at_browser_close"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.aflush"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.acycle_key"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.encode"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/sessions/backends/base.py", "SessionBase.decode"): (
        "contrib/sessions/backends/db.py",
        "SessionStore",
    ),
    ("contrib/messages/storage/cookie.py", "CookieStorage.__init__"): (
        "contrib/messages/middleware.py",
        "MessageMiddleware",
    ),
    ("contrib/messages/storage/fallback.py", "FallbackStorage.__init__"): (
        "contrib/messages/middleware.py",
        "MessageMiddleware",
    ),
    ("contrib/messages/storage/session.py", "SessionStorage.__init__"): (
        "contrib/messages/middleware.py",
        "MessageMiddleware",
    ),
}

# The modules that carry the `# Ported from` headers of the pinned functions.
PORT_FILES = (
    "_django/client.py",
    "_django/passwords.py",
    "_django/user_model.py",
    "auth/backends.py",
    "_django/oracle_params.py",
    "drivers/oracle/connection.py",
    "drivers/oracle/errors.py",
    "drivers/oracle/settings.py",
    "engine/cores.py",
    "_django/prefetch.py",
    "_django/lookups.py",
    "_django/instances.py",
    "_django/handler.py",
    "_django/middleware.py",
    "engine/prefetch.py",
    "engine/deferred.py",
    "_django/query.py",
    "_django/reads.py",
    "_django/aggregation.py",
    "engine/materialize.py",
    "_django/in_bulk.py",
    "engine/iterate.py",
    "_django/update.py",
    "_django/deletion.py",
    "engine/write.py",
    "transaction/atomic.py",
    "deletion/collect.py",
    "deletion/delete.py",
    "deletion/api.py",
    "sessions/db.py",
    "_django/fetch.py",
    "_django/deferred.py",
    "_django/refresh.py",
    "_django/generic.py",
    "_django/contenttypes.py",
    "fetch/generic.py",
    "fetch/field.py",
    "fetch/forward.py",
    "fetch/reverse.py",
    "fetch/api.py",
    "_django/save.py",
    "_django/create.py",
    "_django/returning.py",
    "writes/save.py",
    "writes/bulk.py",
    "writes/api.py",
    "_django/relations.py",
    "relations/many.py",
    "relations/reverse.py",
    "_django/raw.py",
)

_HEADER = re.compile(r"^ *# Ported from django/(?P<path>\S+?)::(?P<names>.+?) @ ", re.MULTILINE)


def _find(module: ast.Module, qualname: str) -> ast.AST | None:
    node: ast.AST | None = module
    for part in qualname.split("."):
        if node is None:
            return None
        node = next((child for child in _definitions(node) if child.name == part), None)
    return node


def _definitions(node: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    """The functions and classes defined in the body of ``node``, those inside an ``if`` included (a related
    manager has ``remove()`` only for a nullable foreign key)."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield child
        elif isinstance(child, ast.If):
            yield from _definitions(child)


def _forget_eager_imports(tree: ast.AST) -> None:
    """Python 3.15 says of every import statement whether it is a lazy one. Without the field where it is
    not, the digest is that of the older versions; a lazy import still changes it."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom) and not getattr(node, "is_lazy", 1):
            del node.is_lazy  # ty: ignore[missing-attribute]


def function_digest(path: str, qualname: str, root: Path | None = None) -> str:
    """The digest of ``qualname``'s AST in ``<root>/<path>``; ``root`` is a ``django`` package
    directory, the installed one by default (another one: a scratch copy of Django main). ``ABSENT``
    when it is neither there nor where ``MOVED`` says."""
    places = [(path, qualname), *([MOVED[path, qualname]] if (path, qualname) in MOVED else [])]
    for file, name in places:
        source = (root or _DJANGO) / file
        found = _find(ast.parse(source.read_text("utf-8")), name) if source.is_file() else None
        if found is not None:
            _forget_eager_imports(found)
            dump = ast.dump(found, include_attributes=False, **_DUMP_OPTIONS)
            return hashlib.sha256(dump.encode()).hexdigest()[:16]
    return ABSENT


def digest_of(source: str, root: Path) -> str:
    """The digest of the function ``f`` in ``source``, written to a file under ``root``."""
    (root / "module.py").write_text(source, encoding="utf-8")
    return function_digest("module.py", "f", root=root)


def installed_digests(pins: Pins) -> dict[tuple[str, str], str]:
    """The digest of each function of ``pins`` in the installed Django."""
    return {key: function_digest(*key) for key in pins}


def unreviewed(pins: Pins) -> dict[tuple[str, str], str]:
    """The functions of ``pins`` whose installed AST has a digest outside their reviewed set, with
    that digest (empty when every one is reviewed)."""
    current = installed_digests(pins)
    return {key: digest for key, digest in current.items() if digest not in pins[key]}


def first_digests(pins: Pins) -> set[str]:
    """The digest of the locked version of each function of ``pins``."""
    return {reviewed[0] for reviewed in pins.values()}


def without_the_installed_digest(pins: Pins) -> Pins:
    """``pins`` with the installed digest of each function removed from its reviewed set: what the
    table looks like when an upstream change has not been reviewed yet."""
    current = installed_digests(pins)
    return {
        key: tuple(digest for digest in reviewed if digest != current[key])
        for key, reviewed in pins.items()
    }


def ledger_version(key: tuple[str, str]) -> str:
    """The ``verified_against`` of the ledger entry that covers the function ``key`` names: an
    ``[[internal]]`` entry naming it or its class, else an ``[[attribute]]`` entry of its class (a
    reused method called through registered attributes of its class, such as
    ``ForeignKeyDeferredAttribute.__set__`` behind ``ForeignKeyDeferredAttribute.field``); a private
    helper of ``CALLED_BY`` is covered by the entry of the function that calls it."""
    key = CALLED_BY.get(key, key)
    module = "django." + key[0].removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    names = {key[1], key[1].split(".")[0]}  # a ported method is named in full, a class by itself
    ledger = tomllib.loads(_LEDGER.read_text(encoding="utf-8"))
    found = next(
        (
            entry
            for entry in ledger["internal"]
            if entry["module"] == module and names & set(entry["names"])
        ),
        None,
    )
    if found is None and "." in key[1]:
        owner = f"{module}.{key[1].split('.')[0]}"
        found = next((entry for entry in ledger["attribute"] if entry["owner"] == owner), None)
    if found is None:
        raise LookupError(f"no ledger entry covers {key[1]} in {module}")
    return found["verified_against"]


def locked_django_version() -> str:
    """The Django version ``uv.lock`` pins (the canary installs Django main without re-syncing,
    so this stays the locked release there too)."""
    packages = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    return next(package["version"] for package in packages if package["name"] == "django")


def copy_with_one_change(key: tuple[str, str], root: Path, old: str, new: str) -> Path:
    """A ``django`` package directory under ``root`` holding the installed module of ``key`` with
    ``old`` replaced by ``new`` (for checking that ``function_digest`` reads ``root``)."""
    target = root / key[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (_DJANGO / key[0]).read_text(encoding="utf-8")
    if old not in source:
        raise LookupError(f"{old!r} is not in django/{key[0]}")
    target.write_text(source.replace(old, new, 1), encoding="utf-8")
    return root


def digests_of_a_moved_function(root: Path) -> tuple[str, str]:
    """The installed digest of a function of ``MOVED``, and the one of a Django that has it at the new place only."""
    (old, new), *_ = MOVED.items()
    installed = next(
        _DJANGO / file for file, name in (new, old) if function_digest(file, name) != ABSENT
    )
    target = root / new[0]
    target.parent.mkdir(parents=True)
    target.write_text(installed.read_text(encoding="utf-8"), encoding="utf-8")
    return function_digest(*old), function_digest(*old, root=root)


def ledger_version_of(pins: Pins) -> str:
    """The one ``verified_against`` of the ledger entries that cover ``pins``."""
    (version,) = {ledger_version(key) for key in pins}
    return version


def stale_first_digests(pins: Pins, installed: str) -> dict[tuple[str, str], str]:
    """When the ``installed`` Django is the ``verified_against`` version of a function, its first
    reviewed digest must be the installed one: the functions where it is not, with the installed
    digest. Nothing is checked against another version (the canary on Django main)."""
    return {
        key: digest
        for key, digest in installed_digests(pins).items()
        if ledger_version(key) == installed and pins[key][0] != digest
    }


def with_another_reviewed_digest_first(pins: Pins) -> Pins:
    """``pins`` with another reviewed digest in front of each set, so the installed one is not the
    first: what the table looks like on Django main after an upstream change was reviewed."""
    return {key: ("0" * 16, *reviewed) for key, reviewed in pins.items()}


def header_names() -> set[tuple[str, str]]:
    """``(path, name)`` of every function the ``# Ported from`` headers of ``PORT_FILES`` name."""
    names: set[tuple[str, str]] = set()
    for relative in PORT_FILES:
        text = (_SRC / relative).read_text(encoding="utf-8")
        for match in _HEADER.finditer(text):
            names.update((match["path"], name.strip()) for name in match["names"].split(","))
    return names
