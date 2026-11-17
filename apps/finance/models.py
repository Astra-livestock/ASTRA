"""
Управленческая себестоимость хозяйства.

Дизайн:

CostCenter      — центр затрат (Ферма / Группа / Партия / Подразделение).
                  Древовидная структура (parent FK).
CostCategory    — категория затрат (корма / труд / ветеринария / ЖКХ / прочее).
CostEntry       — единичная затрата (дата × категория × центр × сумма).
RevenueEntry    — единичная выручка (продажа молока, мяса, племенных, прочее).
ProductionBatch — партия продукции (период лактации, когорта молодняка, партия откорма).
BatchAnimal     — связь партия ↔ животные.
CostAllocation  — распределение косвенных затрат на цели (животное / группа / партия).

Принципы:
- Затраты immutable. Удаление запрещено (раскручиваем через correction-entry).
- idempotency_key на CostEntry / RevenueEntry — для защиты от двойной записи
  при retry signal'ов или reimport.
- source_type/source_id хранят ссылку на исходный документ
  (vet_action / feeding_record / culling_decision / external_doc),
  чтобы можно было трассировать происхождение строки в дашборде.

Модели не используют GenericForeignKey: явные FK проще проверять и индексировать.
Вместо этого хранится строка source_type + UUID source_id, lookup идёт
явно из сервисов.
"""
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin
from apps.core.models import LocalizedNameMixin


class CostCenter(TenantFKValidationMixin, models.Model):
    """Центр затрат: где зафиксирована затрата."""

    class CenterType(models.TextChoices):
        FARM = "farm", gettext_lazy("Ферма")
        GROUP = "group", gettext_lazy("Группа")
        ANIMAL = "animal", gettext_lazy("Животное")
        BATCH = "batch", gettext_lazy("Партия продукции")
        DEPARTMENT = "department", gettext_lazy("Подразделение")
        OVERHEAD = "overhead", gettext_lazy("Накладные / общефермерские")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(gettext_lazy("Код"), max_length=40)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    center_type = models.CharField(
        gettext_lazy("Тип центра"),
        max_length=20,
        choices=CenterType.choices,
        default=CenterType.FARM,
    )
    parent = models.ForeignKey(
        "self",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
        verbose_name=gettext_lazy("Родительский центр"),
    )
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_centers",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("Центр затрат")
        verbose_name_plural = gettext_lazy("Центры затрат")
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="costcenter_unique_tenant_code",
            ),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"


class CostCategory(LocalizedNameMixin, models.Model):
    """Категория затрат: что было потрачено."""

    class CategoryType(models.TextChoices):
        FEED = "feed", gettext_lazy("Корма")
        LABOR = "labor", gettext_lazy("Оплата труда")
        VETERINARY = "veterinary", gettext_lazy("Ветеринария / лекарства")
        UTILITIES = "utilities", gettext_lazy("Электричество / ЖКХ")
        FUEL = "fuel", gettext_lazy("Топливо")
        EQUIPMENT = "equipment", gettext_lazy("Оборудование / запчасти")
        DEPRECIATION = "depreciation", gettext_lazy("Амортизация")
        TAX = "tax", gettext_lazy("Налоги / сборы")
        TRANSPORT = "transport", gettext_lazy("Транспорт / логистика")
        OTHER = "other", gettext_lazy("Прочее")

    class AllocationMethod(models.TextChoices):
        DIRECT = "direct", gettext_lazy("Прямое отнесение (без распределения)")
        EQUAL = "equal", gettext_lazy("Равномерно по головам")
        BY_HEAD = "by_head", gettext_lazy("По головам")
        BY_WEIGHT = "by_weight", gettext_lazy("По массе")
        BY_DAYS = "by_days", gettext_lazy("По дням содержания")
        BY_MILK = "by_milk", gettext_lazy("По продуктивности")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(gettext_lazy("Код"), max_length=40)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    name_en = models.CharField(gettext_lazy("Название (англ.)"), max_length=200, blank=True)
    category_type = models.CharField(
        gettext_lazy("Тип"),
        max_length=20,
        choices=CategoryType.choices,
        default=CategoryType.OTHER,
    )
    is_indirect = models.BooleanField(
        gettext_lazy("Косвенная (требует распределения)"),
        default=False,
    )
    default_allocation_method = models.CharField(
        gettext_lazy("Метод распределения по умолчанию"),
        max_length=20,
        choices=AllocationMethod.choices,
        default=AllocationMethod.DIRECT,
    )
    is_active = models.BooleanField(gettext_lazy("Активна"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_categories",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Категория затрат")
        verbose_name_plural = gettext_lazy("Категории затрат")
        ordering = ["category_type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="costcategory_unique_tenant_code",
            ),
        ]

    def __str__(self):
        return f"{self.code} — {self.label}"


