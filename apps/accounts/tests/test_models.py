import pytest

from apps.accounts.models import User, UserActionLog

from .factories import TenantFactory, UserFactory


@pytest.mark.django_db
class TestTenantModel:
    def test_create_tenant(self):
        tenant = TenantFactory(name="Ферма Иванова")
        assert str(tenant) == "Ферма Иванова"
        assert tenant.is_active is True
        assert tenant.maintenance_mode is False
        assert tenant.id is not None

    def test_species_modules_default(self):
        tenant = TenantFactory()
        assert isinstance(tenant.species_modules, list)


@pytest.mark.django_db
class TestUserModel:
    def test_create_user(self):
        user = UserFactory(email="ivan@farm.local")
        assert str(user) == "ivan@farm.local"
        assert user.check_password("testpass1234")
        assert user.role == "viewer"  # фабрика по умолчанию даёт минимальные права

    def test_create_superuser(self):
        tenant = TenantFactory()
        user = User.objects.create_superuser(
            email="super@farm.local",
            password="superpass1234",
            tenant=tenant,
        )
        assert user.is_superuser is True
        assert user.is_staff is True
        assert user.role == "admin"

    def test_is_temporary_role(self):
        support = UserFactory(role="support")
        temp_admin = UserFactory(role="temp_admin")
        regular = UserFactory(role="vet")
        assert support.is_temporary_role is True
        assert temp_admin.is_temporary_role is True
        assert regular.is_temporary_role is False

    def test_email_required(self):
        with pytest.raises(ValueError, match="Email обязателен"):
            User.objects.create_user(email="", password="testpass1234")


@pytest.mark.django_db
class TestUserActionLog:
    def test_create_log(self):
        user = UserFactory()
        log = UserActionLog.objects.create(
            user=user,
            action="test_action",
            object_type="Animal",
            tenant=user.tenant,
        )
        assert log.action == "test_action"
        assert log.timestamp is not None

    def test_immutable_no_update(self):
        user = UserFactory()
        log = UserActionLog.objects.create(
            user=user,
            action="original",
            tenant=user.tenant,
        )
        log.action = "modified"
        with pytest.raises(ValueError, match="immutable"):
            log.save()

    def test_immutable_no_delete(self):
        user = UserFactory()
        log = UserActionLog.objects.create(
            user=user,
            action="to_delete",
            tenant=user.tenant,
        )
        with pytest.raises(ValueError, match="immutable"):
            log.delete()
