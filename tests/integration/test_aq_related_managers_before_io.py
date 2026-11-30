"""Related-manager errors Django raises before `aq()` or any driver (issue #18).

No module-wide `XFAIL_UNTIL_ASYNCMY` here: these pass on every backend (including MySQL and
MariaDB before #7); a strict xfail would turn them red there.
"""

import pytest

from harness.catalog.models import Author
from tests.support.related_managers import (
    build_error,
    clear_content_type_cache,
    descriptor_error,
    related_differential,
    subject_owner,
    unsaved_owner,
)


@pytest.mark.parametrize(
    "subject",
    ["reverse-fk", "forward-m2m", "reverse-m2m", "composite-pk-reverse-fk"],
)
async def test_aq_of_the_related_manager_of_an_unsaved_instance_raises_the_sync_error(
    async_env, subject
):
    # given
    owner = unsaved_owner(subject)
    # when
    result = await related_differential(owner, subject, "alist")
    # then
    assert result.sync_outcome.error == "builtins.ValueError"
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("subject", ["generic-author", "generic-book"])
async def test_a_generic_relation_on_a_cold_content_type_cache_raises_in_the_descriptor(
    async_env, isolated_content_types, subject
):
    # given: Django's descriptor looks the ContentType up synchronously, before `aq()` is called
    # (a documented limit, ADR-0012); reading the owner filled the cache, so clear it again
    owner = await subject_owner(subject)
    clear_content_type_cache()
    # when
    error = await descriptor_error(owner, subject)
    # then
    assert error == "django.core.exceptions.SynchronousOnlyOperation"


async def test_an_exclude_through_a_generic_relation_on_a_cold_content_type_cache_raises(
    async_env, isolated_content_types
):
    # when: `Query.split_exclude` looks the ContentType up while the QuerySet is built, before
    # `aq()` (a documented limit, ADR-0012)
    error = await build_error(lambda: Author.objects.exclude(comments__body="on author-1"))
    # then
    assert error == "django.core.exceptions.SynchronousOnlyOperation"
