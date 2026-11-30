"""Self-check of the catalog models that exist only where the backend supports them
(`required_db_features`): the seed creates what the tests expect (`DbDefaultChild`, DB_SET_DEFAULT,
PostgreSQL only)."""

import pytest
from django.apps import apps

from harness.seed import DB_SET_DEFAULT_EXPECTED_COUNTS
from tests.support.backends import DB_SET_DEFAULT_ONLY

pytestmark = DB_SET_DEFAULT_ONLY


@pytest.mark.parametrize(("model_name", "expected"), list(DB_SET_DEFAULT_EXPECTED_COUNTS.items()))
async def test_seed_creates_expected_db_set_default_row_counts(readonly_db, model_name, expected):
    # given
    model = apps.get_model("catalog", model_name)
    # when
    count = await model.objects.acount()
    # then
    assert count == expected
