from rest_framework.routers import DefaultRouter

from .views import NotificationRuleViewSet, NotificationViewSet

router = DefaultRouter()
router.register("notifications", NotificationViewSet, basename="notification")
router.register("notification-rules", NotificationRuleViewSet, basename="notificationrule")

urlpatterns = router.urls
