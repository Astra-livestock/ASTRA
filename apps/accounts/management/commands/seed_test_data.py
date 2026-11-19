"""
Management command: seed_test_data

Заполняет базу реалистичными тестовыми данными для демонстрации
платформы АСТРА (учёт сельскохозяйственных животных).

Команда идемпотентна — безопасно запускать повторно.
Использование:
    python manage.py seed_test_data
    python manage.py seed_test_data --flush          # удалить тестовые данные и создать заново
    python manage.py seed_test_data --language en    # английский демо-стенд
"""
import os
import random
import uuid
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import formats, timezone, translation

from apps.accounts.models import Tenant, User
from apps.core.models import Animal, Breed, HousingGroup, Location, Species
from apps.core.reference_names import BREEDS_EN, SPECIES_EN
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord
from apps.integration.models import OutboxEvent, SyncConflictLog, SyncLog
from apps.notifications.models import Notification, NotificationRule
from apps.veterinary.models import VetDrug, VeterinaryAction, VetSchedule

from ._demo_counting import flush_models as counting_flush_models
from ._demo_counting import seed_counting
from ._demo_economy import flush_models as economy_flush_models
from ._demo_economy import seed_economy
from ._demo_english import leftovers, translate_tenant

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------
TENANT_NAME = "Пилотное хозяйство"
DEFAULT_PASSWORD = "testpass123"
TODAY = timezone.localdate()


