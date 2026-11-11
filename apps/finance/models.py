"""
Phase 5 — управленческая себестоимость FarmOS СНГ.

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

Модели не используют GenericForeignKey: проект v4.5 явно отказался от него.
Вместо этого хранится строка source_type + UUID source_id, lookup идёт
явно из сервисов.
"""
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin


class CostCenter(models.Model):
    """Центр затрат: где зафиксирована затрата."""

    class CenterType(models.TextChoices):
        FARM = "farm", "Ферма"
        GROUP = "group", "Группа"
        ANIMAL = "animal", "Животное"
        BATCH = "batch", "Партия продукции"
        DEPARTMENT = "department", "Подразделение"
        OVERHEAD = "overhead", "Накладные / общефермерские"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField("Код", max_length=40)
    name = models.CharField("Название", max_length=200)
    center_type = models.CharField(
        "Тип центра",
        max_length=20,
        choices=CenterType.choices,
        default=CenterType.FARM,
    )
    parent = models.ForeignKey(
        "self",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
        verbose_name="Родительский центр",
    )
    is_active = models.BooleanField("Активен", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_centers",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Центр затрат"
        verbose_name_plural = "Центры затрат"
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="costcenter_unique_tenant_code",
            ),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"


class CostCategory(models.Model):
    """Категория затрат: что было потрачено."""

    class CategoryType(models.TextChoices):
        FEED = "feed", "Корма"
        LABOR = "labor", "Оплата труда"
        VETERINARY = "veterinary", "Ветеринария / лекарства"
        UTILITIES = "utilities", "Электричество / ЖКХ"
        FUEL = "fuel", "Топливо"
        EQUIPMENT = "equipment", "Оборудование / запчасти"
        DEPRECIATION = "depreciation", "Амортизация"
        TAX = "tax", "Налоги / сборы"
        TRANSPORT = "transport", "Транспорт / логистика"
        OTHER = "other", "Прочее"

    class AllocationMethod(models.TextChoices):
        DIRECT = "direct", "Прямое отнесение (без распределения)"
        EQUAL = "equal", "Равномерно по головам"
        BY_HEAD = "by_head", "По головам"
        BY_WEIGHT = "by_weight", "По массе"
        BY_DAYS = "by_days", "По дням содержания"
        BY_MILK = "by_milk", "По продуктивности"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField("Код", max_length=40)
    name = models.CharField("Название", max_length=200)
    category_type = models.CharField(
        "Тип",
        max_length=20,
        choices=CategoryType.choices,
        default=CategoryType.OTHER,
    )
    is_indirect = models.BooleanField(
        "Косвенная (требует распределения)",
        default=False,
    )
    default_allocation_method = models.CharField(
        "Метод распределения по умолчанию",
        max_length=20,
        choices=AllocationMethod.choices,
        default=AllocationMethod.DIRECT,
    )
    is_active = models.BooleanField("Активна", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_categories",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Категория затрат"
        verbose_name_plural = "Категории затрат"
        ordering = ["category_type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="costcategory_unique_tenant_code",
            ),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"


class ProductionBatch(models.Model):
    """
    Партия продукции — для группировки доходов/расходов.
    Например: «Откорм 2026-Q1», «Лактация Маши», «Когорта молодняка 2026».

    head_count денормализован (для скорости). При изменении состава
    BatchAnimal сервис finance/services.update_batch_head_count() обновляет.
    """

    class BatchType(models.TextChoices):
        MILK_PERIOD = "milk_period", "Период лактации"
        COHORT = "cohort", "Когорта молодняка"
        BREEDING = "breeding", "Племенная партия"
        FATTENING = "fattening", "Откормочная партия"
        CULL_LOT = "cull_lot", "Партия выбраковки/убоя"
        OTHER = "other", "Прочее"

    class Status(models.TextChoices):
        PLANNED = "planned", "Запланирована"
        ACTIVE = "active", "Активна"
        CLOSED = "closed", "Закрыта"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField("Код", max_length=40)
    name = models.CharField("Название", max_length=200)
    batch_type = models.CharField(
        "Тип партии",
        max_length=20,
        choices=BatchType.choices,
        default=BatchType.OTHER,
    )
    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    start_date = models.DateField("Начало")
    end_date = models.DateField("Окончание", null=True, blank=True)
    head_count = models.PositiveIntegerField("Голов (денормализованно)", default=0)
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="batches",
        verbose_name="Центр затрат",
    )
    note = models.TextField("Примечание", blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="production_batches",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Партия продукции"
        verbose_name_plural = "Партии продукции"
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
        verbose_name="Партия",
    )
    animal = models.ForeignKey(
        "core.Animal",
        on_delete=models.CASCADE,
        related_name="batch_memberships",
        verbose_name="Животное",
    )
    joined_at = models.DateField("Включено", auto_now_add=False, default=None, null=True, blank=True)
    left_at = models.DateField("Исключено", null=True, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="batch_animals",
        verbose_name="Хозяйство",
    )

    class Meta:
        verbose_name = "Член партии"
        verbose_name_plural = "Состав партий"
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
        MANUAL = "manual", "Ручная"
        FEEDING = "feeding", "Кормление"
        VET_ACTION = "vet_action", "Ветеринарное действие"
        DEATH_LOSS = "death_loss", "Падёж/убой (потери)"
        DEPRECIATION = "depreciation", "Амортизация"
        EXTERNAL = "external", "Внешний документ"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        "Ключ идемпотентности",
        default=uuid.uuid4,
        help_text="Уникален в рамках хозяйства (см. Meta.constraints).",
    )
    event_date = models.DateField("Дата операции", db_index=True)
    category = models.ForeignKey(
        CostCategory,
        on_delete=models.PROTECT,
        related_name="entries",
        verbose_name="Категория затрат",
    )
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.PROTECT,
        related_name="entries",
        verbose_name="Центр затрат",
    )
    production_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name="Партия продукции",
    )

    # Прямая привязка к животному / группе (для прямых затрат — лечение, выдача).
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name="Целевое животное",
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries",
        verbose_name="Целевая группа",
    )

    amount = models.DecimalField(
        "Сумма", max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField("Валюта", max_length=3, default="RUB")

    source = models.CharField(
        "Источник",
        max_length=20,
        choices=Source.choices,
        default=Source.MANUAL,
    )
    source_type = models.CharField(
        "Тип исходного документа",
        max_length=80,
        blank=True,
        help_text="Например: feeding_record, vet_action, culling_decision",
    )
    source_id = models.UUIDField("ID исходного документа", null=True, blank=True, db_index=True)

    description = models.TextField("Описание", blank=True)
    document_no = models.CharField("Номер документа", max_length=80, blank=True)

    # Correction policy: ссылка на coriginal entry, которую корректирует данная.
    corrects = models.ForeignKey(
        "self",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="corrections",
        verbose_name="Корректирует запись",
    )
    is_effective = models.BooleanField("Актуальна", default=True, db_index=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="cost_entries_recorded",
        verbose_name="Записал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_entries",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Затрата"
        verbose_name_plural = "Затраты"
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
                        "CostEntry immutable. Используйте correction-запись."
                    )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount < 0:
            raise ValidationError({"amount": "Сумма не может быть отрицательной (используйте correction)."})

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление CostEntry запрещено.")


class RevenueEntry(TenantFKValidationMixin, models.Model):
    """Выручка. Зеркальная структура CostEntry."""

    tenant_fk_fields = ["cost_center", "production_batch", "target_animal",
                        "target_group"]

    class Source(models.TextChoices):
        MILK_SALE = "milk_sale", "Продажа молока"
        MEAT_SALE = "meat_sale", "Продажа мяса"
        BREEDING_SALE = "breeding_sale", "Продажа племенных"
        WOOL_SALE = "wool_sale", "Продажа шерсти"
        ANIMAL_SALE = "animal_sale", "Продажа животных"
        SUBSIDY = "subsidy", "Субсидия / дотация"
        OTHER = "other", "Прочее"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        "Ключ идемпотентности",
        default=uuid.uuid4,
        help_text="Уникален в рамках хозяйства (см. Meta.constraints).",
    )
    event_date = models.DateField("Дата", db_index=True)
    source = models.CharField(
        "Источник",
        max_length=20,
        choices=Source.choices,
    )
    cost_center = models.ForeignKey(
        CostCenter,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name="Центр затрат",
    )
    production_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name="Партия продукции",
    )
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name="Целевое животное",
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="revenues",
        verbose_name="Целевая группа",
    )
    amount = models.DecimalField(
        "Сумма", max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField("Валюта", max_length=3, default="RUB")
    quantity = models.DecimalField(
        "Количество (объём продукции)",
        max_digits=14, decimal_places=3,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    unit = models.CharField("Единица", max_length=10, blank=True)
    description = models.TextField("Описание", blank=True)
    document_no = models.CharField("Номер документа", max_length=80, blank=True)
    is_effective = models.BooleanField("Актуальна", default=True, db_index=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="revenue_entries_recorded",
        verbose_name="Записал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="revenue_entries",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Выручка"
        verbose_name_plural = "Выручка"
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

    def clean(self):
        super().clean()
        if self.amount is not None and self.amount < 0:
            raise ValidationError({"amount": "Выручка не может быть отрицательной."})

    def delete(self, *args, **kwargs):
        raise ValueError("Удаление RevenueEntry запрещено.")


class CostAllocation(TenantFKValidationMixin, models.Model):
    """
    Распределение косвенной затраты: один CostEntry → много targets.
    Используется, когда оператор отнёс затрату на overhead, а потом
    сервис распределяет по головам / по дням / по молоку.
    """

    tenant_fk_fields = ["cost_entry", "target_group", "target_animal", "target_batch"]

    class Method(models.TextChoices):
        EQUAL = "equal", "Равномерно по headcount"
        BY_HEAD = "by_head", "Пропорционально головам"
        BY_WEIGHT = "by_weight", "Пропорционально массе"
        BY_DAYS = "by_days", "Пропорционально дням содержания"
        MANUAL = "manual", "Ручное"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cost_entry = models.ForeignKey(
        CostEntry,
        on_delete=models.CASCADE,
        related_name="allocations",
        verbose_name="Источник затраты",
    )
    target_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name="Животное-цель",
    )
    target_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name="Группа-цель",
    )
    target_batch = models.ForeignKey(
        ProductionBatch,
        null=True, blank=True,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
        verbose_name="Партия-цель",
    )
    allocated_amount = models.DecimalField(
        "Распределённая сумма",
        max_digits=14, decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    method = models.CharField(
        "Метод",
        max_length=20,
        choices=Method.choices,
        default=Method.EQUAL,
    )
    note = models.CharField("Примечание", max_length=200, blank=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="cost_allocations",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Распределение затраты"
        verbose_name_plural = "Распределения затрат"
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
            raise ValidationError({"allocated_amount": "Сумма распределения не может быть отрицательной."})
