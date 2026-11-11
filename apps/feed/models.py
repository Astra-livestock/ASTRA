"""
Phase 5 — кормовой склад FarmOS СНГ.

Модель данных:
    FeedItem        — карточка корма (зерно, сено, концентраты, премикс).
    FeedSupplier    — поставщик.
    FeedWarehouse   — складская зона (привязка к Location).
    FeedBatch       — партия (производитель, дата выпуска, срок годности, цена).
    FeedStockMovement — движение (приход/перевод/выдача/списание/корректировка).
    FeedStockBalance — денормализованный остаток (batch × warehouse).

Принцип:
- Денормализованный баланс — единственная "быстрая" точка для UI/аналитики.
- Источник истины — FeedStockMovement (события). Баланс пересчитывается из
  событий (FeedStockService.recompute_balance), но в обычном режиме
  обновляется инкрементально при каждом движении.
- Идемпотентность: idempotency_key обязателен на каждом движении (для
  defensive-import; повторная загрузка одного и того же CSV не задвоит).
"""
import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin


class FeedItem(models.Model):
    """
    Карточка корма — справочник видов корма для tenant'а.

    Уникальность по (tenant, sku) и (tenant, name).
    """

    class FeedType(models.TextChoices):
        GRAIN = "grain", "Зерно"
        FORAGE = "forage", "Грубый корм"
        SILAGE = "silage", "Силос/сенаж"
        HAY = "hay", "Сено"
        CONCENTRATE = "concentrate", "Концентрат"
        PREMIX = "premix", "Премикс"
        MINERAL = "mineral", "Минеральная подкормка"
        SALT = "salt", "Соль"
        WATER = "water", "Вода"
        OTHER = "other", "Прочее"

    class Unit(models.TextChoices):
        KG = "kg", "Килограмм"
        TON = "ton", "Тонна"
        L = "l", "Литр"
        BAG = "bag", "Мешок"
        PIECE = "piece", "Шт."

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sku = models.CharField("Артикул", max_length=50)
    name = models.CharField("Название", max_length=200)
    feed_type = models.CharField(
        "Тип корма",
        max_length=20,
        choices=FeedType.choices,
        default=FeedType.OTHER,
    )
    unit = models.CharField(
        "Базовая единица",
        max_length=10,
        choices=Unit.choices,
        default=Unit.KG,
    )
    description = models.TextField("Описание", blank=True)
    nutrient_data = models.JSONField(
        "Питательная ценность",
        default=dict,
        blank=True,
        help_text="Свободный JSON: protein_pct, energy_mj, fiber_pct и т.д.",
    )
    is_active = models.BooleanField("Активен", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_items",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Карточка корма"
        verbose_name_plural = "Карточки кормов"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "sku"],
                name="feeditem_unique_tenant_sku",
            ),
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="feeditem_unique_tenant_name",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.sku})"


class FeedSupplier(models.Model):
    """Поставщик корма — расширенная карточка с контактами и метаданными."""

    class SupplierStatus(models.TextChoices):
        ACTIVE = "active", "Активен"
        BLOCKED = "blocked", "Заблокирован"
        ARCHIVED = "archived", "В архиве"

    class SupplierType(models.TextChoices):
        COMPANY = "company", "Юридическое лицо"
        ENTREPRENEUR = "entrepreneur", "ИП"
        FARM = "farm", "КФХ / Ферма"
        PRIVATE = "private", "Физическое лицо"
        OTHER = "other", "Прочее"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название", max_length=200)
    supplier_type = models.CharField(
        "Тип поставщика",
        max_length=20,
        choices=SupplierType.choices,
        default=SupplierType.COMPANY,
    )
    contact_person = models.CharField("Контактное лицо", max_length=200, blank=True)
    phone = models.CharField("Телефон", max_length=40, blank=True)
    email = models.EmailField("Email", blank=True)
    address = models.CharField("Адрес", max_length=400, blank=True)
    website = models.URLField("Сайт", blank=True)
    # Legacy-поле, оставлено для обратной совместимости (старые формы).
    contact = models.CharField("Контакт (legacy)", max_length=200, blank=True)
    inn = models.CharField("ИНН/БИН/УНП", max_length=20, blank=True)
    product_types = models.CharField(
        "Виды поставляемой продукции",
        max_length=300,
        blank=True,
        help_text="Через запятую: «зерно, сено, премиксы». Используется для фильтрации.",
    )
    status = models.CharField(
        "Статус",
        max_length=15,
        choices=SupplierStatus.choices,
        default=SupplierStatus.ACTIVE,
    )
    rating = models.PositiveSmallIntegerField(
        "Рейтинг (0–5)",
        default=0,
        help_text="Субъективная оценка надёжности поставщика.",
    )
    note = models.TextField("Примечание", blank=True)
    is_active = models.BooleanField(
        "Активен (legacy bool)",
        default=True,
        help_text="Сохраняется для backward-compat; основное поле — status.",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_suppliers",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        verbose_name = "Поставщик корма"
        verbose_name_plural = "Поставщики кормов"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="feedsupplier_unique_tenant_name",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status"], name="feedsup_tenant_status_idx"),
        ]

    def __str__(self):
        return self.name

    # --- Aggregations (для UI) -------------------------------------------------
    def total_deliveries(self) -> int:
        """Количество партий от этого поставщика."""
        return self.batches.count()

    def total_amount(self):
        """Сумма всех приходных движений по партиям этого поставщика."""
        from django.db.models import Sum

        result = FeedStockMovement.objects.filter(
            tenant=self.tenant,
            batch__supplier=self,
            movement_type=FeedStockMovement.MovementType.PURCHASE,
        ).aggregate(total=Sum("total_cost"))
        return result["total"] or Decimal("0")

    def last_delivery_date(self):
        """Дата последней поставки."""
        last = self.batches.order_by("-manufactured_at", "-created_at").first()
        if not last:
            return None
        return last.manufactured_at or last.created_at.date()


