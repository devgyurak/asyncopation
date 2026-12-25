from django.urls import path

from harness.catalog.models import Account
from harness.site import deletes, views

urlpatterns = [
    path("health/", views.health),
    path("ready/", views.ready),
    path("diag/pool", views.diag_pool),
    path("sync/book/<int:pk>/", views.sync_book),
    path("sync/dashboard/", views.sync_dashboard),
    path("sync/books-with-authors/", views.sync_books_with_authors),
    path("sync/orders/", views.sync_create_order),
    path("sync/authors/<int:pk>/delete/", deletes.sync_delete_author),
    path("sync/accounts/<int:pk>/delete/", deletes.sync_delete_author, {"model": Account}),
    path("core/book/<int:pk>/", views.core_book),
    path("core/dashboard/", views.core_dashboard),
    path("core/books-with-authors/", views.core_books_with_authors),
    path("core/orders/", views.core_create_order),
    path("core/authors/<int:pk>/delete/", deletes.core_delete_author),
    path("core/accounts/<int:pk>/delete/", deletes.core_delete_author, {"model": Account}),
    path("aopt/book/<int:pk>/", views.aopt_book),
    path("aopt/dashboard/", views.aopt_dashboard),
    path("aopt/books-with-authors/", views.aopt_books_with_authors),
    path("aopt/orders/", views.aopt_create_order),
    path("aopt/orders/with-django/", views.aopt_save_with_django),
    path("aopt/authors/<int:pk>/delete/", deletes.aopt_delete_author),
    path("aopt/accounts/<int:pk>/delete/", deletes.aopt_delete_author, {"model": Account}),
]