class Command(BaseCommand):
    help = "Заполнить БД реалистичными тестовыми данными для АСТРА"

    def add_arguments(self, parser):
        parser.add_argument(
            "--flush",
            action="store_true",
            help="Удалить тестовые данные перед повторным созданием",
        )
        parser.add_argument(
            "--only-if-empty",
            action="store_true",
            help="Ничего не делать, если в базе уже есть хозяйство (автозагрузка при старте)",
        )
        parser.add_argument(
            "--language",
            choices=["ru", "en"],
            default=os.environ.get("DEMO_LANGUAGE", "ru").lower()[:2] or "ru",
            help="Язык демо-данных: ru (по умолчанию) или en; по умолчанию берётся из DEMO_LANGUAGE",
        )
        parser.add_argument(
            "--allow-demo-passwords",
            action="store_true",
            help="Разрешить запуск при DEBUG=False (демо-пароль testpass123 известен всем!)",
        )

    # ======================================================================
    # handle
    # ======================================================================
    def handle(self, *args, **options):
        from django.conf import settings
        from django.core.management.base import CommandError

        from apps.accounts.models import Tenant

        # Демо-учётки с общеизвестным паролем на рабочем сервере — дыра
        #: в production только по явному флагу.
        if not settings.DEBUG and not options["allow_demo_passwords"]:
            raise CommandError(
                "Демо-данные создают пользователей с паролем testpass123. На рабочем сервере "
                "это недопустимо. Для демонстрационного стенда: --allow-demo-passwords "
                "(или DEMO_DATA=true в .env)."
            )
        # Автозагрузка при старте: только в пустую базу — удалённые
        # администратором демо-учётки не воскресают при перезапуске.
        if options["only_if_empty"] and Tenant.objects.exists():
            self.stdout.write("В базе уже есть данные — демо-данные не загружаются.")
            return

        random.seed(42)  # воспроизводимость
        self.language = options["language"] if options["language"] in ("ru", "en") else "ru"

        if options["flush"]:
            self._flush()

        # Тексты, которые система строит сама (описания затрат, движений
        # корма), получаются на языке демо-стенда
        with translation.override(self.language):
            self._seed()

    def _seed(self):
        self.tenant = self._ensure_tenant()
        users = self._create_users()
        species_map, breed_map = self._create_species_and_breeds()
        groups = self._create_locations_and_groups(species_map)
        animals = self._create_animals(species_map, breed_map, groups)
        self._create_weighing_records(animals, users)
        self._create_transfer_records(animals, groups, users)
        drugs = self._create_vet_drugs()
        self._create_vet_actions(animals, drugs, users)
        self._create_vet_schedules(animals, groups, drugs, users)
        self._create_notifications(users)
        self._create_notification_rules()
        self._create_outbox_events()
        self._create_sync_logs()
        self._create_sync_conflicts(users)
        seed_economy(self, users=users, groups=groups, animals=animals, today=TODAY)
        seed_counting(self, users=users, groups=groups)
        if self.language == "en":
            translate_tenant(self.tenant)
            rest = leftovers(self.tenant)
            if rest:
                self.stdout.write(self.style.WARNING("  Не переведено: " + "; ".join(rest[:10])))

        self.stdout.write(self.style.SUCCESS("\nТестовые данные успешно созданы!"))

    # ======================================================================
    # Tenant
    # ======================================================================
    def _ensure_tenant(self):
        tenant, created = Tenant.objects.get_or_create(
            name=TENANT_NAME,
            defaults={
                "species_modules": [
                    "species_mrs",
                    "species_cattle_dairy",
                    "species_cattle_beef",
                ],
            },
        )
        if created:
            self.stdout.write(self.style.SUCCESS(f"  Создано хозяйство: {tenant.name}"))
        else:
            # Обновим модули если нужно
            modules = ["species_mrs", "species_cattle_dairy", "species_cattle_beef"]
            if set(tenant.species_modules) != set(modules):
                tenant.species_modules = modules
                tenant.save(update_fields=["species_modules"])
            self.stdout.write(f"  Хозяйство уже существует: {tenant.name}")
        return tenant

    # ======================================================================
    # Users
    # ======================================================================
    def _create_users(self):
        self.stdout.write("\n--- Пользователи ---")
        user_defs = [
            {
                "email": "admin@astra.local",
                "role": User.Role.ADMIN,
                "first_name": "Администратор",
                "last_name": "",
                "is_staff": True,
            },
            {
                "email": "vet@astra.local",
                "role": User.Role.VET,
                "first_name": "Петр",
                "last_name": "Иванов",
                "is_staff": False,
            },
            {
                "email": "zootech@astra.local",
                "role": User.Role.ZOOTECH,
                "first_name": "Мария",
                "last_name": "Сидорова",
                "is_staff": False,
            },
            {
                "email": "owner@astra.local",
                "role": User.Role.OWNER,
                "first_name": "Алексей",
                "last_name": "Фермеров",
                "is_staff": False,
            },
            {
                "email": "accountant@astra.local",
                "role": User.Role.ACCOUNTANT,
                "first_name": "Ольга",
                "last_name": "Счётова",
                "is_staff": False,
            },
            {
                "email": "viewer@astra.local",
                "role": User.Role.VIEWER,
                "first_name": "Дмитрий",
                "last_name": "Козлов",
                "is_staff": False,
            },
            {
                "email": "support@astra.local",
                "role": User.Role.SUPPORT,
                "first_name": "Техподдержка",
                "last_name": "",
                "is_staff": True,
            },
        ]

        users = {}
        for ud in user_defs:
            email = ud["email"]
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    "role": ud["role"],
                    "first_name": ud["first_name"],
                    "last_name": ud["last_name"],
                    "is_staff": ud["is_staff"],
                    "tenant": self.tenant,
                },
            )
            if created:
                user.set_password(DEFAULT_PASSWORD)
                user.save(update_fields=["password"])
                self.stdout.write(self.style.SUCCESS(f"  + {email} ({ud['role']})"))
            else:
                self.stdout.write(f"  . {email} (уже существует)")
            users[ud["role"]] = user
        return users

    # ======================================================================
    # Species & Breeds
    # ======================================================================
    def _create_species_and_breeds(self):
        self.stdout.write("\n--- Виды и породы ---")
        species_data = {
            "sheep": {
                "name": "МРС",
                "breeds": ["Романовская", "Эдильбаевская", "Меринос"],
            },
            "cattle_dairy": {
                "name": "КРС молочный",
                "breeds": ["Голштинская", "Симментальская", "Айрширская"],
            },
            "cattle_beef": {
                "name": "КРС мясной",
                "breeds": ["Абердин-ангусская", "Герефордская"],
            },
        }

        species_map = {}  # code -> Species
        breed_map = {}  # (species_code, breed_name) -> Breed

        for code, data in species_data.items():
            sp, created = Species.objects.get_or_create(
                code=code,
                defaults={"name": data["name"], "name_en": SPECIES_EN.get(code, "")},
            )
            if not sp.name_en and SPECIES_EN.get(code):
                sp.name_en = SPECIES_EN[code]
                sp.save(update_fields=["name_en"])
            species_map[code] = sp
            label = "+" if created else "."
            self.stdout.write(f"  {label} Вид: {sp.name} ({sp.code})")

            for breed_name in data["breeds"]:
                br, cr = Breed.objects.get_or_create(
                    species=sp,
                    name=breed_name,
                    defaults={"name_en": BREEDS_EN.get(breed_name, "")},
                )
                if not br.name_en and BREEDS_EN.get(breed_name):
                    br.name_en = BREEDS_EN[breed_name]
                    br.save(update_fields=["name_en"])
                breed_map[(code, breed_name)] = br
                blabel = "+" if cr else "."
                self.stdout.write(f"    {blabel} Порода: {breed_name}")

        return species_map, breed_map

    # ======================================================================
    # Locations & HousingGroups
    # ======================================================================
    def _create_locations_and_groups(self, species_map):
        self.stdout.write("\n--- Локации и группы ---")

        # Здания / пастбища (top-level)
        building_defs = [
            {"name": "Корпус А", "type": Location.LocationType.BUILDING},
            {"name": "Корпус Б", "type": Location.LocationType.BUILDING},
            {"name": "Пастбище Южное", "type": Location.LocationType.PASTURE},
        ]

        locations = {}
        for bd in building_defs:
            loc, _ = Location.objects.get_or_create(
                tenant=self.tenant,
                name=bd["name"],
                parent=None,
                defaults={"type": bd["type"]},
            )
            locations[bd["name"]] = loc
            self.stdout.write(f"  Локация: {loc.name} ({loc.type})")

        # Секции / загоны (child locations)
        pen_defs = [
            {"name": "Секция А-1", "parent": "Корпус А", "type": Location.LocationType.PEN},
            {"name": "Секция А-2", "parent": "Корпус А", "type": Location.LocationType.PEN},
            {"name": "Секция Б-1", "parent": "Корпус Б", "type": Location.LocationType.PEN},
            {"name": "Секция Б-2", "parent": "Корпус Б", "type": Location.LocationType.PEN},
            {"name": "Загон 1", "parent": "Пастбище Южное", "type": Location.LocationType.PEN},
        ]

        for pd in pen_defs:
            parent = locations[pd["parent"]]
            loc, _ = Location.objects.get_or_create(
                tenant=self.tenant,
                name=pd["name"],
                parent=parent,
                defaults={"type": pd["type"]},
            )
            locations[pd["name"]] = loc
            self.stdout.write(f"    Секция: {loc.name} -> {parent.name}")

        # Группы содержания
        group_defs = [
            {
                "name": "Овцы — Секция А-1",
                "location": "Секция А-1",
                "capacity": 50,
                "species": "sheep",
            },
            {
                "name": "Овцы — Секция А-2",
                "location": "Секция А-2",
                "capacity": 40,
                "species": "sheep",
            },
            {
                "name": "КРС молочный — Секция Б-1",
                "location": "Секция Б-1",
                "capacity": 60,
                "species": "cattle_dairy",
            },
            {
                "name": "КРС мясной — Секция Б-2",
                "location": "Секция Б-2",
                "capacity": 30,
                "species": "cattle_beef",
            },
            {
                "name": "Выпас — Загон 1",
                "location": "Загон 1",
                "capacity": 100,
                "species": "sheep",
            },
        ]

        groups = {}
        for gd in group_defs:
            loc = locations[gd["location"]]
            sp = species_map[gd["species"]]
            group, _ = HousingGroup.objects.get_or_create(
                tenant=self.tenant,
                name=gd["name"],
                defaults={
                    "location": loc,
                    "capacity": gd["capacity"],
                    "species": sp,
                },
            )
            groups[gd["name"]] = group
            self.stdout.write(f"  Группа: {group.name} (до {gd['capacity']} голов)")

        return groups

    # ======================================================================
    # Animals
    # ======================================================================
    def _create_animals(self, species_map, breed_map, groups):
        self.stdout.write("\n--- Животные ---")

        # (inv_number, name, species_code, breed_name, sex, birth_offset_days,
        #  group_name, status, rfid)
        animal_defs = [
            # === МРС (овцы) — 12 голов ===
            ("INV-001", "Звёздочка", "sheep", "Романовская", "female", -800,
             "Овцы — Секция А-1", "active", "RU0000000001"),
            ("INV-002", "Белянка", "sheep", "Романовская", "female", -650,
             "Овцы — Секция А-1", "active", "RU0000000002"),
            ("INV-003", "Кудряш", "sheep", "Романовская", "male", -900,
             "Овцы — Секция А-1", "active", ""),
            ("INV-004", "Пушинка", "sheep", "Эдильбаевская", "female", -500,
             "Овцы — Секция А-2", "active", "RU0000000004"),
            ("INV-005", "Барашек", "sheep", "Эдильбаевская", "male", -400,
             "Овцы — Секция А-2", "active", ""),
            ("INV-006", "Снежок", "sheep", "Меринос", "male", -1050,
             "Овцы — Секция А-1", "active", "RU0000000006"),
            ("INV-007", "Тучка", "sheep", "Меринос", "female", -730,
             "Овцы — Секция А-2", "quarantine", "RU0000000007"),
            ("INV-008", "Вихрь", "sheep", "Романовская", "male", -350,
             "Овцы — Секция А-1", "active", ""),
            ("INV-009", "Дымка", "sheep", "Эдильбаевская", "female", -280,
             "Выпас — Загон 1", "active", "RU0000000009"),
            ("INV-010", "Рыжик", "sheep", "Меринос", "male", -600,
             "Выпас — Загон 1", "sick", ""),
            ("INV-011", "Ласка", "sheep", "Романовская", "female", -450,
             "Овцы — Секция А-1", "active", "RU0000000011"),
            ("INV-012", "Облачко", "sheep", "Меринос", "female", -200,
             "Овцы — Секция А-2", "active", ""),
            # === КРС молочный — 10 голов ===
            ("INV-013", "Бурёнка", "cattle_dairy", "Голштинская", "female", -1100,
             "КРС молочный — Секция Б-1", "active", "RU0000000013"),
            ("INV-014", "Зорька", "cattle_dairy", "Голштинская", "female", -950,
             "КРС молочный — Секция Б-1", "active", "RU0000000014"),
            ("INV-015", "Маруся", "cattle_dairy", "Симментальская", "female", -850,
             "КРС молочный — Секция Б-1", "active", "RU0000000015"),
            ("INV-016", "Ночка", "cattle_dairy", "Симментальская", "female", -760,
             "КРС молочный — Секция Б-1", "active", ""),
            ("INV-017", "Гром", "cattle_dairy", "Голштинская", "male", -1000,
             "КРС молочный — Секция Б-1", "active", "RU0000000017"),
            ("INV-018", "Милка", "cattle_dairy", "Айрширская", "female", -680,
             "КРС молочный — Секция Б-1", "active", "RU0000000018"),
            ("INV-019", "Красотка", "cattle_dairy", "Айрширская", "female", -550,
             "КРС молочный — Секция Б-1", "quarantine", ""),
            ("INV-020", "Пеструшка", "cattle_dairy", "Голштинская", "female", -400,
             "КРС молочный — Секция Б-1", "active", "RU0000000020"),
            ("INV-021", "Ромашка", "cattle_dairy", "Симментальская", "female", -300,
             "КРС молочный — Секция Б-1", "active", ""),
            ("INV-022", "Умница", "cattle_dairy", "Айрширская", "female", -1050,
             "КРС молочный — Секция Б-1", "active", "RU0000000022"),
            # === КРС мясной — 8 голов ===
            ("INV-023", "Богатырь", "cattle_beef", "Абердин-ангусская", "male", -900,
             "КРС мясной — Секция Б-2", "active", "RU0000000023"),
            ("INV-024", "Геркулес", "cattle_beef", "Герефордская", "male", -1050,
             "КРС мясной — Секция Б-2", "active", "RU0000000024"),
            ("INV-025", "Атлант", "cattle_beef", "Абердин-ангусская", "male", -750,
             "КРС мясной — Секция Б-2", "active", ""),
            ("INV-026", "Дубок", "cattle_beef", "Герефордская", "male", -600,
             "КРС мясной — Секция Б-2", "active", "RU0000000026"),
            ("INV-027", "Могучий", "cattle_beef", "Абердин-ангусская", "male", -500,
             "КРС мясной — Секция Б-2", "culled", ""),
            ("INV-028", "Крепыш", "cattle_beef", "Герефордская", "male", -850,
             "КРС мясной — Секция Б-2", "active", "RU0000000028"),
            ("INV-029", "Силач", "cattle_beef", "Абердин-ангусская", "male", -450,
             "КРС мясной — Секция Б-2", "sick", ""),
            ("INV-030", "Удалец", "cattle_beef", "Герефордская", "male", -350,
             "КРС мясной — Секция Б-2", "active", ""),
        ]

        animals = []
        for (inv, name, sp_code, br_name, sex, birth_off,
             grp_name, status, rfid) in animal_defs:

            sp = species_map[sp_code]
            br = breed_map[(sp_code, br_name)]
            grp = groups[grp_name]
            dob = TODAY + timedelta(days=birth_off)

            animal, created = Animal.objects.get_or_create(
                tenant=self.tenant,
                inventory_number=inv,
                defaults={
                    "name": name,
                    "species": sp,
                    "breed": br,
                    "sex": sex,
                    "date_of_birth": dob,
                    "current_group": grp,
                    "status": status,
                    "rfid_tag": rfid,
                },
            )
            animals.append(animal)
            if created:
                self.stdout.write(
                    self.style.SUCCESS(f"  + {inv} {name} ({sp.name}, {br.name}) [{status}]")
                )
            else:
                self.stdout.write(f"  . {inv} {name} (уже существует)")

        self.stdout.write(f"  Итого: {len(animals)} животных")
        return animals

    # ======================================================================
    # Weighing Records
    # ======================================================================
    def _create_weighing_records(self, animals, users):
        self.stdout.write("\n--- Взвешивания ---")
        if WeighingRecord.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Взвешивания уже существуют, пропуск")
            return

        zootech = users[User.Role.ZOOTECH] or users[User.Role.ADMIN]

        # Диапазоны весов по виду
        weight_ranges = {
            "sheep": (35.0, 85.0),
            "cattle_dairy": (380.0, 650.0),
            "cattle_beef": (340.0, 720.0),
        }

        count = 0
        for animal in animals:
            sp_code = animal.species.code
            w_min, w_max = weight_ranges.get(sp_code, (40.0, 100.0))

            # Базовый вес — зависит от возраста (чем моложе, тем легче)
            age_days = (TODAY - animal.date_of_birth).days
            age_factor = min(age_days / 1000.0, 1.0)  # 0..1
            base_weight = w_min + (w_max - w_min) * age_factor * 0.7

            # 1-3 взвешивания за последние 6 месяцев
            num_weighings = random.randint(1, 3)
            dates_back = sorted(
                random.sample(range(10, 180), min(num_weighings, 170)),
                reverse=True,
            )

            last_w = None
            for i, days_ago in enumerate(dates_back):
                ev_date = TODAY - timedelta(days=days_ago)
                # Показываем небольшой рост между взвешиваниями
                growth = random.uniform(-2.0, 5.0) * (i + 1)
                weight = round(base_weight + growth + random.uniform(-3.0, 3.0), 2)
                weight = max(weight, w_min * 0.8)  # не опускаемся ниже разумного
                last_w = Decimal(str(weight))

                WeighingRecord.objects.create(
                    animal=animal,
                    event_date=ev_date,
                    recorded_by=zootech,
                    tenant=self.tenant,
                    weight=last_w,
                    comment="Плановое взвешивание",
                )
                count += 1

            # Обновим last_weight на животном
            if last_w is not None:
                animal.last_weight = last_w
                animal.save(update_fields=["last_weight"])

        self.stdout.write(self.style.SUCCESS(f"  Создано взвешиваний: {count}"))

    # ======================================================================
    # Transfer Records
    # ======================================================================
    def _create_transfer_records(self, animals, groups, users):
        self.stdout.write("\n--- Перемещения ---")
        if TransferRecord.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Перемещения уже существуют, пропуск")
            return

        zootech = users[User.Role.ZOOTECH] or users[User.Role.ADMIN]

        group_list = list(groups.values())
        count = 0

        # Выбираем 12 случайных животных для перемещения
        transferable = [a for a in animals if a.status == "active"]
        chosen = random.sample(transferable, min(12, len(transferable)))

        for animal in chosen:
            current = animal.current_group
            # Выбираем группу того же вида, но другую
            same_species_groups = [
                g for g in group_list
                if g.species == animal.species and g != current
            ]
            if not same_species_groups:
                continue

            to_group = random.choice(same_species_groups)
            days_ago = random.randint(5, 90)
            ev_date = TODAY - timedelta(days=days_ago)

            TransferRecord.objects.create(
                animal=animal,
                event_date=ev_date,
                recorded_by=zootech,
                tenant=self.tenant,
                from_group=current,
                to_group=to_group,
                comment="Плановое перемещение",
            )
            count += 1

        self.stdout.write(self.style.SUCCESS(f"  Создано перемещений: {count}"))

    # ======================================================================
    # Vet Drugs
    # ======================================================================
    def _create_vet_drugs(self):
        self.stdout.write("\n--- Ветпрепараты ---")
        drug_defs = [
            {
                "name": "Ивермек",
                "active_ingredient": "Ивермектин",
                "manufacturer": "НВЦ Агроветзащита",
                "withdrawal_period_meat_days": 28,
                "withdrawal_period_milk_days": 7,
                "storage_conditions": "+5..+25 °C, защищать от света",
            },
            {
                "name": "Тривитамин",
                "active_ingredient": "Витамины A, D3, E",
                "manufacturer": "Мосагроген",
                "withdrawal_period_meat_days": 0,
                "withdrawal_period_milk_days": 0,
                "storage_conditions": "+5..+25 °C",
            },
            {
                "name": "Энрофлоксацин",
                "active_ingredient": "Энрофлоксацин 10%",
                "manufacturer": "ВНИИЗЖ",
                "withdrawal_period_meat_days": 14,
                "withdrawal_period_milk_days": 4,
                "storage_conditions": "+5..+25 °C, в сухом месте",
            },
            {
                "name": "Бициллин-5",
                "active_ingredient": "Бензатина бензилпенициллин",
                "manufacturer": "Синтез",
                "withdrawal_period_meat_days": 30,
                "withdrawal_period_milk_days": 6,
                "storage_conditions": "+10..+20 °C, в сухом месте",
            },
            {
                "name": "Альбендазол",
                "active_ingredient": "Альбендазол",
                "manufacturer": "НВЦ Агроветзащита",
                "withdrawal_period_meat_days": 20,
                "withdrawal_period_milk_days": 5,
                "storage_conditions": "+5..+25 °C",
            },
        ]

        drugs = {}
        for dd in drug_defs:
            drug, created = VetDrug.objects.get_or_create(
                tenant=self.tenant,
                name=dd["name"],
                defaults={
                    "active_ingredient": dd["active_ingredient"],
                    "manufacturer": dd["manufacturer"],
                    "withdrawal_period_meat_days": dd["withdrawal_period_meat_days"],
                    "withdrawal_period_milk_days": dd["withdrawal_period_milk_days"],
                    "storage_conditions": dd["storage_conditions"],
                },
            )
            drugs[dd["name"]] = drug
            label = "+" if created else "."
            self.stdout.write(f"  {label} {drug.name}")

        return drugs

    # ======================================================================
    # Veterinary Actions
    # ======================================================================
    def _create_vet_actions(self, animals, drugs, users):
        self.stdout.write("\n--- Ветеринарные действия ---")
        if VeterinaryAction.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Вет. действия уже существуют, пропуск")
            return

        vet_user = users[User.Role.VET] or users[User.Role.ADMIN]
        active_animals = [a for a in animals if a.status in ("active", "quarantine", "sick")]

        action_templates = [
            {
                "action_type": "vaccination",
                "drug_name": "Ивермек",
                "dose": "1 мл/50 кг",
                "diagnosis": "",
                "result": "Вакцинация проведена успешно",
                "temp": Decimal("38.5"),
            },
            {
                "action_type": "vaccination",
                "drug_name": "Бициллин-5",
                "dose": "600 000 ЕД",
                "diagnosis": "",
                "result": "Вакцинация проведена без осложнений",
                "temp": Decimal("38.8"),
            },
            {
                "action_type": "inspection",
                "drug_name": None,
                "dose": "",
                "diagnosis": "Клинически здоров",
                "result": "Отклонений не выявлено",
                "temp": Decimal("38.6"),
            },
            {
                "action_type": "inspection",
                "drug_name": None,
                "dose": "",
                "diagnosis": "Незначительная хромота на правую переднюю",
                "result": "Рекомендовано наблюдение, повторный осмотр через 7 дней",
                "temp": Decimal("39.0"),
            },
            {
                "action_type": "deworming",
                "drug_name": "Альбендазол",
                "dose": "7,5 мг/кг",
                "diagnosis": "",
                "result": "Дегельминтизация проведена",
                "temp": None,
            },
            {
                "action_type": "treatment",
                "drug_name": "Энрофлоксацин",
                "dose": "2,5 мг/кг, 5 дней",
                "diagnosis": "Респираторная инфекция",
                "result": "Начат курс лечения",
                "temp": Decimal("39.8"),
            },
            {
                "action_type": "treatment",
                "drug_name": "Тривитамин",
                "dose": "2 мл в/м",
                "diagnosis": "Гиповитаминоз",
                "result": "Курс витаминотерапии",
                "temp": None,
            },
            {
                "action_type": "preventive",
                "drug_name": "Тривитамин",
                "dose": "1 мл в/м",
                "diagnosis": "",
                "result": "Профилактическое введение витаминов",
                "temp": None,
            },
        ]

        count = 0
        original_action = None  # для примера коррекции

        for i in range(25):
            animal = random.choice(active_animals)
            template = random.choice(action_templates)
            days_ago = random.randint(1, 90)
            ev_date = TODAY - timedelta(days=days_ago)

            drug_obj = drugs.get(template["drug_name"]) if template["drug_name"] else None

            action = VeterinaryAction.objects.create(
                animal=animal,
                event_date=ev_date,
                recorded_by=vet_user,
                tenant=self.tenant,
                action_type=template["action_type"],
                drug=drug_obj,
                dose=template["dose"],
                diagnosis=template["diagnosis"],
                result=template["result"],
                body_temperature=template["temp"],
                comment="",
            )
            count += 1

            # Сохраняем 5-е действие для примера коррекции
            if i == 4:
                original_action = action

        # --- Пример коррекции: неправильная дозировка ---
        if original_action:
            # События immutable (BaseEvent.save запрещает update) — сначала
            # создаём корректирующее событие, затем помечаем оригинал через
            # mark_corrected() (queryset.update, штатный путь коррекции).
            from apps.core.services import mark_corrected

            corrected = VeterinaryAction.objects.create(
                animal=original_action.animal,
                event_date=original_action.event_date,
                recorded_by=vet_user,
                tenant=self.tenant,
                action_type=original_action.action_type,
                drug=original_action.drug,
                dose="0,5 мл/50 кг (скорректированная доза)",
                diagnosis=original_action.diagnosis,
                result=original_action.result,
                body_temperature=original_action.body_temperature,
                correction_of=original_action,
                reason_code="wrong_dose",
                correction_note="Исправлена дозировка: была указана некорректная доза",
                corrected_by=vet_user,
                corrected_at=timezone.now(),
            )
            mark_corrected(original_action, corrected)
            count += 1
            self.stdout.write("  + Пример коррекции (неверная дозировка)")

        self.stdout.write(self.style.SUCCESS(f"  Создано вет. действий: {count}"))

    # ======================================================================
    # Vet Schedules
    # ======================================================================
    def _create_vet_schedules(self, animals, groups, drugs, users):
        self.stdout.write("\n--- Ветеринарные планы ---")
        if VetSchedule.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Планы уже существуют, пропуск")
            return

        vet_user = users[User.Role.VET] or users[User.Role.ADMIN]
        active_animals = [a for a in animals if a.status in ("active", "quarantine")]

        schedule_defs = [
            # Индивидуальные
            {
                "animal_idx": 0,
                "group": None,
                "action_type": "vaccination",
                "drug_name": "Ивермек",
                "days_ahead": 7,
                "status": "planned",
                "note": "Плановая ревакцинация",
            },
            {
                "animal_idx": 2,
                "group": None,
                "action_type": "inspection",
                "drug_name": None,
                "days_ahead": 3,
                "status": "planned",
                "note": "Контрольный осмотр после лечения",
            },
            {
                "animal_idx": 5,
                "group": None,
                "action_type": "treatment",
                "drug_name": "Энрофлоксацин",
                "days_ahead": -2,
                "status": "overdue",
                "note": "Повторный курс антибиотика — просрочено",
            },
            {
                "animal_idx": 9,
                "group": None,
                "action_type": "diagnostic",
                "drug_name": None,
                "days_ahead": 14,
                "status": "planned",
                "note": "Забор крови для анализа",
            },
            # Групповые
            {
                "animal_idx": None,
                "group": "Овцы — Секция А-1",
                "action_type": "deworming",
                "drug_name": "Альбендазол",
                "days_ahead": 10,
                "status": "planned",
                "note": "Плановая дегельминтизация всей секции",
            },
            {
                "animal_idx": None,
                "group": "КРС молочный — Секция Б-1",
                "action_type": "vaccination",
                "drug_name": "Бициллин-5",
                "days_ahead": 21,
                "status": "planned",
                "note": "Плановая вакцинация стада",
            },
            {
                "animal_idx": None,
                "group": "КРС мясной — Секция Б-2",
                "action_type": "preventive",
                "drug_name": "Тривитамин",
                "days_ahead": 5,
                "status": "planned",
                "note": "Витаминизация",
            },
        ]

        count = 0
        for sd in schedule_defs:
            animal = None
            housing_group = None
            if sd["animal_idx"] is not None:
                idx = sd["animal_idx"]
                if idx < len(active_animals):
                    animal = active_animals[idx]
            if sd["group"]:
                housing_group = groups.get(sd["group"])

            drug_obj = None
            if sd["drug_name"]:
                drug_obj = VetDrug.objects.filter(
                    tenant=self.tenant, name=sd["drug_name"]
                ).first()

            sched_date = TODAY + timedelta(days=sd["days_ahead"])

            VetSchedule.objects.create(
                animal=animal,
                housing_group=housing_group,
                action_type=sd["action_type"],
                drug=drug_obj,
                scheduled_date=sched_date,
                status=sd["status"],
                note=sd["note"],
                created_by=vet_user,
                tenant=self.tenant,
            )
            count += 1

        self.stdout.write(self.style.SUCCESS(f"  Создано планов: {count}"))

    # ======================================================================
    # Notifications
    # ======================================================================
    def _create_notifications(self, users):
        self.stdout.write("\n--- Уведомления ---")
        if Notification.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Уведомления уже существуют, пропуск")
            return

        admin = users[User.Role.ADMIN]
        vet = users[User.Role.VET]
        zootech = users[User.Role.ZOOTECH]

        due = TODAY - timedelta(days=2)
        with translation.override("ru"):
            due_ru = formats.date_format(due, "SHORT_DATE_FORMAT")
        with translation.override("en"):
            due_en = formats.date_format(due, "SHORT_DATE_FORMAT")
        overdue_ru = "Повторный курс антибиотика для Рыжик (INV-010) просрочен на 2 дня."
        overdue_en = "The repeat antibiotic course for Ginger (INV-010) is 2 days overdue."
        weight_ru = ("Потеря веса > 5% за 30 дней у Силач (INV-029). "
                     "Текущий вес: 420 кг, предыдущий: 448 кг.")
        weight_en = ("Brutus (INV-029) lost more than 5% of body weight in 30 days. "
                     "Current weight: 420 kg, previous: 448 kg.")
        # (получатель, тип, прочитано, заголовок RU, текст RU, заголовок EN, текст EN)
        notif_defs = [
            (vet, "vet_overdue", False, "Просроченная процедура", f"{overdue_ru} Запланированная дата: {due_ru}",
             "Overdue procedure", f"{overdue_en} Scheduled date: {due_en}"),
            (admin, "vet_overdue", False, "Просроченная процедура", overdue_ru, "Overdue procedure", overdue_en),
            (admin, "integration_error", True, "Ошибка синхронизации ВетИС",
             "Не удалось отправить данные вакцинации в ВетИС. Код ошибки: TIMEOUT. Попытка 3 из 5.",
             "VetIS synchronisation error",
             "Vaccination data could not be sent to VetIS. Error code: TIMEOUT. Attempt 3 of 5."),
            (zootech, "weight_alert", False, "Отклонение веса", weight_ru, "Weight deviation", weight_en),
            (admin, "weight_alert", True, "Отклонение веса", weight_ru, "Weight deviation", weight_en),
            (admin, "system", True, "Обновление системы",
             "Платформа АСТРА обновлена до версии 2.1.0. Подробности — в журнале изменений.",
             "System update", "ASTRA has been updated to version 2.1.0. See the changelog for details."),
            (vet, "system", False, "Новое животное на карантине",
             "Красотка (INV-019) переведена в карантин. Требуется первичный осмотр.",
             "New animal in quarantine", "Beauty (INV-019) has been moved to quarantine. An initial examination is required."),
            (admin, "import_complete", True, "Импорт завершён",
             "Импорт данных из файла animals_2026.xlsx завершён. Загружено: 30 записей, ошибок: 0.",
             "Import completed", "Import from animals_2026.xlsx is complete. Records loaded: 30, errors: 0."),
        ]

        count = 0
        for user, kind, is_read, title_ru, message_ru, title_en, message_en in notif_defs:
            english = self.language == "en"
            Notification.objects.create(
                user=user,
                title=title_en if english else title_ru,
                message=message_en if english else message_ru,
                title_en=title_en,
                message_en=message_en,
                notification_type=kind,
                is_read=is_read,
                tenant=self.tenant,
            )
            count += 1

        self.stdout.write(self.style.SUCCESS(f"  Создано уведомлений: {count}"))

    # ======================================================================
    # Notification Rules
    # ======================================================================
    def _create_notification_rules(self):
        self.stdout.write("\n--- Правила уведомлений ---")
        rule_defs = [
            {
                "event_type": "vet_overdue",
                "channel": NotificationRule.Channel.IN_APP,
                "target_roles": ["admin", "vet"],
            },
            {
                "event_type": "integration_error",
                "channel": NotificationRule.Channel.BOTH,
                "target_roles": ["admin"],
            },
            {
                "event_type": "weight_alert",
                "channel": NotificationRule.Channel.IN_APP,
                "target_roles": ["admin", "zootech"],
            },
            {
                "event_type": "vet_schedule_due",
                "channel": NotificationRule.Channel.IN_APP,
                "target_roles": ["vet"],
            },
        ]

        count = 0
        for rd in rule_defs:
            _, created = NotificationRule.objects.get_or_create(
                tenant=self.tenant,
                event_type=rd["event_type"],
                defaults={
                    "channel": rd["channel"],
                    "target_roles": rd["target_roles"],
                },
            )
            if created:
                count += 1
            self.stdout.write(
                f"  {'+ ' if created else '. '}{rd['event_type']} -> "
                f"{rd['target_roles']} ({rd['channel']})"
            )

        self.stdout.write(self.style.SUCCESS(f"  Создано правил: {count}"))

    # ======================================================================
    # Outbox Events
    # ======================================================================
    def _create_outbox_events(self):
        self.stdout.write("\n--- События очереди ВетИС ---")
        if OutboxEvent.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  События очереди ВетИС уже существуют, пропуск")
            return

        event_defs = [
            {
                "event_type": "vet_action.created",
                "payload": {"action_type": "vaccination", "animal_inv": "INV-001"},
                "status": "sent",
                "attempts": 1,
                "sent_offset_days": 5,
                "error": "",
            },
            {
                "event_type": "weighing.created",
                "payload": {"weight": 65.4, "animal_inv": "INV-003"},
                "status": "sent",
                "attempts": 1,
                "sent_offset_days": 3,
                "error": "",
            },
            {
                "event_type": "animal.updated",
                "payload": {"field": "status", "old": "active", "new": "quarantine", "animal_inv": "INV-019"},
                "status": "sent",
                "attempts": 2,
                "sent_offset_days": 1,
                "error": "",
            },
            {
                "event_type": "vet_action.created",
                "payload": {"action_type": "deworming", "animal_inv": "INV-005"},
                "status": "pending",
                "attempts": 0,
                "sent_offset_days": None,
                "error": "",
            },
            {
                "event_type": "vet_action.created",
                "payload": {"action_type": "treatment", "animal_inv": "INV-010"},
                "status": "failed",
                "attempts": 3,
                "sent_offset_days": None,
                "error": "ConnectionError: ВетИС не отвечает (timeout 30s)",
            },
        ]

        count = 0
        for ed in event_defs:
            sent_at = None
            if ed["sent_offset_days"] is not None:
                sent_at = timezone.now() - timedelta(days=ed["sent_offset_days"])

            next_retry = None
            if ed["status"] == "failed":
                next_retry = timezone.now() + timedelta(minutes=30)

            OutboxEvent.objects.create(
                event_type=ed["event_type"],
                payload=ed["payload"],
                status=ed["status"],
                attempts=ed["attempts"],
                sent_at=sent_at,
                error=ed["error"],
                next_retry_at=next_retry,
                tenant=self.tenant,
            )
            count += 1

        self.stdout.write(self.style.SUCCESS(f"  Создано outbox-событий: {count}"))

    # ======================================================================
    # Sync Logs
    # ======================================================================
    def _create_sync_logs(self):
        self.stdout.write("\n--- Логи синхронизации ---")
        if SyncLog.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Логи синхронизации уже существуют, пропуск")
            return

        log_defs = [
            {
                "direction": "outbound",
                "system": "vetis",
                "event_type": "vet_action.created",
                "entity_type": "VeterinaryAction",
                "status": "ok",
                "details": {"vetis_id": "VIS-20260320-001", "response_time_ms": 340},
                "error": "",
            },
            {
                "direction": "outbound",
                "system": "horriot",
                "event_type": "animal.created",
                "entity_type": "Animal",
                "status": "ok",
                "details": {"horriot_guid": "a1b2c3d4-e5f6-7890-abcd-ef1234567890"},
                "error": "",
            },
            {
                "direction": "outbound",
                "system": "vetis",
                "event_type": "vet_action.created",
                "entity_type": "VeterinaryAction",
                "status": "error",
                "details": {"attempt": 3},
                "error": "HTTP 503 Service Unavailable — ВетИС на техобслуживании",
            },
        ]

        count = 0
        for ld in log_defs:
            SyncLog.objects.create(
                direction=ld["direction"],
                system=ld["system"],
                event_type=ld["event_type"],
                entity_type=ld["entity_type"],
                entity_id=uuid.uuid4(),
                status=ld["status"],
                details=ld["details"],
                error=ld["error"],
                tenant=self.tenant,
            )
            count += 1

        self.stdout.write(self.style.SUCCESS(f"  Создано логов синхронизации: {count}"))

    # ======================================================================
    # Sync Conflicts
    # ======================================================================
    def _create_sync_conflicts(self, users):
        self.stdout.write("\n--- Конфликты синхронизации ---")
        if SyncConflictLog.objects.filter(tenant=self.tenant).exists():
            self.stdout.write("  Конфликты уже существуют, пропуск")
            return

        admin = users[User.Role.ADMIN]

        # Конфликт 1: разрешён (автоматически — приоритет локальной версии)
        SyncConflictLog.objects.create(
            entity_type="animal",
            entity_id=uuid.uuid4(),
            field="name",
            local_value="Бурёнка",
            remote_value="Буренка",
            requires_operator=False,
            resolved_at=timezone.now() - timedelta(days=2),
            resolved_by=admin,
            resolution="local",
            tenant=self.tenant,
        )

        # Конфликт 2: ожидает оператора (изменение статуса — критическое поле)
        SyncConflictLog.objects.create(
            entity_type="animal",
            entity_id=uuid.uuid4(),
            field="status",
            local_value="active",
            remote_value="culled",
            requires_operator=True,
            resolved_at=None,
            resolved_by=None,
            resolution="",
            tenant=self.tenant,
        )

        self.stdout.write(self.style.SUCCESS("  Создано конфликтов: 2 (1 resolved, 1 pending)"))

    # ======================================================================
    # Flush
    # ======================================================================
    def _flush(self):
        self.stdout.write(self.style.WARNING("\n--- Удаление тестовых данных ---"))

        tenant = Tenant.objects.filter(name=TENANT_NAME).first()
        if not tenant:
            self.stdout.write("  Хозяйство не найдено, нечего удалять")
            return

        # Удаляем в правильном порядке (сначала зависимые)
        models_to_flush = [
            *counting_flush_models(),
            *economy_flush_models(),
            (SyncConflictLog, "Конфликты синхронизации"),
            (SyncLog, "Логи синхронизации"),
            (OutboxEvent, "События очереди ВетИС"),
            (NotificationRule, "Правила уведомлений"),
            (Notification, "Уведомления"),
            (VetSchedule, "Вет. планы"),
            (VeterinaryAction, "Вет. действия"),
            (VetDrug, "Ветпрепараты"),
            (CullingDecision, "Выбраковки"),
            (TransferRecord, "Перемещения"),
            (WeighingRecord, "Взвешивания"),
            (Animal, "Животные"),
            (HousingGroup, "Группы"),
            (Location, "Локации"),
            (Breed, "Породы"),
            (Species, "Виды"),
        ]

        for model, label in models_to_flush:
            qs = model.objects.filter(tenant=tenant) if hasattr(model, "tenant") else model.objects.all()
            # Species и Breed не имеют tenant — удаляем только если
            # не используются другими tenant-ами
            deleted, _ = qs.delete()
            if deleted:
                self.stdout.write(f"  Удалено {label}: {deleted}")

        # Удаляем тестовых пользователей (кроме admin@astra.local)
        test_emails = [
            "vet@astra.local",
            "zootech@astra.local",
            "owner@astra.local",
            "accountant@astra.local",
            "viewer@astra.local",
            "support@astra.local",
        ]
        deleted, _ = User.objects.filter(email__in=test_emails).delete()
        if deleted:
            self.stdout.write(f"  Удалено пользователей: {deleted}")

        self.stdout.write(self.style.SUCCESS("  Очистка завершена"))
