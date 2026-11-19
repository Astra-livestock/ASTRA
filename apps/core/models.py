import uuid

from django.contrib.postgres.indexes import GinIndex, OpClass
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models.functions import Upper
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.i18n import short_date

from .mixins import TenantFKValidationMixin
from .validators import validate_attachment_signature, validate_attachment_size


def localized_name(name: str, name_en: str = "") -> str:
    """Название справочника на языке интерфейса: английское, если оно задано."""
    from django.utils.translation import get_language

    if name_en and (get_language() or "").startswith("en"):
        return name_en
    return name


def localize_rows(rows, prefix: str = "species__"):
    """Подставить в строки `.values()` название на языке интерфейса.

    Строка должна содержать `{prefix}name` и `{prefix}name_en`; второе поле
    убирается. Возвращает новые словари — кэшированные строки не меняются.
    """
    out = []
    for row in rows:
        row = dict(row)
        row[f"{prefix}name"] = localized_name(row.get(f"{prefix}name") or "", row.pop(f"{prefix}name_en", "") or "")
        out.append(row)
    return out


class LocalizedNameMixin:
    """Справочник с русским (`name`) и английским (`name_en`) названием.

    `name` — каноническое название: идёт в госотчётность и выгрузки ВетИС;
    `label` — то, что показывается пользователю на его языке.
    """

    @property
    def label(self) -> str:
        return localized_name(getattr(self, "name", ""), getattr(self, "name_en", ""))


class Species(LocalizedNameMixin, models.Model):
    """Вид животного."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=100)
    name_en = models.CharField(gettext_lazy("Название (англ.)"), max_length=100, blank=True)
    code = models.CharField(
        gettext_lazy("Код"),
        max_length=30,
        unique=True,
        help_text="sheep / goat / cattle_dairy / cattle_beef / horse / pig",
    )

    class Meta:
        verbose_name = gettext_lazy("Вид")
        verbose_name_plural = gettext_lazy("Виды")
        ordering = ["name"]

    def __str__(self):
        return self.label


class Breed(LocalizedNameMixin, models.Model):
    """Порода."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    name_en = models.CharField(gettext_lazy("Название (англ.)"), max_length=200, blank=True)
    species = models.ForeignKey(
        Species,
        on_delete=models.PROTECT,
        related_name="breeds",
        verbose_name=gettext_lazy("Вид"),
    )

    class Meta:
        verbose_name = gettext_lazy("Порода")
        verbose_name_plural = gettext_lazy("Породы")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["species", "name"], name="breed_unique_species_name"),
        ]

    def __str__(self):
        return f"{self.label} ({self.species.label})"


class Location(TenantFKValidationMixin, models.Model):
    """Локация на ферме."""

    class LocationType(models.TextChoices):
        BUILDING = "building", gettext_lazy("Здание")
        PEN = "pen", gettext_lazy("Загон")
        PASTURE = "pasture", gettext_lazy("Пастбище")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="locations",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
        verbose_name=gettext_lazy("Родительская локация"),
    )
    type = models.CharField(
        gettext_lazy("Тип"),
        max_length=20,
        choices=LocationType.choices,
        default=LocationType.BUILDING,
    )

    class Meta:
        verbose_name = gettext_lazy("Локация")
        verbose_name_plural = gettext_lazy("Локации")
        ordering = ["name"]

    def __str__(self):
        return self.name


