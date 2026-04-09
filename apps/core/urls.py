from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("species", views.SpeciesViewSet, basename="species")
router.register("breeds", views.BreedViewSet, basename="breeds")
router.register("locations", views.LocationViewSet, basename="locations")
router.register("groups", views.HousingGroupViewSet, basename="groups")
router.register("animals", views.AnimalViewSet, basename="animals")
router.register("identifiers", views.AnimalIdentifierViewSet, basename="identifiers")
router.register("attachments", views.AttachmentViewSet, basename="attachments")

urlpatterns = [
    path("", include(router.urls)),
]
