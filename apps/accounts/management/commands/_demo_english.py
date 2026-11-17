"""
Английский вариант демо-данных (`seed_test_data --language en`, `DEMO_LANGUAGE=en`).

Демо создаётся как обычно, а затем текстовые поля данных хозяйства
переводятся по словарю. Тексты, которые система строит сама (описания затрат,
движений корма и т. п.), уже получаются на английском: сид выполняется
с активным английским языком. Тест `test_cov_demo_english` проверяет, что
после перевода в данных хозяйства не остаётся кириллицы.
"""
import re

from django.apps import apps
from django.db import models

from apps.core.reference_names import BREEDS_EN

# Порядок не важен: замены применяются от длинных строк к коротким.
DEMO_EN = {
    # хозяйство и люди
    "Пилотное хозяйство": "Pilot Farm",
    "Администратор": "Administrator",
    "Техподдержка": "Support",
    "Петр": "Peter", "Иванов": "Ivanov",
    "Мария": "Maria", "Сидорова": "Sidorova",
    "Алексей": "Alex", "Фермеров": "Farmer",
    "Ольга": "Olga", "Счётова": "Banks",
    "Дмитрий": "Dmitry", "Козлов": "Kozlov",
    # здания, группы
    "Корпус А": "Barn A", "Корпус Б": "Barn B", "Пастбище Южное": "South Pasture",
    "Овцы — Секция А-1": "Sheep — Section A-1", "Овцы — Секция А-2": "Sheep — Section A-2",
    "КРС молочный — Секция Б-1": "Dairy cattle — Section B-1",
    "КРС мясной — Секция Б-2": "Beef cattle — Section B-2",
    "Выпас — Загон 1": "Grazing — Paddock 1",
    "Секция А-1": "Section A-1", "Секция А-2": "Section A-2",
    "Секция Б-1": "Section B-1", "Секция Б-2": "Section B-2", "Загон 1": "Paddock 1",
    # клички
    "Звёздочка": "Star", "Белянка": "Blanche", "Кудряш": "Curly", "Пушинка": "Fluffy",
    "Барашек": "Lambkin", "Снежок": "Snowball", "Тучка": "Cloudy", "Вихрь": "Whirlwind",
    "Дымка": "Misty", "Рыжик": "Ginger", "Ласка": "Velvet", "Облачко": "Puff",
    "Бурёнка": "Brownie", "Буренка": "Browny", "Зорька": "Dawn", "Маруся": "Molly",
    "Ночка": "Midnight", "Гром": "Thunder", "Милка": "Milly", "Красотка": "Beauty",
    "Пеструшка": "Patches", "Ромашка": "Daisy", "Умница": "Smarty", "Богатырь": "Titan",
    "Геркулес": "Hercules", "Атлант": "Atlas", "Дубок": "Oakley", "Могучий": "Mighty",
    "Крепыш": "Sturdy", "Силач": "Brutus", "Удалец": "Champ",
    # препараты
    "Ивермектин": "Ivermectin", "Ивермек": "Ivermek", "НВЦ Агроветзащита": "NVC Agrovetzashchita",
    "Тривитамин": "Trivitamin", "Витамины A, D3, E": "Vitamins A, D3, E", "Мосагроген": "Mosagrogen",
    "Энрофлоксацин": "Enrofloxacin", "ВНИИЗЖ": "ARRIAH", "Бициллин-5": "Bicillin-5",
    "Бензатина бензилпенициллин": "Benzathine benzylpenicillin", "Синтез": "Sintez",
    "Альбендазол": "Albendazole",
    "+5..+25 °C, защищать от света": "+5…+25 °C, protect from light",
    "+5..+25 °C, в сухом месте": "+5…+25 °C, store in a dry place",
    "+10..+20 °C, в сухом месте": "+10…+20 °C, store in a dry place",
    # дозы и записи ветеринара
    "0,5 мл/50 кг (скорректированная доза)": "0.5 ml/50 kg (corrected dose)",
    "1 мл/50 кг": "1 ml/50 kg", "600 000 ЕД": "600,000 IU", "7,5 мг/кг": "7.5 mg/kg",
    "2,5 мг/кг, 5 дней": "2.5 mg/kg for 5 days", "2 мл в/м": "2 ml IM", "1 мл в/м": "1 ml IM",
    "Вакцинация проведена успешно": "Vaccination completed successfully",
    "Вакцинация проведена без осложнений": "Vaccination completed without complications",
    "Клинически здоров": "Clinically healthy",
    "Отклонений не выявлено": "No abnormalities found",
    "Незначительная хромота на правую переднюю": "Slight lameness in the right foreleg",
    "Рекомендовано наблюдение, повторный осмотр через 7 дней": "Monitoring recommended; re-examine in 7 days",
    "Дегельминтизация проведена": "Deworming completed",
    "Респираторная инфекция": "Respiratory infection",
    "Начат курс лечения": "Course of treatment started",
    "Гиповитаминоз": "Hypovitaminosis",
    "Курс витаминотерапии": "Vitamin therapy course",
    "Профилактическое введение витаминов": "Preventive vitamin injection",
    "Исправлена дозировка: была указана некорректная доза": "Dosage corrected: an incorrect dose had been entered",
    # ветеринарный план
    "Плановая ревакцинация": "Scheduled revaccination",
    "Контрольный осмотр после лечения": "Follow-up examination after treatment",
    "Повторный курс антибиотика — просрочено": "Repeat antibiotic course — overdue",
    "Забор крови для анализа": "Blood sampling for testing",
    "Плановая дегельминтизация всей секции": "Scheduled deworming of the whole section",
    "Плановая вакцинация стада": "Scheduled herd vaccination",
    "Витаминизация": "Vitamin supplementation",
    # события, обмен с ВетИС
    "Плановое взвешивание": "Scheduled weighing",
    "Плановое перемещение": "Scheduled transfer",
    "ConnectionError: ВетИС не отвечает (timeout 30s)": "ConnectionError: VetIS is not responding (timeout 30 s)",
    "HTTP 503 Service Unavailable — ВетИС на техобслуживании": "HTTP 503 Service Unavailable — VetIS is under maintenance",
    # корма, рационы, финансы, датчики
    "Сено луговое": "Meadow hay", "Ячмень дроблёный": "Crushed barley", "Соль-лизунец": "Salt lick",
    "Центральный склад": "Central warehouse", "Склад у выпаса": "Pasture store",
    "ООО «Агрокорм»": "Agrokorm LLC", "Откорм МРС, зима": "Sheep fattening, winter",
    "Вакцинация и противопаразитарная обработка": "Vaccination and parasite treatment",
    "Шерсть, сезонная стрижка": "Wool, seasonal shearing",
    "Продажа ремонтного молодняка": "Sale of replacement young stock",
    "Молоко, сборное за декаду": "Milk, pooled over ten days",
    "Весы на проходе Б-1": "Walk-through scale B-1", "Климат-датчик Б-1": "Climate sensor B-1",
    "ТН-": "WB-",
}