class HousingGroup(TenantFKValidationMixin, models.Model):
    """Группа содержания."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    location = models.ForeignKey(
        Location,
        on_delete=models.PROTECT,
        related_name="groups",
        verbose_name=gettext_lazy("Локация"),
    )
    capacity = models.PositiveIntegerField(gettext_lazy("Вместимость"), null=True, blank=True)
    species = models.ForeignKey(
        Species,
        on_delete=models.PROTECT,
        related_name="housing_groups",
        verbose_name=gettext_lazy("Вид"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="housing_groups",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Группа содержания")
        verbose_name_plural = gettext_lazy("Группы содержания")
        ordering = ["name"]

    def __str__(self):
        return self.name


class Animal(TenantFKValidationMixin, models.Model):
    """Животное. Основная сущность платформы."""

    class Sex(models.TextChoices):
        MALE = "male", gettext_lazy("Самец")
        FEMALE = "female", gettext_lazy("Самка")

    class Status(models.TextChoices):
        ACTIVE = "active", gettext_lazy("Активен")
        QUARANTINE = "quarantine", gettext_lazy("Карантин")
        SICK = "sick", gettext_lazy("Болен")
        CULLED = "culled", gettext_lazy("Выбракован")
        DECEASED = "deceased", gettext_lazy("Погиб")
        ARCHIVED = "archived", gettext_lazy("Архив")

    # Статусы животных, которые физически находятся в группе: по ним считается
    # поголовье группы везде (списки, отчёты, сверка с подсчётом камерой).
    PRESENT_STATUSES = (Status.ACTIVE, Status.QUARANTINE, Status.SICK)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    inventory_number = models.CharField(gettext_lazy("Инвентарный номер"), max_length=50)
    name = models.CharField(gettext_lazy("Кличка"), max_length=200, blank=True)
    species = models.ForeignKey(
        Species,
        on_delete=models.PROTECT,
        related_name="animals",
        verbose_name=gettext_lazy("Вид"),
    )
    breed = models.ForeignKey(
        Breed,
        on_delete=models.PROTECT,
        related_name="animals",
        verbose_name=gettext_lazy("Порода"),
    )
    sex = models.CharField(gettext_lazy("Пол"), max_length=10, choices=Sex.choices)
    date_of_birth = models.DateField(gettext_lazy("Дата рождения"))
    mother = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="offspring_as_mother",
        verbose_name=gettext_lazy("Мать"),
    )
    father = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="offspring_as_father",
        verbose_name=gettext_lazy("Отец"),
    )
    current_group = models.ForeignKey(
        HousingGroup,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="animals",
        verbose_name=gettext_lazy("Текущая группа"),
    )
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    rfid_tag = models.CharField(gettext_lazy("RFID метка"), max_length=100, blank=True)
    last_weight = models.DecimalField(
        gettext_lazy("Последний вес (кг)"),
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    photo = models.ImageField(gettext_lazy("Фото"), upload_to="animals/photos/", blank=True)
    custom_fields = models.JSONField(
        gettext_lazy("Пользовательские поля"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Метки хозяйства. Только для отображения."),
    )
    species_data = models.JSONField(
        gettext_lazy("Видовые атрибуты"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Лёгкие видовые данные для карточки."),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="animals",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Животное")
        verbose_name_plural = gettext_lazy("Животные")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "inventory_number"],
                name="animal_unique_tenant_inventory",
            ),
            models.UniqueConstraint(
                fields=["tenant", "rfid_tag"],
                name="animal_unique_tenant_rfid",
                condition=models.Q(rfid_tag__gt=""),
            ),
        ]
        # Поиск по подстроке (icontains → UPPER(col) LIKE) — триграммные индексы
        indexes = [
            GinIndex(OpClass(Upper("inventory_number"), name="gin_trgm_ops"), name="animal_inv_trgm"),
            GinIndex(OpClass(Upper("name"), name="gin_trgm_ops"), name="animal_name_trgm"),
            GinIndex(OpClass(Upper("rfid_tag"), name="gin_trgm_ops"), name="animal_rfid_trgm"),
        ]

    def __str__(self):
        label = self.name or self.inventory_number
        return f"{label} ({self.species.label})"


class AnimalGroupHistory(models.Model):
    """Immutable история перемещений между группами."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        Animal,
        on_delete=models.PROTECT,
        related_name="group_history",
        verbose_name=gettext_lazy("Животное"),
    )
    from_group = models.ForeignKey(
        HousingGroup,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name=gettext_lazy("Из группы"),
    )
    to_group = models.ForeignKey(
        HousingGroup,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=gettext_lazy("В группу"),
    )
    moved_at = models.DateTimeField(gettext_lazy("Время перемещения"), auto_now_add=True)
    moved_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        verbose_name=gettext_lazy("Переместил"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="group_history",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("История перемещений")
        verbose_name_plural = gettext_lazy("История перемещений")
        ordering = ["-moved_at"]

    def __str__(self):
        return f"{self.animal} → {self.to_group} ({short_date(self.moved_at)})"

    def save(self, *args, **kwargs):
        if self.pk and AnimalGroupHistory.objects.filter(pk=self.pk).exists():
            raise ValueError("AnimalGroupHistory is immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("AnimalGroupHistory is immutable.")


class Attachment(TenantFKValidationMixin, models.Model):
    """
    Вложения с явными nullable FK + CheckConstraint.
    Текущая схема (Фазы 0–3): ровно один FK не NULL.
    При 6+ типах → миграция на AttachmentBinding (Фаза 4+).
    """

    tenant_fk_fields = ["animal", "vet_action", "weighing"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        Animal,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name=gettext_lazy("Животное"),
    )
    vet_action = models.ForeignKey(
        "veterinary.VeterinaryAction",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name=gettext_lazy("Вет. действие"),
    )
    weighing = models.ForeignKey(
        "events.WeighingRecord",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name=gettext_lazy("Взвешивание"),
    )
    file = models.FileField(
        gettext_lazy("Файл"),
        upload_to="attachments/%Y/%m/",
        validators=[
            FileExtensionValidator(allowed_extensions=[
                "jpg", "jpeg", "png", "webp", "gif", "heic", "heif",
                "pdf",
                "doc", "docx", "xls", "xlsx", "ods", "odt",
                "txt", "csv",
            ]),
            validate_attachment_size,
            validate_attachment_signature,
        ],
    )
    content_type = models.CharField(
        gettext_lazy("MIME-тип"),
        max_length=100,
        blank=True,
        help_text=gettext_lazy("Заполняется автоматически при загрузке."),
    )
    size_bytes = models.PositiveBigIntegerField(
        gettext_lazy("Размер (байт)"),
        null=True,
        blank=True,
    )
    description = models.CharField(gettext_lazy("Описание"), max_length=255, blank=True)
    uploaded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        verbose_name=gettext_lazy("Загрузил"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="attachments",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Вложение")
        verbose_name_plural = gettext_lazy("Вложения")
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(animal__isnull=False, vet_action__isnull=True, weighing__isnull=True)
                    | models.Q(animal__isnull=True, vet_action__isnull=False, weighing__isnull=True)
                    | models.Q(animal__isnull=True, vet_action__isnull=True, weighing__isnull=False)
                ),
                name="attachment_exactly_one_fk",
            ),
        ]

    def __str__(self):
        return self.description or self.file.name

    def save(self, *args, **kwargs):
        # Денормализуем content_type и размер при первой записи файла.
        if self.file and not self.size_bytes:
            try:
                self.size_bytes = self.file.size
            except (OSError, ValueError):
                pass
        if self.file and not self.content_type:
            ct = getattr(self.file.file, "content_type", None) if hasattr(self.file, "file") else None
            if ct:
                self.content_type = ct
        super().save(*args, **kwargs)


    def clean(self):
        super().clean()
        # Cross-FK уже проверяется TenantFKValidationMixin.
        # Проверяем, что заполнен ровно один FK (на уровне Python — до БД).
        filled = sum(
            1 for fk in (self.animal_id, self.vet_action_id, self.weighing_id) if fk
        )
        if filled != 1:
            raise ValidationError(
                gettext("Вложение должно быть привязано ровно к одной сущности "
                "(животному, вет. действию или взвешиванию)."),
            )


