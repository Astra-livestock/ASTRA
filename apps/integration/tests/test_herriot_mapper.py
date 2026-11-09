"""
Тесты Herriot mapper-слоя (H-1/H-2/C-5).

Проверяем:
- ORM → Pydantic-payload (Animal, Identifier, Weighing, Transfer, Culling, VetAction)
- Pydantic-валидация ловит сломанные данные ДО постановки в Outbox
- extra="forbid": запрещены неизвестные поля
- field-validator-ы: даты, decimals, regex
"""
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError as PydanticValidationError

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.core.models import AnimalIdentifier
from apps.core.tests.factories import (
    AnimalFactory,
    BreedFactory,
    HousingGroupFactory,
    LocationFactory,
    SpeciesFactory,
)
from apps.events.models import CullingDecision, TransferRecord, WeighingRecord
from apps.integration.mappers.herriot import (
    HerriotAnimalPayload,
    HerriotCullingPayload,
    HerriotIdentifierPayload,
    HerriotTransferPayload,
    HerriotVetEventPayload,
    HerriotWeighingPayload,
    map_animal_to_herriot,
    map_culling_to_herriot,
    map_identifier_to_herriot,
    map_transfer_to_herriot,
    map_vet_action_to_herriot,
    map_weighing_to_herriot,
)
from apps.veterinary.models import VetDrug, VeterinaryAction


# ----------------------------------------------------------------------
# Pydantic schema unit-tests (без БД)
# ----------------------------------------------------------------------


class TestHerriotAnimalPayloadSchema:
    """HerriotAnimalPayload — pure Pydantic, без DB."""

    def _valid_kwargs(self):
        return {
            "animal_id": "uuid-1",
            "inventory_number": "INV-001",
            "species_code": "sheep",
            "sex": "female",
            "date_of_birth": "2024-01-15",
        }

    def test_valid_minimal(self):
        payload = HerriotAnimalPayload(**self._valid_kwargs())
        assert payload.inventory_number == "INV-001"
        assert payload.breed_code is None
        assert payload.mother_uin is None

    def test_valid_full(self):
        payload = HerriotAnimalPayload(
            **self._valid_kwargs(),
            breed_code="Романовская",
            name="Бурёнка",
            mother_uin="uuid-mother",
            father_uin="uuid-father",
        )
        assert payload.name == "Бурёнка"
        assert payload.mother_uin == "uuid-mother"

    def test_extra_fields_forbidden(self):
        """extra='forbid' — никаких unknown ключей."""
        with pytest.raises(PydanticValidationError):
            HerriotAnimalPayload(
                **self._valid_kwargs(),
                hacker_field="rm -rf /",
            )

    def test_invalid_sex_pattern(self):
        with pytest.raises(PydanticValidationError):
            HerriotAnimalPayload(
                **{**self._valid_kwargs(), "sex": "alien"},
            )

    def test_missing_required_field(self):
        kwargs = self._valid_kwargs()
        del kwargs["inventory_number"]
        with pytest.raises(PydanticValidationError):
            HerriotAnimalPayload(**kwargs)

    def test_inventory_number_min_length(self):
        with pytest.raises(PydanticValidationError):
            HerriotAnimalPayload(
                **{**self._valid_kwargs(), "inventory_number": ""},
            )

    def test_date_of_birth_coerce_from_date_object(self):
        payload = HerriotAnimalPayload(
            **{**self._valid_kwargs(), "date_of_birth": date(2024, 5, 20)},
        )
        assert payload.date_of_birth == "2024-05-20"

    def test_serialization_to_json(self):
        payload = HerriotAnimalPayload(**self._valid_kwargs())
        data = payload.model_dump()
        assert data["sex"] == "female"
        assert data["date_of_birth"] == "2024-01-15"