_ORDERED = sorted({**BREEDS_EN, **DEMO_EN}.items(), key=lambda kv: len(kv[0]), reverse=True)
CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def translate_text(value: str) -> str:
    if not value or not CYRILLIC.search(value):
        return value
    for ru, en in _ORDERED:
        if ru in value:
            value = value.replace(ru, en)
    return value


def _translate_json(value):
    if isinstance(value, str):
        return translate_text(value)
    if isinstance(value, list):
        return [_translate_json(v) for v in value]
    if isinstance(value, dict):
        return {k: _translate_json(v) for k, v in value.items()}
    return value


def tenant_models():
    """Модели с данными хозяйства: всё, что ссылается на Tenant, плюс сам Tenant."""
    tenant_model = apps.get_model("accounts", "Tenant")
    result = [tenant_model]
    for model in apps.get_models():
        try:
            field = model._meta.get_field("tenant")
        except Exception:  # noqa: S112 — у модели нет поля tenant
            continue
        if getattr(field, "related_model", None) is tenant_model:
            result.append(model)
    return result


def text_fields(model):
    """Текстовые поля без вариантов выбора. Поле, у которого есть английская пара
    (`name` и `name_en`), показывается на языке интерфейса — его не переводим."""
    names = {f.name for f in model._meta.concrete_fields}
    return [f for f in model._meta.concrete_fields
            if isinstance(f, models.CharField | models.TextField | models.JSONField) and not f.choices
            and f"{f.name}_en" not in names]


def iter_tenant_values(tenant):
    """(модель, pk, поле, значение) для всех текстовых полей данных хозяйства."""
    for model in tenant_models():
        fields = text_fields(model)
        if not fields:
            continue
        qs = model._base_manager.filter(pk=tenant.pk) if model._meta.model_name == "tenant" \
            else model._base_manager.filter(tenant=tenant)
        for row in qs.values("pk", *[f.attname for f in fields]):
            pk = row.pop("pk")
            for name, value in row.items():
                yield model, pk, name, value


def translate_tenant(tenant) -> int:
    """Перевести данные хозяйства на английский. Возвращает число изменённых записей."""
    changes: dict[tuple, dict] = {}
    for model, pk, name, value in iter_tenant_values(tenant):
        new = _translate_json(value) if not isinstance(value, str) else translate_text(value)
        if new != value:
            changes.setdefault((model, pk), {})[name] = new
    for (model, pk), values in changes.items():
        model._base_manager.filter(pk=pk).update(**values)
    return len(changes)


def leftovers(tenant) -> list[str]:
    """Строки с кириллицей, оставшиеся в данных хозяйства (для теста и проверки)."""
    found = []
    for model, _pk, name, value in iter_tenant_values(tenant):
        text = value if isinstance(value, str) else repr(value)
        if text and CYRILLIC.search(text):
            found.append(f"{model.__name__}.{name}: {text[:80]}")
    return found
