from datetime import UTC

from django.utils.translation import gettext, gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, status, viewsets
from rest_framework import serializers as drf_serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.services import get_client_ip

from .models import User, UserActionLog
from .permissions import RBACPermission, TenantPermission
from .serializers import (
    LoginSerializer,
    TenantSerializer,
    UserActionLogSerializer,
    UserCreateSerializer,
    UserSerializer,
)
from .services import log_action


@extend_schema(
    request=inline_serializer("LoginRequest", {"email": drf_serializers.EmailField(),
                                               "password": drf_serializers.CharField()}),
    responses={200: inline_serializer("LoginResponse", {"access": drf_serializers.CharField(),
                                                        "refresh": drf_serializers.CharField(),
                                                        "user": UserSerializer()}),
               400: OpenApiTypes.OBJECT, 401: OpenApiTypes.OBJECT, 429: OpenApiTypes.OBJECT},
    summary=gettext_lazy("Вход: пара JWT (access 8 ч, refresh 7 дн.)"),
)
class LoginView(APIView):
    """POST /api/auth/login/ — получить JWT-токены."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data, context={"request": request})
        # Без исключения: при ATOMIC_REQUESTS DRF откатывает транзакцию на
        # исключениях, и запись аудита о неудачном входе пропала бы.
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        user = serializer.validated_data["user"]
        refresh = RefreshToken.for_user(user)

        log_action(
            user=user,
            action="login",
            ip_address=get_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )

        return Response({
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": UserSerializer(user).data,
        })


@extend_schema(
    request=inline_serializer("LogoutRequest", {"refresh": drf_serializers.CharField()}),
    responses={205: None, 400: OpenApiTypes.OBJECT},
    summary=gettext_lazy("Выход: отзыв refresh и текущего access-токена"),
)
class LogoutView(APIView):
    """
    POST /api/auth/logout/ — выход: отзываются refresh-токен и текущий
    access-токен (иначе украденный access работал бы до истечения).
    """

    def post(self, request):
        from datetime import datetime

        from rest_framework_simplejwt.exceptions import TokenError

        from apps.licensing.models import TokenBlacklist

        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response({"detail": gettext("Refresh token обязателен.")}, status=status.HTTP_400_BAD_REQUEST)
        try:
            refresh = RefreshToken(refresh_token)
        except TokenError as exc:
            return Response({"detail": gettext('Refresh-токен недействителен: {exc}').format(exc=exc)}, status=status.HTTP_400_BAD_REQUEST)
        if str(refresh.get("user_id")) != str(request.user.pk):
            return Response({"detail": gettext("Refresh-токен принадлежит другому пользователю.")},
                            status=status.HTTP_400_BAD_REQUEST)
        refresh.blacklist()

        access = getattr(request, "auth", None)
        if access is not None and access.get("jti"):
            TokenBlacklist.objects.get_or_create(
                jti=access["jti"],
                defaults={
                    "token_type": "user",
                    "revoked_by": request.user,
                    "expires_at": datetime.fromtimestamp(access["exp"], tz=UTC),
                    "reason": "logout",
                },
            )

        log_action(
            user=request.user, action="logout",
            ip_address=get_client_ip(request), user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
        return Response(status=status.HTTP_205_RESET_CONTENT)


class MeView(generics.RetrieveAPIView):
    """GET /api/auth/me/ — текущий пользователь."""

    serializer_class = UserSerializer

    def get_object(self):
        return self.request.user


class UserViewSet(viewsets.ModelViewSet):
    """CRUD пользователей — только admin."""

    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "user:manage"
    write_permission = "user:manage"
    serializer_class = UserSerializer
    queryset = User.objects.none()  # модель для OpenAPI; данные — get_queryset()

    def get_serializer_class(self):
        if self.action == "create":
            return UserCreateSerializer
        return UserSerializer

    def get_queryset(self):
        if self.request.user.tenant_id:
            return User.objects.filter(tenant=self.request.user.tenant)
        return User.objects.none()

    def perform_create(self, serializer):
        user = serializer.save(tenant=self.request.user.tenant)
        log_action(
            user=self.request.user,
            action="user_created",
            object_type="User",
            object_id=user.id,
            ip_address=get_client_ip(self.request),
        )

    def perform_destroy(self, instance):
        if instance.pk == self.request.user.pk:
            from rest_framework.exceptions import ValidationError

            # как и в web-панели: администратор не может отключить сам себя
            raise ValidationError({"detail": gettext("Нельзя деактивировать собственную учётную запись.")})
        log_action(
            user=self.request.user,
            action="user_deleted",
            object_type="User",
            object_id=instance.id,
            ip_address=get_client_ip(self.request),
        )
        instance.is_active = False
        instance.save(update_fields=["is_active"])


class TenantDetailView(generics.RetrieveUpdateAPIView):
    """GET/PATCH /api/tenant/ — настройки хозяйства (только admin)."""

    serializer_class = TenantSerializer
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "tenant:settings"
    write_permission = "tenant:settings"

    def get_object(self):
        return self.request.user.tenant


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/audit-log/ — только admin."""

    serializer_class = UserActionLogSerializer
    queryset = UserActionLog.objects.none()  # модель для OpenAPI; данные — get_queryset()
    permission_classes = [IsAuthenticated, TenantPermission, RBACPermission]
    read_permission = "audit:read"
    write_permission = "audit:read"

    def get_queryset(self):
        if self.request.user.tenant_id:
            return UserActionLog.objects.filter(tenant=self.request.user.tenant)
        return UserActionLog.objects.none()