class ProductionBatch(TenantFKValidationMixin, models.Model):
    """
    Партия продукции — для группировки доходов/расходов.
    Например: «Откорм 2026-Q1», «Лактация Маши», «Когорта молодняка 2026».

    head_count денормализован (для скорости). При изменении состава
    BatchAnimal сервис finance/services.update_batch_head_count() обновляет.
    """

    class BatchType(models.TextChoices):
        MILK_PERIOD = "milk_period", gettext_lazy("Период лактации")
        COHORT = "cohort", gettext_lazy("Когорта молодняка")
        BREEDING = "breeding", gettext_lazy("Племенная партия")
        FATTENING = "fattening", gettext_lazy("Откормочная партия")
        CULL_LOT = "cull_lot", gettext_lazy("Партия выбраковки/убоя")
        OTHER = "other", gettext_lazy("Прочее")

    class Status(models.TextChoices):
        PLANNED = "planned", gettext_lazy("Запланирована")
        ACTIVE = "active", gettext_lazy("Активна")
        CLOSED = "closed", gettext_lazy("Закрыта")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(gettext_lazy("Код"), max_length=40)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    batch_type = models.CharField(
        gettext_lazy("Тип партии"),
        max_length=20,
        choices=BatchType.choices,
        default=BatchType.OTHER,
    )
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    start_date = models.DateField(gettext_lazy("Начало"))
    end_date = models.DateField(gettext_lazy("Окончание"), null=True, blank=True)
    head_count = models.PositiveIntegerField(gettext_lazy("Голов (денормализованно)"), default=0)
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="batches",
        verbose_name=gettext_lazy("Центр затрат"),
    )
    note = models.TextField(gettext_lazy("Примечание"), blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="production_batches",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Партия продукции")
        verbose_name_plural = gettext_lazy("Партии продукции")
        ordering = ["-start_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="prodbatch_unique_tenant_code",
            ),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"


class BatchAnimal(TenantFKValidationMixin, models.Model):
    """Связь партия ↔ животное."""

    tenant_fk_fields = ["batch", "animal"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(
        ProductionBatch,
        on_delete=models.CASCADE,
        related_name="animals",
        verbose_name=gettext_lazy("Партия"),
    )
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.CASCADE,
        related_name="batch_memberships",
        verbose_name=gettext_lazy("Животное"),
    )
    joined_at = models.DateField(gettext_lazy("Включено"), auto_now_add=False, default=None, null=True, blank=True)
    left_at = models.DateField(gettext_lazy("Исключено"), null=True, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="batch_animals",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Член партии")
        verbose_name_plural = gettext_lazy("Состав партий")
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "animal"],
                name="batchanimal_unique_batch_animal",
            ),
        ]

    def __str__(self):
        return f"{self.animal} ∈ {self.batch}"


