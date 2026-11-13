"""
Демо-данные экономических разделов для seed_test_data: корма (склады, партии,
перемещение), рацион с выдачами за неделю, финансы (затраты, выручка),
датчики с телеметрией и выгрузка в госсистему.

Данные создаются через те же сервисы, что и в работе (record_purchase,
feed_group, record_revenue, run_export_job), поэтому остатки, затраты и
файл выгрузки согласованы между разделами. Повторный запуск ничего не
дублирует: каждый раздел пропускается, если у хозяйства уже есть его данные.
"""
import uuid
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from apps.cis.models import GovExportJob
from apps.cis.services import run_export_job
from apps.feed.models import FeedBatch, FeedItem, FeedStockMovement, FeedSupplier, FeedWarehouse
from apps.feed.services import FeedStockService, record_purchase
from apps.finance.models import RevenueEntry
from apps.finance.services import ensure_defaults, record_revenue, record_vet_cost
from apps.iot.models import IoTDevice, TelemetryRecord
from apps.rations.models import Ration, RationAssignment, RationLine
from apps.rations.services import FeedingRequest, feed_group

FEEDS = [
    # sku, название, тип, цена за кг, закуплено кг
    ("HAY-01", "Сено луговое", FeedItem.FeedType.HAY, Decimal("9.50"), Decimal("3000")),
    ("GRN-01", "Ячмень дроблёный", FeedItem.FeedType.GRAIN, Decimal("16.00"), Decimal("1200")),
    ("MIN-01", "Соль-лизунец", FeedItem.FeedType.SALT, Decimal("22.00"), Decimal("100")),
]
RATION_LINES = {"HAY-01": Decimal("1.6"), "GRN-01": Decimal("0.35"), "MIN-01": Decimal("0.01")}
FEEDING_DAYS = 7


def seed_economy(cmd, *, users, groups, animals, today):
    """Точка входа из seed_test_data.handle()."""
    tenant = cmd.tenant
    main = _feed(cmd, tenant, users, today)
    _ration(cmd, tenant, users, groups, main, today)
    _finance(cmd, tenant, users, animals, today)
    _iot(cmd, tenant, groups)
    _cis(cmd, tenant, users, today)


def _feed(cmd, tenant, users, today):
    cmd.stdout.write("\n--- Корма ---")
    main, _ = FeedWarehouse.objects.get_or_create(tenant=tenant, name="Центральный склад")
    if FeedBatch.objects.filter(tenant=tenant).exists():
        cmd.stdout.write("  Партии кормов уже есть, пропуск")
        return main
    field, _ = FeedWarehouse.objects.get_or_create(tenant=tenant, name="Склад у выпаса")
    supplier, _ = FeedSupplier.objects.get_or_create(tenant=tenant, name="ООО «Агрокорм»")
    zootech = users.get("zootech")
    for sku, name, feed_type, price, quantity in FEEDS:
        item, _ = FeedItem.objects.get_or_create(tenant=tenant, sku=sku, defaults={
            "name": name, "feed_type": feed_type, "unit": FeedItem.Unit.KG})
        batch = FeedBatch.objects.create(
            tenant=tenant, feed_item=item, supplier=supplier, batch_number=f"{sku}-2026-1",
            manufactured_at=today - timedelta(days=40), expires_at=today + timedelta(days=200),
            initial_quantity=quantity, unit_cost=price)
        record_purchase(batch=batch, warehouse=main, quantity=quantity, unit="kg", unit_cost=price,
                        movement_date=today - timedelta(days=30), document_no=f"ТН-{sku}", user=zootech)
        cmd.stdout.write(f"  + {name}: {quantity} кг по {price} ₽")
    hay = FeedBatch.objects.get(tenant=tenant, feed_item__sku="HAY-01")
    transfer = FeedStockMovement.objects.create(
        idempotency_key=uuid.uuid4(), movement_type=FeedStockMovement.MovementType.TRANSFER_OUT,
        batch=hay, warehouse=main, destination_warehouse=field, quantity=Decimal("400"), unit="kg",
        movement_date=today - timedelta(days=20), recorded_by=zootech, tenant=tenant)
    FeedStockService.apply_movement(transfer)
    cmd.stdout.write("  + Перемещение: 400 кг сена на склад у выпаса")
    return main


def _ration(cmd, tenant, users, groups, warehouse, today):
    cmd.stdout.write("\n--- Рационы ---")
    group = groups.get("Овцы — Секция А-1")
    if group is None or RationAssignment.objects.filter(tenant=tenant).exists():
        cmd.stdout.write("  Назначения рационов уже есть, пропуск")
        return
    ration = Ration.objects.create(tenant=tenant, name="Откорм МРС, зима", target_species=group.species,
                                   target_status=Ration.TargetStatus.FATTENING)
    for sku, norm in RATION_LINES.items():
        RationLine.objects.create(tenant=tenant, ration=ration, quantity_per_head_per_day=norm, unit="kg",
                                  feed_item=FeedItem.objects.get(tenant=tenant, sku=sku))
    assignment = RationAssignment.objects.create(
        tenant=tenant, ration=ration, housing_group=group, start_date=today - timedelta(days=FEEDING_DAYS),
        assigned_by=users.get("zootech"))
    for day in range(FEEDING_DAYS, 0, -1):
        feed_group(FeedingRequest(assignment=assignment, warehouse=warehouse, fed_at=today - timedelta(days=day),
                                  user=users.get("zootech")))
    cmd.stdout.write(f"  + {ration.name} → {group.name}, выдачи за {FEEDING_DAYS} дней")


