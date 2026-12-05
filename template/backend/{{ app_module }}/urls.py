from rest_framework.routers import DefaultRouter

router = DefaultRouter()
# router.register("things", ThingViewSet, basename="thing")

urlpatterns = router.urls