class TestHerriotWeighingPayloadSchema:
    def test_weight_decimal_to_string(self):
        payload = HerriotWeighingPayload(
            event_id="ev-1",
            animal_id="an-1",
            animal_inv="INV-001",
            weight_kg=Decimal("45.50"),
            event_date="2025-03-15",
        )
        assert payload.weight_kg == "45.50"
        assert isinstance(payload.weight_kg, str)

    def test_weight_none_raises(self):
        with pytest.raises(PydanticValidationError):
            HerriotWeighingPayload(
                event_id="ev-1",
                animal_id="an-1",
                animal_inv="INV-001",
                weight_kg=None,
                event_date="2025-03-15",
            )

    def test_event_date_from_date_object(self):
        payload = HerriotWeighingPayload(
            event_id="ev-1",
            animal_id="an-1",
            animal_inv="INV-001",
            weight_kg="55.0",
            event_date=date(2025, 4, 1),
        )
        assert payload.event_date == "2025-04-01"

    def test_extra_fields_forbidden(self):
        with pytest.raises(PydanticValidationError):
            HerriotWeighingPayload(
                event_id="ev-1",
                animal_id="an-1",
                animal_inv="INV-001",
                weight_kg="50",
                event_date="2025-03-15",
                injection="DROP TABLE animals;",
            )


class TestHerriotIdentifierPayloadSchema:
    def test_valid(self):
        payload = HerriotIdentifierPayload(
            identifier_id="id-1",
            animal_id="an-1",
            identifier_type="rfid",
            value="RU-RFID-0001",
            applied_at="2025-01-15",
        )
        assert payload.value == "RU-RFID-0001"
        assert payload.location_on_body is None

    def test_value_min_length(self):
        with pytest.raises(PydanticValidationError):
            HerriotIdentifierPayload(
                identifier_id="id-1",
                animal_id="an-1",
                identifier_type="rfid",
                value="",
                applied_at="2025-01-15",
            )

    def test_value_max_length(self):
        with pytest.raises(PydanticValidationError):
            HerriotIdentifierPayload(
                identifier_id="id-1",
                animal_id="an-1",
                identifier_type="rfid",
                value="x" * 101,
                applied_at="2025-01-15",
            )

    def test_applied_at_coerce(self):
        payload = HerriotIdentifierPayload(
            identifier_id="id-1",
            animal_id="an-1",
            identifier_type="ear_tag",
            value="TAG-001",
            applied_at=date(2025, 6, 1),
        )
        assert payload.applied_at == "2025-06-01"


class TestHerriotTransferPayloadSchema:
    def test_to_group_required(self):
        with pytest.raises(PydanticValidationError):
            HerriotTransferPayload(
                event_id="ev-1",
                animal_id="an-1",
                animal_inv="INV-001",
                event_date="2025-03-15",
            )

    def test_from_group_optional(self):
        payload = HerriotTransferPayload(
            event_id="ev-1",
            animal_id="an-1",
            animal_inv="INV-001",
            to_group_id="grp-2",
            event_date="2025-03-15",
        )
        assert payload.from_group_id is None


class TestHerriotCullingPayloadSchema:
    def test_reason_required(self):
        with pytest.raises(PydanticValidationError):
            HerriotCullingPayload(
                event_id="ev-1",
                animal_id="an-1",
                animal_inv="INV-001",
                event_date="2025-03-15",
            )

    def test_reason_max_length(self):
        with pytest.raises(PydanticValidationError):
            HerriotCullingPayload(
                event_id="ev-1",
                animal_id="an-1",
                animal_inv="INV-001",
                reason="x" * 65,
                event_date="2025-03-15",
            )


class TestHerriotVetEventPayloadSchema:
    def test_valid_with_drug(self):
        payload = HerriotVetEventPayload(
            event_id="ev-1",
            animal_id="an-1",
            animal_inv="INV-001",
            action_type="vaccination",
            drug_id="drug-1",
            dose="2 мл",
            event_date="2025-03-15",
        )
        assert payload.dose == "2 мл"

    def test_drug_optional(self):
        payload = HerriotVetEventPayload(
            event_id="ev-1",
            animal_id="an-1",
            animal_inv="INV-001",
            action_type="inspection",
            event_date="2025-03-15",
        )
        assert payload.drug_id is None
        assert payload.dose is None