class FeedWarehouse(models.Model):
    """
    Складская зона. Опциональная привязка к Location (apps.core).
    Можно использовать просто "именные" зоны: "Склад №1", "Сенник".
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField("Название", max_length=200)
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_warehouses",
        verbose_name="Локация",
    )
    is_active = models.BooleanField("Активен", default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_warehouses",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Склад кормов"
        verbose_name_plural = "Склады кормов"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="feedwh_unique_tenant_name",
            ),
        ]

    def __str__(self):
        return self.name


class FeedBatch(TenantFKValidationMixin, models.Model):
    """
    Партия корма: конкретная закупка.
    Используется для FIFO-списания и контроля сроков годности.
    """

    tenant_fk_fields = ["feed_item", "supplier"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    feed_item = models.ForeignKey(
        FeedItem,
        on_delete=models.PROTECT,
        related_name="batches",
        verbose_name="Корм",
    )
    supplier = models.ForeignKey(
        FeedSupplier,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="batches",
        verbose_name="Поставщик",
    )
    batch_number = models.CharField("№ партии", max_length=80)
    manufactured_at = models.DateField("Дата производства", null=True, blank=True)
    expires_at = models.DateField("Срок годности", null=True, blank=True)
    initial_quantity = models.DecimalField(
        "Изначальное количество",
        max_digits=14, decimal_places=3,
        default=Decimal("0"),
        validators=[MinValueValidator(0)],
    )
    unit_cost = models.DecimalField(
        "Себестоимость единицы",
        max_digits=14, decimal_places=4,
        default=Decimal("0"),
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField("Валюта", max_length=3, default="RUB")
    quality_certificate = models.CharField(
        "№ сертификата качества", max_length=120, blank=True,
    )
    note = models.TextField("Примечание", blank=True)
    is_quarantined = models.BooleanField(
        "На карантине / запрещена к выдаче",
        default=False,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_batches",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = "Партия корма"
        verbose_name_plural = "Партии кормов"
        ordering = ["-manufactured_at", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "feed_item", "batch_number"],
                name="feedbatch_unique_tenant_item_batch",
            ),
            models.CheckConstraint(
                condition=models.Q(initial_quantity__gte=0),
                name="feedbatch_initial_qty_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0),
                name="feedbatch_unit_cost_gte_0",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "feed_item", "expires_at"],
                name="feedbatch_expires_idx",
            ),
        ]

    def __str__(self):
        return f"{self.feed_item.name} — {self.batch_number}"


class FeedStockMovement(TenantFKValidationMixin, models.Model):
    """
    Движение по складу. Источник истины для расчёта остатков.

    Виды:
        purchase    — приход (количество > 0).
        transfer    — между складами (количество > 0 на dest, < 0 на source).
                      В простой модели — два movement'а с одним correlation_id.
        issue       — выдача в группу/животное/рацион (количество < 0).
        writeoff    — списание (брак, истёк срок).
        adjust      — корректировка по инвентаризации.
        return_to_supplier — возврат поставщику.

    Идемпотентность: idempotency_key уникален в рамках tenant. Повторная
    загрузка из внешней системы не создаст дубликата.
    """

    tenant_fk_fields = ["batch", "warehouse", "destination_warehouse",
                        "consumed_by_group", "consumed_by_animal"]

    class MovementType(models.TextChoices):
        PURCHASE = "purchase", "Приход"
        TRANSFER_OUT = "transfer_out", "Перемещение (расход)"
        TRANSFER_IN = "transfer_in", "Перемещение (приход)"
        ISSUE = "issue", "Выдача"
        WRITEOFF = "writeoff", "Списание"
        ADJUST = "adjust", "Корректировка"
        RETURN_SUPPLIER = "return_supplier", "Возврат поставщику"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        "Ключ идемпотентности",
        default=uuid.uuid4,
        help_text="Защита от двойной записи при повторной отправке. "
                  "Уникален в рамках хозяйства (см. Meta.constraints).",
    )
    movement_type = models.CharField(
        "Тип движения",
        max_length=20,
        choices=MovementType.choices,
    )
    batch = models.ForeignKey(
        FeedBatch,
        on_delete=models.PROTECT,
        related_name="movements",
        verbose_name="Партия",
    )
    warehouse = models.ForeignKey(
        FeedWarehouse,
        on_delete=models.PROTECT,
        related_name="movements",
        verbose_name="Склад",
    )
    destination_warehouse = models.ForeignKey(
        FeedWarehouse,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="incoming_movements",
        verbose_name="Склад-получатель",
        help_text="Заполняется только для transfer.",
    )

    # Для transfer in/out двух разных movement-объектов используется один
    # correlation_uuid, чтобы их можно было сопоставить и не считать дважды.
    correlation_uuid = models.UUIDField(
        "Связка transfer in/out", null=True, blank=True, db_index=True,
    )

    quantity = models.DecimalField(
        "Количество (всегда положительное; знак определяется типом)",
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit = models.CharField(
        "Единица измерения",
        max_length=10,
        choices=FeedItem.Unit.choices,
        default=FeedItem.Unit.KG,
    )
    unit_cost = models.DecimalField(
        "Цена за единицу (для прихода)",
        max_digits=14, decimal_places=4,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    total_cost = models.DecimalField(
        "Итог (количество × цена)",
        max_digits=14, decimal_places=2,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField("Валюта", max_length=3, default="RUB")

    movement_date = models.DateField("Дата операции")
    document_no = models.CharField("Номер документа", max_length=80, blank=True)

    # Расходные движения могут быть привязаны к группе/животному/рациону —
    # для последующего расчёта себестоимости.
    consumed_by_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements",
        verbose_name="Расход на группу",
    )
    consumed_by_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements",
        verbose_name="Расход на животное",
    )
    note = models.TextField("Примечание", blank=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements_recorded",
        verbose_name="Записал",
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_movements",
        verbose_name="Хозяйство",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Движение корма"
        verbose_name_plural = "Движения кормов"
        ordering = ["-movement_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"],
                name="feedmovement_uniq_tenant_idem",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="feedmovement_quantity_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__isnull=True) | models.Q(unit_cost__gte=0),
                name="feedmovement_unit_cost_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(total_cost__isnull=True) | models.Q(total_cost__gte=0),
                name="feedmovement_total_cost_gte_0",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "batch", "warehouse"],
                name="feedmove_batch_wh_idx",
            ),
            models.Index(
                fields=["tenant", "movement_type", "-movement_date"],
                name="feedmove_type_date_idx",
            ),
        ]

    def __str__(self):
        return f"{self.get_movement_type_display()} {self.batch} × {self.quantity}"

    def clean(self):
        super().clean()
        if self.quantity is None or self.quantity <= 0:
            raise ValidationError({"quantity": "Количество должно быть > 0."})
        if self.movement_type == self.MovementType.TRANSFER_OUT and not self.destination_warehouse:
            raise ValidationError({
                "destination_warehouse": "Для перемещения укажите склад-получатель.",
            })
        if (
            self.movement_type == self.MovementType.TRANSFER_OUT
            and self.destination_warehouse_id == self.warehouse_id
        ):
            raise ValidationError("Склад-получатель должен отличаться от склада-отправителя.")

    @property
    def is_outflow(self) -> bool:
        return self.movement_type in (
            self.MovementType.TRANSFER_OUT,
            self.MovementType.ISSUE,
            self.MovementType.WRITEOFF,
            self.MovementType.RETURN_SUPPLIER,
        )

    @property
    def is_inflow(self) -> bool:
        return self.movement_type in (
            self.MovementType.PURCHASE,
            self.MovementType.TRANSFER_IN,
        )

    def signed_quantity(self) -> Decimal:
        """Знак-aware quantity: положительная для прихода, отрицательная для расхода."""
        if self.is_outflow:
            return -self.quantity
        if self.movement_type == self.MovementType.ADJUST:
            return self.quantity  # adjust может быть положительный или отрицательный по семантике
        return self.quantity


class FeedStockBalance(models.Model):
    """
    Денормализованный остаток (batch × warehouse).

    Update-семантика: при каждом FeedStockMovement сервис
    FeedStockService.apply_movement() пересчитывает запись через
    select_for_update.

    Если денормализация рассинхронизировалась — пересчитывается из
    movements: FeedStockService.recompute_balance(batch, warehouse).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(
        FeedBatch,
        on_delete=models.PROTECT,
        related_name="balances",
        verbose_name="Партия",
    )
    warehouse = models.ForeignKey(
        FeedWarehouse,
        on_delete=models.PROTECT,
        related_name="balances",
        verbose_name="Склад",
    )
    quantity = models.DecimalField(
        "Текущий остаток",
        max_digits=14, decimal_places=3,
        default=Decimal("0"),
    )
    last_movement_at = models.DateTimeField(
        "Последнее движение", null=True, blank=True,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_stock_balances",
        verbose_name="Хозяйство",
    )

    class Meta:
        verbose_name = "Остаток корма"
        verbose_name_plural = "Остатки кормов"
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "warehouse"],
                name="feedbalance_unique_batch_wh",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "warehouse"], name="feedbal_tenant_wh_idx"),
        ]

    def __str__(self):
        return f"{self.batch} @ {self.warehouse}: {self.quantity}"
