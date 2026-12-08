from django.urls import path

from . import views

urlpatterns = [
    path("departures", views.departures, name="departures"),
    path("archive", views.archive, name="archive"),
]