def _finance(cmd, tenant, users, animals, today):
    cmd.stdout.write("\n--- Финансы ---")
    ensure_defaults(tenant)
    if RevenueEntry.objects.filter(tenant=tenant).exists():
        cmd.stdout.write("  Выручка уже есть, пропуск")
        return
    currency = tenant.default_currency or "RUB"
    accountant = users.get("accountant")
    record_vet_cost(tenant=tenant, animal=animals[0], amount=Decimal("1850"), currency=currency,
                    event_date=today - timedelta(days=12), description="Вакцинация и противопаразитарная обработка",
                    source_type="manual", user=accountant)
    sales = [
        (RevenueEntry.Source.WOOL_SALE, Decimal("38400"), Decimal("320"), "kg", 25, "Шерсть, сезонная стрижка"),
        (RevenueEntry.Source.ANIMAL_SALE, Decimal("96000"), Decimal("8"), "head", 10, "Продажа ремонтного молодняка"),
        (RevenueEntry.Source.MILK_SALE, Decimal("51200"), Decimal("1600"), "l", 3, "Молоко, сборное за декаду"),
    ]
    for source, amount, quantity, unit, days_ago, description in sales:
        record_revenue(tenant=tenant, source=source, amount=amount, currency=currency, quantity=quantity, unit=unit,
                       event_date=today - timedelta(days=days_ago), description=description, user=accountant)
    cmd.stdout.write(f"  + Затраты на корма (по выдачам), ветеринария, выручка: {len(sales)} записи")


def _iot(cmd, tenant, groups):
    cmd.stdout.write("\n--- Датчики ---")
    group = groups.get("КРС молочный — Секция Б-1")
    now = timezone.now()
    devices = [
        ("SCALE-B1-01", "Весы на проходе Б-1", IoTDevice.DeviceType.WEIGHT_SCALE, "weight_kg", "kg", 480.0, 6.0),
        ("CLIMATE-B1-01", "Климат-датчик Б-1", IoTDevice.DeviceType.TEMP_HUMIDITY, "temperature_c", "°C", 14.0, 1.5),
    ]
    for external_id, name, device_type, metric, unit, base, spread in devices:
        device, created = IoTDevice.objects.get_or_create(tenant=tenant, external_id=external_id, defaults={
            "name": name, "device_type": device_type, "status": IoTDevice.Status.ACTIVE,
            "housing_group": group, "location": getattr(group, "location", None), "last_seen_at": now})
        if not created:
            cmd.stdout.write(f"  . {name} (уже есть)")
            continue
        # телеметрия неизменяема (триггеры БД) — пишется только для нового устройства
        TelemetryRecord.objects.bulk_create([
            TelemetryRecord(device=device, tenant=tenant, metric=metric, unit=unit,
                            value_numeric=round(base + spread * ((hour * 7) % 11 - 5) / 5, 1),
                            measured_at=now - timedelta(hours=hour), source_message_id=f"demo-{external_id}-{hour}")
            for hour in range(48, 0, -1)
        ])
        cmd.stdout.write(f"  + {name}: 48 измерений за двое суток")


def _cis(cmd, tenant, users, today):
    cmd.stdout.write("\n--- Госотчётность ---")
    if GovExportJob.objects.filter(tenant=tenant).exists():
        cmd.stdout.write("  Выгрузки уже есть, пропуск")
        return
    job = GovExportJob.objects.create(
        tenant=tenant, country_code=tenant.country_code or "RU", gov_system="vetis",
        job_type=GovExportJob.JobType.ANIMAL_REGISTRY, file_format=GovExportJob.Format.CSV,
        period_to=today, requested_by=users.get("admin"), status=GovExportJob.Status.QUEUED)
    run_export_job(job)
    cmd.stdout.write(f"  + Реестр животных: {job.get_status_display()}, записей {job.record_count}")


def flush_models():
    """Модели раздела для --flush (сначала зависимые). Датчики не удаляются: телеметрия неизменяема."""
    from apps.feed.models import FeedStockBalance
    from apps.finance.models import CostAllocation, CostCategory, CostCenter, CostEntry
    from apps.rations.models import FeedingRecord

    return [
        (GovExportJob, "Выгрузки в госсистемы"),
        (FeedingRecord, "Выдачи рационов"),
        (RationAssignment, "Назначения рационов"),
        (RationLine, "Строки рационов"),
        (Ration, "Рационы"),
        (CostAllocation, "Распределения затрат"),
        (CostEntry, "Затраты"),
        (RevenueEntry, "Выручка"),
        (CostCategory, "Статьи затрат"),
        (CostCenter, "Центры затрат"),
        (FeedStockBalance, "Остатки кормов"),
        (FeedStockMovement, "Движения кормов"),
        (FeedBatch, "Партии кормов"),
        (FeedSupplier, "Поставщики кормов"),
        (FeedWarehouse, "Склады кормов"),
        (FeedItem, "Корма"),
    ]