# ----------------------------------------------------------------------
# Mapper-функции с реальными ORM-объектами
# ----------------------------------------------------------------------


@pytest.mark.django_db
class TestMapAnimalToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory(name="Овцы", code="sheep")
        self.breed = BreedFactory(name="Романовская", species=self.species)

    def test_map_minimal_animal(self):
        # Animal.breed — NOT NULL в БД. Чтобы проверить ветку "breed отсутствует",
        # строим in-memory инстанс через .build() (без Animal.save()),
        # иначе INSERT упадёт на NotNullViolation.
        animal = AnimalFactory.build(
            tenant=self.tenant,
            species=self.species,
            breed=None,
            name="",
            inventory_number="INV-100",
            sex="female",
            date_of_birth=date(2024, 3, 10),
        )
        payload = map_animal_to_herriot(animal)
        assert isinstance(payload, HerriotAnimalPayload)
        assert payload.animal_id == str(animal.id)
        assert payload.inventory_number == "INV-100"
        assert payload.species_code == "sheep"
        assert payload.breed_code is None
        assert payload.name is None
        assert payload.date_of_birth == "2024-03-10"

    def test_map_full_animal_with_breed_and_name(self):
        animal = AnimalFactory(
            tenant=self.tenant,
            species=self.species,
            breed=self.breed,
            name="Бурёнка",
            inventory_number="INV-101",
            sex="female",
            date_of_birth=date(2024, 1, 1),
        )
        payload = map_animal_to_herriot(animal)
        assert payload.breed_code == "Романовская"
        assert payload.name == "Бурёнка"
        assert payload.sex == "female"

    def test_map_animal_invalid_sex_raises(self):
        """Если в БД появится sex='unknown' — Pydantic упадёт."""
        animal = AnimalFactory.build(
            tenant=self.tenant, species=self.species, breed=None,
        )
        animal.sex = "unknown"  # обходим choices
        with pytest.raises(PydanticValidationError):
            map_animal_to_herriot(animal)


@pytest.mark.django_db
class TestMapIdentifierToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.animal = AnimalFactory(tenant=self.tenant, species=self.species)

    def test_map_rfid_identifier(self):
        ident = AnimalIdentifier.objects.create(
            animal=self.animal,
            identifier_type="rfid",
            value="RU-RFID-0001",
            applied_at=date(2025, 2, 1),
            tenant=self.tenant,
        )
        payload = map_identifier_to_herriot(ident)
        assert isinstance(payload, HerriotIdentifierPayload)
        assert payload.identifier_id == str(ident.id)
        assert payload.animal_id == str(self.animal.id)
        assert payload.identifier_type == "rfid"
        assert payload.value == "RU-RFID-0001"
        assert payload.applied_at == "2025-02-01"
        assert payload.location_on_body is None

    def test_map_with_location_on_body(self):
        ident = AnimalIdentifier.objects.create(
            animal=self.animal,
            identifier_type="ear_tag",
            value="TAG-555",
            applied_at=date(2025, 3, 1),
            location_on_body="left ear",
            tenant=self.tenant,
        )
        payload = map_identifier_to_herriot(ident)
        assert payload.location_on_body == "left ear"


@pytest.mark.django_db
class TestMapWeighingToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.user = UserFactory(role="vet", tenant=self.tenant)
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species,
            inventory_number="INV-W1",
        )

    def test_map_weighing_decimal_preserved(self):
        weighing = WeighingRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 4, 1),
            weight=Decimal("48.75"),
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_weighing_to_herriot(weighing)
        assert isinstance(payload, HerriotWeighingPayload)
        assert payload.event_id == str(weighing.id)
        assert payload.animal_inv == "INV-W1"
        assert payload.weight_kg == "48.75"
        assert payload.event_date == "2025-04-01"


