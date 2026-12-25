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
    "library",
]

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