class AnimalIdentifier(TenantFKValidationMixin, models.Model):
    """
    Средства маркирования животного.
    Поддерживает множественные идентификаторы (ушная бирка, RFID, УИН Хорриот и т.д.).
    """

    tenant_fk_fields = ["animal"]

    class IdentifierType(models.TextChoices):
        EAR_TAG = "ear_tag", gettext_lazy("Ушная бирка")
        RFID = "rfid", gettext_lazy("RFID-транспондер")
        MICROCHIP = "microchip", gettext_lazy("Микрочип")
        TATTOO = "tattoo", gettext_lazy("Татуировка")
        BRAND = "brand", gettext_lazy("Тавро")
        COLLAR = "collar", gettext_lazy("Ошейник с номером")
        UIN = "uin", gettext_lazy("УИН Хорриот")
        BOLUS = "bolus", gettext_lazy("Болюс")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        Animal,
        on_delete=models.PROTECT,
        related_name="identifiers",
        verbose_name=gettext_lazy("Животное"),
    )
    identifier_type = models.CharField(
        gettext_lazy("Тип идентификатора"),
        max_length=30,
        choices=IdentifierType.choices,
    )
    value = models.CharField(gettext_lazy("Значение"), max_length=100)
    is_primary = models.BooleanField(gettext_lazy("Основной"), default=False)
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    applied_at = models.DateField(gettext_lazy("Дата установки"))
    removed_at = models.DateField(gettext_lazy("Дата снятия"), null=True, blank=True)
    location_on_body = models.CharField(gettext_lazy("Место на теле"), max_length=50, blank=True)
    herriot_synced = models.BooleanField(gettext_lazy("Синхронизирован с Хорриот"), default=False)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="animal_identifiers",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Идентификатор животного")
        verbose_name_plural = gettext_lazy("Идентификаторы животных")
        ordering = ["-is_primary", "-is_active", "-applied_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "identifier_type", "value"],
                name="unique_identifier_per_tenant",
            ),
            # У животного не больше одного основного идентификатора
            models.UniqueConstraint(
                fields=["animal"], condition=models.Q(is_primary=True),
                name="one_primary_identifier_per_animal",
            ),
        ]

    def __str__(self):
        return f"{self.get_identifier_type_display()}: {self.value}"

    def save(self, *args, **kwargs):
        """
        Новый основной идентификатор снимает флаг с прежнего — одинаково для
        web, API и импорта (раньше правило было только в web).
        Снятый (неактивный) идентификатор основным быть не может.
        """
        if not self.is_active:
            self.is_primary = False
        if self.is_primary:
            AnimalIdentifier.objects.filter(animal_id=self.animal_id, is_primary=True).exclude(
                pk=self.pk,
            ).update(is_primary=False)
        super().save(*args, **kwargs)


