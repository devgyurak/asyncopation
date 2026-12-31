"""``ASYNCOPATION["engine"]``: a project backend beside Asyncopation's own wrapper (ADR-0027 Decision 11)."""

import logging

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.connection import configure, engines, registry
from asyncopation.connection.lifecycle import ensure_driver
from tests.support.lifecycle.fakes import FAKE_ENGINE, PG_ENGINE
from tests.support.rollback.cases import aliases_of

PROJECT_ENGINE = "myproject.db.backends.postgresql"


@pytest.fixture
def pg_factory(fake, monkeypatch):
    """The fake engine factory also serves the canonical PostgreSQL ENGINE key."""
    monkeypatch.setitem(engines.FACTORIES, PG_ENGINE, engines.FACTORIES[FAKE_ENGINE])
    return fake


async def test_a_project_backend_with_the_engine_key_uses_the_canonical_engine(pg_factory):
    # given
    pg_factory.override("default", ENGINE=PROJECT_ENGINE, ASYNCOPATION={"engine": PG_ENGINE})
    # when
    configure()
    driver = await ensure_driver("default")
    # then
    config = registry.configs()["default"]
    assert config.engine_name == PG_ENGINE
    assert config.error is None
    assert driver.is_open  # ty: ignore[missing-attribute] - the fake driver


async def test_a_canonical_engine_beside_the_same_value_is_accepted(pg_factory):
    # given
    pg_factory.override("default", ENGINE=PG_ENGINE, ASYNCOPATION={"engine": PG_ENGINE})
    # when
    configure()
    driver = await ensure_driver("default")
    # then
    assert driver.is_open  # ty: ignore[missing-attribute] - the fake driver
    assert registry.configs()["default"].engine_name == PG_ENGINE


async def test_a_project_backend_without_the_engine_key_is_still_unsupported(fake):
    # given
    fake.override("default", ENGINE=PROJECT_ENGINE)
    configure()
    # when / then
    with pytest.raises(ImproperlyConfigured, match="not supported"):
        await ensure_driver("default")


async def test_an_engine_that_contradicts_the_canonical_engine_is_refused(pg_factory):
    # given
    pg_factory.override(
        "default", ENGINE=PG_ENGINE, ASYNCOPATION={"engine": "django.db.backends.oracle"}
    )
    # when
    configure()
    # then
    assert isinstance(registry.configs()["default"].error, ImproperlyConfigured)


async def test_an_engine_that_contradicts_the_canonical_engine_raises_at_open(pg_factory):
    # given
    pg_factory.override(
        "default", ENGINE=PG_ENGINE, ASYNCOPATION={"engine": "django.db.backends.oracle"}
    )
    configure()
    # when / then
    with pytest.raises(ImproperlyConfigured, match="engine"):
        await ensure_driver("default")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("myproject.nope", id="unknown"),
        pytest.param(None, id="none"),
        pytest.param(5, id="number"),
        pytest.param("", id="empty"),
    ],
)
async def test_an_unknown_engine_value_is_refused_and_configure_survives(pg_factory, value):
    # given
    pg_factory.override("default", ENGINE=PROJECT_ENGINE, ASYNCOPATION={"engine": value})
    # when
    configure()
    # then
    assert isinstance(registry.configs()["default"].error, ImproperlyConfigured)
    with pytest.raises(ImproperlyConfigured):
        await ensure_driver("default")


@pytest.mark.parametrize(
    "gis_engine",
    [
        "django.contrib.gis.db.backends.postgis",
        "django.contrib.gis.db.backends.mysql",
        "django.contrib.gis.db.backends.oracle",
        "django.contrib.gis.db.backends.spatialite",
    ],
)
async def test_a_gis_engine_is_refused_even_with_the_engine_key(pg_factory, gis_engine):
    # given
    pg_factory.override("default", ENGINE=gis_engine, ASYNCOPATION={"engine": PG_ENGINE})
    # when
    configure()
    # then
    assert isinstance(registry.configs()["default"].error, ImproperlyConfigured)
    with pytest.raises(ImproperlyConfigured, match="gis"):
        await ensure_driver("default")


async def test_a_malformed_asyncopation_does_not_break_configure(fake):
    # given
    fake.override("default", ENGINE=PG_ENGINE, ASYNCOPATION=["password"])
    # when
    result = configure()
    # then
    assert result is None
    assert isinstance(registry.configs()["default"].error, ImproperlyConfigured)


async def test_a_project_engine_change_after_configure_is_refused(pg_factory):
    # given
    pg_factory.override("default", ENGINE=PROJECT_ENGINE, ASYNCOPATION={"engine": PG_ENGINE})
    configure()
    pg_factory.override("default", ASYNCOPATION={"engine": "django.db.backends.oracle"})
    # when / then
    with pytest.raises(ImproperlyConfigured, match="DATABASES changed since configure"):
        await ensure_driver("default")


async def test_rollback_test_case_includes_an_alias_with_a_project_engine(pg_factory):
    # given
    pg_factory.override("default", ENGINE=PROJECT_ENGINE, ASYNCOPATION={"engine": PG_ENGINE})
    configure()
    # when
    aliases = aliases_of(["default"])
    # then
    assert aliases == ["default"]


def test_alias_config_repr_hides_the_password():
    # given
    from asyncopation.connection.registry import AliasConfig

    config = AliasConfig(
        PG_ENGINE,
        {
            "PASSWORD": "secret-settings-password",
            "OPTIONS": {"password": "secret-options-password"},
            "ASYNCOPATION": {"password": "secret-async-password"},
        },
        True,
        "UTC",
    )
    # when
    text = repr(config)
    # then
    assert "secret-settings-password" not in text
    assert "secret-options-password" not in text
    assert "secret-async-password" not in text


async def test_an_invalid_engine_value_is_not_echoed_in_logs_errors_or_repr(pg_factory, caplog):
    # given
    caplog.set_level(logging.WARNING)
    secret = {"password": "engine-secret-credential"}
    pg_factory.override("default", ENGINE=PROJECT_ENGINE, ASYNCOPATION={"engine": secret})
    # when
    configure()
    config = registry.configs()["default"]
    text = f"{config!r}\n{caplog.text}\n{config.error}"
    # then
    assert "engine-secret-credential" not in text
    assert config.error is not None
    assert "must be one of" in str(config.error)
    assert "dict" in str(config.error)
    with pytest.raises(ImproperlyConfigured, match="must be one of"):
        await ensure_driver("default")


async def test_a_prepare_error_on_a_project_backend_keeps_the_canonical_engine_name(fake):
    # given
    fake.override(
        "default",
        ENGINE=PROJECT_ENGINE,
        ASYNCOPATION={"engine": PG_ENGINE, "password": "not-a-function"},
    )
    # when
    configure()
    # then
    config = registry.configs()["default"]
    assert config.engine_name == PG_ENGINE
    assert isinstance(config.error, ImproperlyConfigured)
    assert aliases_of(["default"]) == ["default"]