@pytest.mark.django_db
class TestMapTransferToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.user = UserFactory(role="zootech", tenant=self.tenant)
        self.location = LocationFactory(tenant=self.tenant)
        self.group_a = HousingGroupFactory(
            location=self.location, species=self.species,
        )
        self.group_b = HousingGroupFactory(
            location=self.location, species=self.species,
        )
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species,
            inventory_number="INV-T1", current_group=self.group_a,
        )

    def test_map_transfer_with_from_group(self):
        transfer = TransferRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 5, 1),
            from_group=self.group_a,
            to_group=self.group_b,
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_transfer_to_herriot(transfer)
        assert isinstance(payload, HerriotTransferPayload)
        assert payload.from_group_id == str(self.group_a.id)
        assert payload.to_group_id == str(self.group_b.id)
        assert payload.animal_inv == "INV-T1"
        assert payload.event_date == "2025-05-01"

    def test_map_transfer_without_from_group(self):
        transfer = TransferRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 5, 2),
            to_group=self.group_b,
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_transfer_to_herriot(transfer)
        assert payload.from_group_id is None
        assert payload.to_group_id == str(self.group_b.id)


@pytest.mark.django_db
class TestMapCullingToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.user = UserFactory(role="admin", tenant=self.tenant)
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species,
            inventory_number="INV-C1",
        )

    def test_map_culling(self):
        culling = CullingDecision.objects.create(
            animal=self.animal,
            event_date=date(2025, 6, 1),
            reason="age",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_culling_to_herriot(culling)
        assert isinstance(payload, HerriotCullingPayload)
        assert payload.reason == "age"
        assert payload.animal_inv == "INV-C1"
        assert payload.event_date == "2025-06-01"


@pytest.mark.django_db
class TestMapVetActionToHerriot:
    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.user = UserFactory(role="vet", tenant=self.tenant)
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species,
            inventory_number="INV-V1",
        )
        self.drug = VetDrug.objects.create(
            name="Нитокс", tenant=self.tenant,
        )

    def test_map_vet_action_with_drug(self):
        action = VeterinaryAction.objects.create(
            animal=self.animal,
            event_date=date(2025, 7, 1),
            action_type="vaccination",
            drug=self.drug,
            dose="2 мл",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_vet_action_to_herriot(action)
        assert isinstance(payload, HerriotVetEventPayload)
        assert payload.action_type == "vaccination"
        assert payload.drug_id == str(self.drug.id)
        assert payload.dose == "2 мл"
        assert payload.event_date == "2025-07-01"

    def test_map_vet_action_without_drug(self):
        action = VeterinaryAction.objects.create(
            animal=self.animal,
            event_date=date(2025, 7, 2),
            action_type="inspection",
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_vet_action_to_herriot(action)
        assert payload.drug_id is None
        assert payload.dose is None


# ----------------------------------------------------------------------
# Round-trip: payload → JSON → проверка совместимости
# ----------------------------------------------------------------------


@pytest.mark.django_db
class TestPayloadJSONRoundTrip:
    """JSON-сериализация должна работать одинаково для всех payload-типов."""

    def setup_method(self):
        self.tenant = TenantFactory()
        self.species = SpeciesFactory()
        self.user = UserFactory(role="vet", tenant=self.tenant)
        self.animal = AnimalFactory(
            tenant=self.tenant, species=self.species,
            inventory_number="INV-J1",
        )

    def test_weighing_json_roundtrip(self):
        weighing = WeighingRecord.objects.create(
            animal=self.animal,
            event_date=date(2025, 8, 1),
            weight=Decimal("60.00"),
            recorded_by=self.user,
            tenant=self.tenant,
        )
        payload = map_weighing_to_herriot(weighing)
        json_str = payload.model_dump_json()
        assert '"weight_kg":"60.00"' in json_str
        assert '"event_date":"2025-08-01"' in json_str

    def test_animal_payload_dict_keys_stable(self):
        """Все обязательные поля payload-а присутствуют в dict."""
        animal = AnimalFactory(tenant=self.tenant, species=self.species)
        payload = map_animal_to_herriot(animal)
        data = payload.model_dump()
        required = {
            "animal_id", "inventory_number", "species_code",
            "sex", "date_of_birth",
        }
        assert required.issubset(data.keys())