class CostEntry(TenantFKValidationMixin, models.Model):
    """
    Единичная строка затраты. Immutable: правки — через correction-entry.
    """

    tenant_fk_fields = ["category", "cost_center", "production_batch",
                        "target_animal", "target_group"]

    class Source(models.TextChoices):
        MANUAL = "manual", gettext_lazy("Ручная")
        FEEDING = "feeding", gettext_lazy("Кормление")
        VET_ACTION = "vet_action", gettext_lazy("Ветеринарное действие")
        DEATH_LOSS = "death_loss", gettext_lazy("Падёж/убой (потери)")
        DEPRECIATION = "depreciation", gettext_lazy("Амортизация")
        EXTERNAL = "external", gettext_lazy("Внешний документ")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        gettext_lazy("Ключ идемпотентности"),
        default=uuid.uuid4,
        help_text=gettext_lazy("Уникален в рамках хозяйства (см. Meta.constraints)."),
    )
    event_date = models.DateField(gettext_lazy("Дата операции"), db_index=True)
    category = models.ForeignKey(
        CostCategory,
        on_delete=models.PROTECT,
        related_name="entries",
        verbose_name=gettext_lazy("Категория затрат"),
    )
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="entries",
        verbose_name=gettext_lazy("Центр затрат"),
    )
    production_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name=gettext_lazy("Партия продукции"),
    )

    # Прямая привязка к животному / группе (для прямых затрат — лечение, выдача).
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name=gettext_lazy("Целевое животное"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name=gettext_lazy("Целевая группа"),
    )

    amount = models.DecimalField(
        gettext_lazy("Сумма"), max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB")

    source = models.CharField(
        gettext_lazy("Источник"),
        max_length=20,
        choices=Source.choices,
        default=Source.MANUAL,
    )
    source_type = models.CharField(
        gettext_lazy("Тип исходного документа"),
        max_length=80,
        blank=True,
        help_text=gettext_lazy("Например: feeding_record, vet_action, culling_decision"),
    )
    source_id = models.UUIDField(gettext_lazy("ID исходного документа"), null=True, blank=True, db_index=True)

    description = models.TextField(gettext_lazy("Описание"), blank=True)
    document_no = models.CharField(gettext_lazy("Номер документа"), max_length=80, blank=True)

    # Correction policy: ссылка на coriginal entry, которую корректирует данная.
    corrects = models.ForeignKey(
        "self",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="corrections",
        verbose_name=gettext_lazy("Корректирует запись"),
    )
    is_effective = models.BooleanField(gettext_lazy("Актуальна"), default=True, db_index=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries_recorded",
        verbose_name=gettext_lazy("Записал"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_entries",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Затрата")
        verbose_name_plural = gettext_lazy("Затраты")
        ordering = ["-event_date", "-created_at"]
        constraints = [
            # Ключ идемпотентности скоупится тенантом: глобальный unique
            # позволял чужому хозяйству зондировать существование записей.
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"],
                name="costentry_uniq_tenant_idem",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gte=0),
                name="costentry_amount_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "category", "-event_date"], name="cost_cat_date_idx"),
            models.Index(fields=["tenant", "cost_center", "-event_date"], name="cost_center_date_idx"),
            models.Index(fields=["tenant", "production_batch"], name="cost_batch_idx"),
            models.Index(fields=["tenant", "target_animal"], name="cost_target_animal_idx"),
            models.Index(fields=["tenant", "target_group"], name="cost_target_group_idx"),
            models.Index(fields=["tenant", "source", "source_id"], name="cost_source_idx"),
        ]

    def __str__(self):
        return f"{self.event_date} {self.category.code} = {self.amount} {self.currency}"

    def save(self, *args, **kwargs):
        # Immutable: блокируем переcave кроме correction.
        if self.pk:
            allowed = kwargs.pop("_allow_update", False)
            if not allowed:
                # Разрешаем менять только is_effective через mark_corrected.
                cur = type(self).objects.filter(pk=self.pk).only(
                    "amount", "event_date", "category_id", "cost_center_id",
                    "production_batch_id", "target_animal_id", "target_group_id",
                    "source", "source_id",
                ).first()
                if cur and any([
                    self.amount != cur.amount,
                    self.event_date != cur.event_date,
                    self.category_id != cur.category_id,
                    self.cost_center_id != cur.cost_center_id,
                    self.production_batch_id != cur.production_batch_id,
                    self.target_animal_id != cur.target_animal_id,
                    self.target_group_id != cur.target_group_id,
                ]):
                    raise ValueError(
                        gettext("Затраты изменять нельзя. Создайте корректирующую запись.")
                    )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount < 0:
            raise ValidationError({"amount": gettext("Сумма не может быть отрицательной (создайте корректирующую запись).")})

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять затраты запрещено."))


class RevenueEntry(TenantFKValidationMixin, models.Model):
    """Выручка. Зеркальная структура CostEntry."""

    tenant_fk_fields = ["cost_center", "production_batch", "target_animal",
                        "target_group"]

    class Source(models.TextChoices):
        MILK_SALE = "milk_sale", gettext_lazy("Продажа молока")
        MEAT_SALE = "meat_sale", gettext_lazy("Продажа мяса")
        BREEDING_SALE = "breeding_sale", gettext_lazy("Продажа племенных")
        WOOL_SALE = "wool_sale", gettext_lazy("Продажа шерсти")
        ANIMAL_SALE = "animal_sale", gettext_lazy("Продажа животных")
        SUBSIDY = "subsidy", gettext_lazy("Субсидия / дотация")
        OTHER = "other", gettext_lazy("Прочее")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        gettext_lazy("Ключ идемпотентности"),
        default=uuid.uuid4,
        help_text=gettext_lazy("Уникален в рамках хозяйства (см. Meta.constraints)."),
    )
    event_date = models.DateField(gettext_lazy("Дата"), db_index=True)
    source = models.CharField(
        gettext_lazy("Источник"),
        max_length=20,
        choices=Source.choices,
    )
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name=gettext_lazy("Центр затрат"),
    )
    production_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name=gettext_lazy("Партия продукции"),
    )
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name=gettext_lazy("Целевое животное"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name=gettext_lazy("Целевая группа"),
    )
    amount = models.DecimalField(
        gettext_lazy("Сумма"), max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB")
    quantity = models.DecimalField(
        gettext_lazy("Количество (объём продукции)"),
        max_digits=14, decimal_places=3,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    unit = models.CharField(gettext_lazy("Единица"), max_length=10, blank=True)
    description = models.TextField(gettext_lazy("Описание"), blank=True)
    document_no = models.CharField(gettext_lazy("Номер документа"), max_length=80, blank=True)
    is_effective = models.BooleanField(gettext_lazy("Актуальна"), default=True, db_index=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="revenue_entries_recorded",
        verbose_name=gettext_lazy("Записал"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="revenue_entries",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Выручка")
        verbose_name_plural = gettext_lazy("Выручка")
        ordering = ["-event_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"],
                name="revenueentry_uniq_tenant_idem",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gte=0),
                name="revenueentry_amount_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__isnull=True) | models.Q(quantity__gte=0),
                name="revenueentry_quantity_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "source", "-event_date"], name="rev_source_date_idx"),
            models.Index(fields=["tenant", "production_batch"], name="rev_batch_idx"),
        ]

    def __str__(self):
        return f"{self.event_date} {self.get_source_display()} = {self.amount} {self.currency}"

    UNIT_LABELS = {
        "kg": gettext_lazy("кг"), "t": gettext_lazy("т"), "l": gettext_lazy("л"),
        "head": gettext_lazy("гол."), "pcs": gettext_lazy("шт."), "piece": gettext_lazy("шт."),
    }

    @property
    def unit_label(self):
        """Единица объёма продукции на языке интерфейса (в базе — код: kg, head, l)."""
        return self.UNIT_LABELS.get(self.unit, self.unit)

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount < 0:
            raise ValidationError({"amount": gettext("Выручка не может быть отрицательной.")})

    def delete(self, *args, **kwargs):
        raise ValueError(gettext("Удалять выручку запрещено."))


class CostAllocation(TenantFKValidationMixin, models.Model):
    """
    Распределение косвенной затраты: один CostEntry → много targets.
    Используется, когда оператор отнёс затрату на overhead, а потом
    сервис распределяет по головам / по дням / по молоку.
    """

    tenant_fk_fields = ["cost_entry", "target_group", "target_animal", "target_batch"]

    class Method(models.TextChoices):
        EQUAL = "equal", gettext_lazy("Равномерно по поголовью")
        BY_HEAD = "by_head", gettext_lazy("Пропорционально головам")
        BY_WEIGHT = "by_weight", gettext_lazy("Пропорционально массе")
        BY_DAYS = "by_days", gettext_lazy("Пропорционально дням содержания")
        MANUAL = "manual", gettext_lazy("Ручное")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cost_entry = models.ForeignKey(
        CostEntry,
        on_delete=models.CASCADE,
        related_name="allocations",
        verbose_name=gettext_lazy("Источник затраты"),
    )
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name=gettext_lazy("Животное-цель"),
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name=gettext_lazy("Группа-цель"),
    )
    target_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name=gettext_lazy("Партия-цель"),
    )
    allocated_amount = models.DecimalField(
        gettext_lazy("Распределённая сумма"),
        max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    method = models.CharField(
        gettext_lazy("Метод"),
        max_length=20,
        choices=Method.choices,
        default=Method.EQUAL,
    )
    note = models.CharField(gettext_lazy("Примечание"), max_length=200, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_allocations",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Распределение затраты")
        verbose_name_plural = gettext_lazy("Распределения затрат")
        constraints = [
            # Минимум один из target должен быть заполнен.
            models.CheckConstraint(
                condition=(
                    models.Q(target_animal__isnull=False)
                    | models.Q(target_group__isnull=False)
                    | models.Q(target_batch__isnull=False)
                ),
                name="costallocation_at_least_one_target",
            ),
            models.CheckConstraint(
                condition=models.Q(allocated_amount__gte=0),
                name="costallocation_amount_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["cost_entry"], name="costalloc_entry_idx"),
        ]

    def __str__(self):
        return f"{self.cost_entry} → {self.allocated_amount}"

    def clean(self):
        super().clean()
        if self.allocated_amount is not None and self.allocated_amount < 0:
            raise ValidationError({"allocated_amount": gettext("Сумма распределения не может быть отрицательной.")})
