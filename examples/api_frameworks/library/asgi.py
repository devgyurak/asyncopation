import os

from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "library.settings")
application = LifespanApp(get_asgi_application())
