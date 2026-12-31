from __future__ import annotations

from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser as DjangoUser
from django.contrib.auth.base_user import BaseUserManager
from django.db import models

from asyncopation import async_override
from asyncopation.writes import asave_base

AbstractBaseUser: Any = DjangoUser  # django-types knows neither its `Meta` nor `asave()`


class Base(AbstractBaseUser):
    email = models.CharField(max_length=50, unique=True)
    USERNAME_FIELD = "email"
    objects: ClassVar[Any] = BaseUserManager()

    class Meta:
        abstract = True


class Plain(Base):
    pass


class SavesInSync(Base):
    def save(self, **kwargs: Any) -> None:
        super().save(**kwargs)


class SavesBoth(Base):
    def save(self, **kwargs: Any) -> None:
        super().save(**kwargs)

    @async_override
    async def asave(self, **kwargs: Any) -> None:
        await asave_base(self, **kwargs)


class NotUnique(Base):
    email = models.CharField(max_length=50)


class UniqueByConstraint(Base):
    email = models.CharField(max_length=50)

    class Meta(Base.Meta):
        constraints: ClassVar[list[Any]] = [
            models.UniqueConstraint(fields=["email"], name="one_email")
        ]


class NoLastLogin(Base):
    last_login = None
