"""``manage.py check`` names the models that ``asave()`` refuses (ADR-0014 Decision 2)."""

from django.core import checks

from asyncopation.apps import check_save_overrides
from tests.support.save_check import reported


def test_a_model_with_aobjects_and_its_own_save_is_reported():
    # when
    messages = reported()
    # then: not the one without aobjects, nor the one with an asave() of its own
    assert messages == [("asyncopation.W001", "OwnSave"), ("asyncopation.W001", "Inherited")]


def test_the_check_is_registered_for_the_installed_apps():
    # when
    registered = checks.registry.registry.get_checks()
    # then
    assert check_save_overrides in registered
    assert check_save_overrides(None) == []
