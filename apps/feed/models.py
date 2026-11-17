"""
Кормовой склад хозяйства.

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
from django.utils.translation import gettext, gettext_lazy
from simple_history.models import HistoricalRecords

from apps.core.mixins import TenantFKValidationMixin

# Короткие обозначения единиц для таблиц: «2 932,8 кг», а не «kg» или «Килограмм»
UNIT_SHORT = {
    "kg": gettext_lazy("кг"),
    "ton": gettext_lazy("т"),
    "l": gettext_lazy("л"),
    "bag": gettext_lazy("меш."),
    "piece": gettext_lazy("шт."),
}


def unit_short(code: str) -> str:
    return str(UNIT_SHORT.get(code, code))


class FeedItem(models.Model):
    """
    Карточка корма — справочник видов корма для tenant'а.

    Уникальность по (tenant, sku) и (tenant, name).
    """

    class FeedType(models.TextChoices):
        GRAIN = "grain", gettext_lazy("Зерно")
        FORAGE = "forage", gettext_lazy("Грубый корм")
        SILAGE = "silage", gettext_lazy("Силос/сенаж")
        HAY = "hay", gettext_lazy("Сено")
        CONCENTRATE = "concentrate", gettext_lazy("Концентрат")
        PREMIX = "premix", gettext_lazy("Премикс")
        MINERAL = "mineral", gettext_lazy("Минеральная подкормка")
        SALT = "salt", gettext_lazy("Соль")
        WATER = "water", gettext_lazy("Вода")
        OTHER = "other", gettext_lazy("Прочее")

    class Unit(models.TextChoices):
        KG = "kg", gettext_lazy("Килограмм")
        TON = "ton", gettext_lazy("Тонна")
        L = "l", gettext_lazy("Литр")
        BAG = "bag", gettext_lazy("Мешок")
        PIECE = "piece", gettext_lazy("Шт.")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sku = models.CharField(gettext_lazy("Артикул"), max_length=50)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    feed_type = models.CharField(
        gettext_lazy("Тип корма"),
        max_length=20,
        choices=FeedType.choices,
        default=FeedType.OTHER,
    )
    unit = models.CharField(
        gettext_lazy("Базовая единица"),
        max_length=10,
        choices=Unit.choices,
        default=Unit.KG,
    )
    description = models.TextField(gettext_lazy("Описание"), blank=True)
    nutrient_data = models.JSONField(
        gettext_lazy("Питательная ценность"),
        default=dict,
        blank=True,
        help_text=gettext_lazy("Свободный JSON: protein_pct, energy_mj, fiber_pct и т.д."),
    )
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_items",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Карточка корма")
        verbose_name_plural = gettext_lazy("Карточки кормов")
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

    @property
    def unit_short(self) -> str:
        return unit_short(self.unit)


class FeedSupplier(models.Model):
    """Поставщик корма — расширенная карточка с контактами и метаданными."""

    class SupplierStatus(models.TextChoices):
        ACTIVE = "active", gettext_lazy("Активен")
        BLOCKED = "blocked", gettext_lazy("Заблокирован")
        ARCHIVED = "archived", gettext_lazy("В архиве")

    class SupplierType(models.TextChoices):
        COMPANY = "company", gettext_lazy("Юридическое лицо")
        ENTREPRENEUR = "entrepreneur", gettext_lazy("ИП")
        FARM = "farm", gettext_lazy("КФХ / Ферма")
        PRIVATE = "private", gettext_lazy("Физическое лицо")
        OTHER = "other", gettext_lazy("Прочее")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    supplier_type = models.CharField(
        gettext_lazy("Тип поставщика"),
        max_length=20,
        choices=SupplierType.choices,
        default=SupplierType.COMPANY,
    )
    contact_person = models.CharField(gettext_lazy("Контактное лицо"), max_length=200, blank=True)
    phone = models.CharField(gettext_lazy("Телефон"), max_length=40, blank=True)
    email = models.EmailField("Email", blank=True)
    address = models.CharField(gettext_lazy("Адрес"), max_length=400, blank=True)
    website = models.URLField(gettext_lazy("Сайт"), blank=True)
    # Legacy-поле, оставлено для обратной совместимости (старые формы).
    contact = models.CharField(gettext_lazy("Контакт (старое поле)"), max_length=200, blank=True)
    inn = models.CharField(gettext_lazy("ИНН/БИН/УНП"), max_length=20, blank=True)
    product_types = models.CharField(
        gettext_lazy("Виды поставляемой продукции"),
        max_length=300,
        blank=True,
        help_text=gettext_lazy("Через запятую: «зерно, сено, премиксы». Используется для фильтрации."),
    )
    status = models.CharField(
        gettext_lazy("Статус"),
        max_length=15,
        choices=SupplierStatus.choices,
        default=SupplierStatus.ACTIVE,
    )
    rating = models.PositiveSmallIntegerField(
        gettext_lazy("Рейтинг (0–5)"),
        default=0,
        help_text=gettext_lazy("Субъективная оценка надёжности поставщика."),
    )
    note = models.TextField(gettext_lazy("Примечание"), blank=True)
    is_active = models.BooleanField(
        gettext_lazy("Активен (старое поле)"),
        default=True,
        help_text=gettext_lazy("Оставлено для совместимости; основное поле — «Статус»."),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_suppliers",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        verbose_name = gettext_lazy("Поставщик корма")
        verbose_name_plural = gettext_lazy("Поставщики кормов")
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
    name = models.CharField(gettext_lazy("Название"), max_length=200)
    location = models.ForeignKey(
        "core.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_warehouses",
        verbose_name=gettext_lazy("Локация"),
    )
    is_active = models.BooleanField(gettext_lazy("Активен"), default=True)
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_warehouses",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = gettext_lazy("Склад кормов")
        verbose_name_plural = gettext_lazy("Склады кормов")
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
        verbose_name=gettext_lazy("Корм"),
    )
    supplier = models.ForeignKey(
        FeedSupplier,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="batches",
        verbose_name=gettext_lazy("Поставщик"),
    )
    batch_number = models.CharField(gettext_lazy("№ партии"), max_length=80)
    manufactured_at = models.DateField(gettext_lazy("Дата производства"), null=True, blank=True)
    expires_at = models.DateField(gettext_lazy("Срок годности"), null=True, blank=True)
    initial_quantity = models.DecimalField(
        gettext_lazy("Изначальное количество"),
        max_digits=14, decimal_places=3,
        default=Decimal("0"),
        validators=[MinValueValidator(0)],
    )
    unit_cost = models.DecimalField(
        gettext_lazy("Себестоимость единицы"),
        max_digits=14, decimal_places=4,
        default=Decimal("0"),
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB")
    quality_certificate = models.CharField(
        gettext_lazy("№ сертификата качества"), max_length=120, blank=True,
    )
    note = models.TextField(gettext_lazy("Примечание"), blank=True)
    is_quarantined = models.BooleanField(
        gettext_lazy("На карантине / запрещена к выдаче"),
        default=False,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_batches",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = gettext_lazy("Партия корма")
        verbose_name_plural = gettext_lazy("Партии кормов")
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
        PURCHASE = "purchase", gettext_lazy("Приход")
        TRANSFER_OUT = "transfer_out", gettext_lazy("Перемещение (расход)")
        TRANSFER_IN = "transfer_in", gettext_lazy("Перемещение (приход)")
        ISSUE = "issue", gettext_lazy("Выдача")
        WRITEOFF = "writeoff", gettext_lazy("Списание")
        ADJUST = "adjust", gettext_lazy("Корректировка")
        RETURN_SUPPLIER = "return_supplier", gettext_lazy("Возврат поставщику")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.UUIDField(
        gettext_lazy("Ключ идемпотентности"),
        default=uuid.uuid4,
        help_text=gettext_lazy("Защита от двойной записи при повторной отправке. "
                  "Уникален в рамках хозяйства (см. Meta.constraints)."),
    )
    movement_type = models.CharField(
        gettext_lazy("Тип движения"),
        max_length=20,
        choices=MovementType.choices,
    )
    batch = models.ForeignKey(
        FeedBatch,
        on_delete=models.PROTECT,
        related_name="movements",
        verbose_name=gettext_lazy("Партия"),
    )
    warehouse = models.ForeignKey(
        FeedWarehouse,
        on_delete=models.PROTECT,
        related_name="movements",
        verbose_name=gettext_lazy("Склад"),
    )
    destination_warehouse = models.ForeignKey(
        FeedWarehouse,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="incoming_movements",
        verbose_name=gettext_lazy("Склад-получатель"),
        help_text=gettext_lazy("Заполняется только для перемещения."),
    )

    # Для transfer in/out двух разных movement-объектов используется один
    # correlation_uuid, чтобы их можно было сопоставить и не считать дважды.
    correlation_uuid = models.UUIDField(
        gettext_lazy("Пара перемещения (расход и приход)"), null=True, blank=True, db_index=True,
    )

    quantity = models.DecimalField(
        gettext_lazy("Количество (всегда положительное; знак определяется типом)"),
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit = models.CharField(
        gettext_lazy("Единица измерения"),
        max_length=10,
        choices=FeedItem.Unit.choices,
        default=FeedItem.Unit.KG,
    )
    unit_cost = models.DecimalField(
        gettext_lazy("Цена за единицу (для прихода)"),
        max_digits=14, decimal_places=4,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    total_cost = models.DecimalField(
        gettext_lazy("Итог (количество × цена)"),
        max_digits=14, decimal_places=2,
        null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(gettext_lazy("Валюта"), max_length=3, default="RUB")

    movement_date = models.DateField(gettext_lazy("Дата операции"))
    document_no = models.CharField(gettext_lazy("Номер документа"), max_length=80, blank=True)

    # Расходные движения могут быть привязаны к группе/животному/рациону —
    # для последующего расчёта себестоимости.
    consumed_by_group = models.ForeignKey(
        "core.HousingGroup",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements",
        verbose_name=gettext_lazy("Расход на группу"),
    )
    consumed_by_animal = models.ForeignKey(
        "core.Animal",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements",
        verbose_name=gettext_lazy("Расход на животное"),
    )
    note = models.TextField(gettext_lazy("Примечание"), blank=True)

    recorded_by = models.ForeignKey(
        "accounts.User",
        null=True,
        on_delete=models.SET_NULL,
        related_name="feed_movements_recorded",
        verbose_name=gettext_lazy("Записал"),
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_movements",
        verbose_name=gettext_lazy("Хозяйство"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = gettext_lazy("Движение корма")
        verbose_name_plural = gettext_lazy("Движения кормов")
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

    @property
    def unit_short(self) -> str:
        return unit_short(self.unit)

    def clean(self):
        super().clean()
        if self.quantity is None or self.quantity <= 0:
            raise ValidationError({"quantity": gettext("Количество должно быть > 0.")})
        if self.movement_type == self.MovementType.TRANSFER_OUT and not self.destination_warehouse:
            raise ValidationError({
                "destination_warehouse": gettext("Для перемещения укажите склад-получатель."),
            })
        if (
            self.movement_type == self.MovementType.TRANSFER_OUT
            and self.destination_warehouse_id == self.warehouse_id
        ):
            raise ValidationError(gettext("Склад-получатель должен отличаться от склада-отправителя."))

    @property
    def is_outflow(self) -> bool:
        return self.movement_type in (
            self.MovementType.TRANSFER_OUT,
            self.MovementType.ISSUE,
            self.MovementType.WRITEOFF,
            self.MovementType.RETURN_SUPPLIER,
        )

    def signed_quantity(self) -> Decimal:
        """Знак-aware quantity: положительная для прихода, отрицательная для расхода."""
        if self.is_outflow:
            return -self.quantity
        return self.quantity  # приход, парный приход и корректировка (количество всегда > 0)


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
        verbose_name=gettext_lazy("Партия"),
    )
    warehouse = models.ForeignKey(
        FeedWarehouse,
        on_delete=models.PROTECT,
        related_name="balances",
        verbose_name=gettext_lazy("Склад"),
    )
    quantity = models.DecimalField(
        gettext_lazy("Текущий остаток"),
        max_digits=14, decimal_places=3,
        default=Decimal("0"),
    )
    last_movement_at = models.DateTimeField(
        gettext_lazy("Последнее движение"), null=True, blank=True,
    )
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="feed_stock_balances",
        verbose_name=gettext_lazy("Хозяйство"),
    )

    class Meta:
        verbose_name = gettext_lazy("Остаток корма")
        verbose_name_plural = gettext_lazy("Остатки кормов")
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