class EventQuerySet(models.QuerySet):
    def effective(self):
        """Действующие события: не заменены коррекцией и не являются отменой."""
        return self.filter(is_effective=True, cancels__isnull=True)


class BaseEvent(TenantFKValidationMixin, models.Model):
    """
    Абстрактная модель для всех событий учёта.

    Неизменяемость: после создания событие не редактируется и не удаляется.
    Исправление — новое событие-коррекция (correction_of → исходное), отмена —
    событие-отмена (cancels → исходное); оба создаются только через
    POST /{id}/correct/ и /{id}/cancel/ (apps/core/viewsets.py).

    Инварианты цепочки:
      * событие — либо коррекция, либо отмена, не то и другое (CHECK в БД);
      * корректировать/отменять можно только действующее первичное событие —
        повторная коррекция заменённого и отмена отмены запрещены (400);
      * у исходного события после коррекции/отмены is_effective=False и
        superseded_by → заменившее событие (apps/core/services.mark_corrected);
      * событие-отмена создаётся с is_effective=False: «действующее событие» —
        это is_effective=True (EventQuerySet.effective() добавляет и
        cancels IS NULL как страховку).

    Связи (животное, партнёр, группа и т.п.) — только своего хозяйства:
    проверка в базовом классе (TenantFKValidationMixin), поэтому её получают
    и видовые модули.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.PROTECT,
        verbose_name=gettext_lazy("Животное"),
    )
    event_date = models.DateField(gettext_lazy("Дата события"))
    recorded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        related_name="%(app_label)s_%(class)s_recorded",
        verbose_name=gettext_lazy("Записал"),
    )
    comment = models.TextField(gettext_lazy("Комментарий"), blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # --- Correction policy ---
    correction_of = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="corrections",
        verbose_name=gettext_lazy("Коррекция к"),
    )
    cancels = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cancelled_by",
        verbose_name=gettext_lazy("Отменяет"),
    )
    superseded_by = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="supersedes",
        verbose_name=gettext_lazy("Заменено на"),
    )
    # Действующее событие: не заменено коррекцией/отменой и само не является
    # отменой (у событий-отмен False) — см. инварианты в docstring класса.
    is_effective = models.BooleanField(
        gettext_lazy("Актуальное"),
        default=True,
        db_index=True,
        help_text=gettext_lazy("Денормализованный флаг: True если событие действующее."),
    )
    reason_code = models.CharField(gettext_lazy("Код причины коррекции"), max_length=50, blank=True)
    correction_note = models.TextField(gettext_lazy("Примечание к коррекции"), blank=True)
    corrected_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="%(app_label)s_%(class)s_corrections_made",
        verbose_name=gettext_lazy("Кто исправил"),
    )
    corrected_at = models.DateTimeField(gettext_lazy("Когда исправлено"), null=True, blank=True)

    objects = EventQuerySet.as_manager()

    class Meta:
        abstract = True
        ordering = ["-event_date", "-created_at"]
        # Индексы под фактические запросы: списки/аналитика хозяйства и
        # пересчёт состояния животного по «действующим» событиям
        indexes = [
            models.Index(fields=["tenant", "is_effective", "event_date"], name="%(class)s_t_eff"),
            models.Index(fields=["animal", "is_effective", "event_date"], name="%(class)s_a_eff"),
        ]
        # Инвариант цепочки на уровне БД: событие либо коррекция, либо отмена
        constraints = [
            models.CheckConstraint(
                condition=~(models.Q(correction_of__isnull=False) & models.Q(cancels__isnull=False)),
                name="%(class)s_chain_one_kind",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding:
            # Служебные поля (is_effective и т.п.) меняются только через
            # queryset.update() / bulk_update_with_history в apps/core/services.py
            raise ValueError(gettext("События нельзя изменять. Используйте коррекцию или отмену."))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удаление событий запрещено."))
