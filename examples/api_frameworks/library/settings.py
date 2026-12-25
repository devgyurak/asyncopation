"""Settings of the example. The API frameworks need nothing here that is special to Asyncopation."""

SECRET_KEY = "an-example-key-that-is-long-enough-to-be-accepted"
DEBUG = True
ALLOWED_HOSTS = ["*"]
USE_TZ = True
ROOT_URLCONF = "library.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

INSTALLED_APPS = [
    "asyncopation",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",  # adrf
    "dmr",  # django-modern-rest
    "django_bolt",
    "library",
]

TEMPLATES = [  # the documentation page of django-ninja, /ninja/docs
    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True},
]

BOLT_API = ["library.bolt_api:api"]

REST_FRAMEWORK = {
    # The defaults, session and basic authentication, read the user with Django's ORM.
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "127.0.0.1",
        "PORT": 25432,
        "NAME": "asyncopation",
        "USER": "asyncopation",
        "PASSWORD": "asyncopation",
    }
}
