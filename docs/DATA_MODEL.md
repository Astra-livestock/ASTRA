**Русский** | [English](en/DATA_MODEL.md)

# Приложения и модель данных

Состав приложений Django и ключевые таблицы. Схемы — Mermaid, GitHub отрисовывает их прямо на странице.

## Приложения

21 приложение, 89 моделей (без таблиц истории).

| Группа | Приложение | Что делает |
|---|---|---|
| Основа | `accounts` | Хозяйства, пользователи, роли и матрица прав, регистрация, аудит, JWT, защита входа, режим обслуживания |
| | `licensing` | Модули и лицензия, служебные токены поддержки, чёрный список JWT |
| | `monitoring` | Health и heartbeat, проверки сервера с уведомлениями, бэкапы, базовые копии, хранение журналов |
| | `notifications` | Уведомления в интерфейсе и по email (после фиксации транзакции) |
| Поголовье и учёт | `core` | Животные, виды, породы, локации, группы, идентификаторы, вложения, импорт/экспорт, PWA, сервис состояния |
| | `events` | Взвешивания, перемещения, выбраковка |
| | `veterinary` | Ветеринарные действия, препараты, планы |
| | `species_mrs`, `species_cattle_dairy`, `species_cattle_beef`, `species_equine` | Видовые события МРС, КРС молочного и мясного, лошадей |
| | `analytics` | Дашборды, графики, PDF-отчёты |
| Интеграция | `integration` | ВетИС: outbox, операции AMS, транспорт SOAP/симулятор, справочники, сверка |
| | `cis` | Страновые профили СНГ, выгрузки в гос-системы |
| Камеры и CV | `cameras` | Камеры и их адаптеры, сессии съёмки и записи, облака точек, агент камер |
| | `cv` | Подсчёт поголовья, обработка видео, оценка состояния, реестр моделей `ModelVersion`, инференс |
| | `cv_lab` | Лабораторные сессии, датасеты и разметка, прогоны и метрики, живые сессии, обучение и дообучение |
| IoT | `iot` | Устройства, телеметрия, MQTT-консьюмер, учётные записи брокера |
| Хозяйство | `feed` | Склад кормов: позиции, поставщики, склады, партии, движения, остатки |
| | `rations` | Рационы, назначения группам, учёт кормления |
| | `finance` | Центры и статьи затрат, затраты, доходы, партии продукции, распределение, себестоимость |

## Модель данных (ERD)

Ниже — фрагменты по смыслу, у таблиц показаны ключевые поля. Почти у всех таблиц есть `tenant_id` (хозяйство) и UUID-ключ; на схемах связь с хозяйством показана один раз.

Справочники и тексты, которые создаются в базе, хранят оба языка: `core_species.name_en`, `core_breed.name_en`, `finance_costcategory.name_en`, `notifications_notification.title_en` / `message_en`; интерфейс выбирает значение для текущего языка.

## Хозяйство, пользователи, поголовье

```mermaid
erDiagram
    accounts_tenant ||--o{ accounts_user : "сотрудники"
    accounts_tenant ||--o{ core_animal : "поголовье"
    accounts_tenant ||--o{ core_location : "локации"
    core_location ||--o{ core_housinggroup : "группы"
    core_housinggroup ||--o{ core_animal : "текущая группа"
    core_species ||--o{ core_breed : "породы"
    core_breed ||--o{ core_animal : "порода"
    core_animal ||--o{ core_animal : "мать, отец"
    core_animal ||--o{ core_animalidentifier : "бирки, RFID"
    core_animal ||--o{ core_attachment : "фото, документы"
    accounts_tenant {
        uuid id
        string name
        json species_modules
        string country_code
        bool maintenance_mode
    }
    accounts_user {
        uuid id
        string email
        string role
        string language
        uuid tenant_id
    }
    core_animal {
        uuid id
        string inventory_number
        string sex
        date date_of_birth
        string status
        decimal last_weight
        uuid current_group_id
    }
    core_animalidentifier {
        string identifier_type
        string value
        bool is_primary
    }
```

## События учёта и ВетИС

Все события (взвешивание, перемещение, выбраковка, ветеринарное действие, видовые) наследуют одну основу с цепочкой коррекций.

```mermaid
erDiagram
    core_animal ||--o{ events_weighingrecord : "взвешивания"
    core_animal ||--o{ events_transferrecord : "перемещения"
    core_animal ||--o{ events_cullingdecision : "выбытие"
    core_animal ||--o{ veterinary_veterinaryaction : "обработки"
    veterinary_vetdrug ||--o{ veterinary_veterinaryaction : "препарат"
    events_weighingrecord ||--o| events_weighingrecord : "correction_of, cancels"
    events_weighingrecord ||..o{ integration_outboxevent : "заявка в ВетИС (entity_id)"
    events_weighingrecord {
        uuid id
        date event_date
        decimal weight
        bool is_effective
        string reason_code
        uuid correction_of_id
        uuid superseded_by_id
    }
    integration_outboxevent {
        uuid idempotency_key
        string operation_code
        string status
        string application_id
        int attempts
        datetime next_retry_at
    }
```

## Камеры, подсчёт и модели

```mermaid
erDiagram
    cameras_cameradevice ||--o{ cameras_camerasession : "сессии съёмки"
    cameras_camerasession ||--o{ cameras_capture : "кадры"
    cameras_cameradevice ||--o{ cv_countingsession : "подсчёт"
    cv_countingsession ||--o{ cv_countingevent : "пересечения"
    cv_countingsession ||--o{ cv_countingcorrection : "решения проверки"
    cv_countingsession ||--o| cv_headcountreconciliation : "сверка"
    core_housinggroup ||--o{ cv_countingsession : "целевая группа"
    cv_headcountreconciliation }o--o{ events_transferrecord : "исправление учёта"
    cv_headcountreconciliation }o--o{ events_cullingdecision : "исправление учёта"
    cv_modelversion ||--o{ cv_countingsession : "модель"
    cv_modelversion ||--o{ cv_healthassessment : "модель"
    core_animal ||--o{ cv_healthassessment : "оценки"
    cameras_cameradevice {
        string name
        string kind
        string status
        json config_json
    }
    cv_countingsession {
        string direction
        string purpose
        int expected_count
        string status
        int raw_count_in
        int raw_count_out
        int corrected_count_in
        int corrected_count_out
        datetime review_requested_at
        datetime reviewed_at
        string review_outcome
        string detector_kind
        json pipeline_params
    }
    cv_countingcorrection {
        int before_count_in
        int before_count_out
        int after_count_in
        int after_count_out
        string reason
    }
    cv_headcountreconciliation {
        int expected_count
        int observed_count
        int discrepancy
        json registry_snapshot
        datetime snapshot_at
        int changed_since_recording
        string status
        string resolution
    }
    cv_modelversion {
        string name
        string version
        string task
        string framework
        string status
        string weights_path
        json config_json
    }
```

`CountingCorrection` неизменяема: каждое решение проверки (подтверждение,
исправление, повторное исправление) — новая запись. Учётное значение сессии
определено только при `status = completed` и `review_outcome` «подтверждено»
или «исправлено». `HeadcountReconciliation` хранит снимок учёта на время
съёмки (`snapshot_at` = `CountingSession.recorded_at`, иначе начало сессии) и
число животных, изменившихся в группе по учёту после съёмки
(`changed_since_recording`); учёт она не меняет, а ссылается на события, которыми его исправили.
Сверка создаётся только для сессии с целью «пересчёт всей группы»
(`purpose = full_recount`); у сессии «перемещение части животных» вместо неё
показывается разница с `expected_count`. В `pipeline_params.candidates` сессия
хранит число рамок выше рабочего порога и слабых кандидатов — основу
предупреждения о возможном недосчёте.

## Лаборатория CV: датасеты, прогоны, обучение

```mermaid
erDiagram
    cv_lab_labsession ||--o{ cv_lab_labdataset : "датасеты"
    cv_lab_labdataset ||--o{ cv_lab_labdatasetitem : "кадры"
    cv_lab_labdatasetitem ||--o{ cv_lab_labannotation : "разметка"
    cv_lab_labdataset ||--o{ cv_lab_labcountinggt : "эталон прохода"
    cv_lab_labsession ||--o{ cv_lab_labrun : "прогоны"
    cv_lab_labrun ||--o{ cv_lab_labmetricsnapshot : "метрики"
    cv_lab_labsession ||--o{ cv_lab_labtrainingjob : "обучение"
    cv_lab_labtrainingjob ||--o{ cv_lab_labtrainingmetric : "эпохи"
    cv_modelversion ||--o{ cv_lab_labtrainingjob : "базовая модель"
    cv_lab_labtrainingjob |o--o| cv_modelversion : "результат"
    cv_lab_labdatasetitem {
        int frame_index
        json tags
        int gt_count
    }
    cv_lab_labcountinggt {
        int gt_count_in
        int gt_count_out
        string source
    }
    cv_lab_labrun {
        json params_json
        json summary_json
    }
    cv_lab_labannotation {
        int class_id
        string class_name
        json bbox_json
    }
    cv_lab_labtrainingjob {
        json params_json
        string status
        json best_metrics_json
    }
    cv_lab_labtrainingmetric {
        int epoch
        float train_loss
        float map_50
        float map_50_95
    }
```

## Датчики, корма, финансы

```mermaid
erDiagram
    iot_iotdevice ||--o{ iot_telemetryrecord : "показания"
    core_housinggroup ||--o{ iot_iotdevice : "где стоит"
    feed_feeditem ||--o{ feed_feedbatch : "партии"
    feed_feedbatch ||--o{ feed_feedstockmovement : "приход, выдача"
    feed_feedwarehouse ||--o{ feed_feedstockmovement : "склад"
    rations_ration ||--o{ rations_rationline : "состав"
    rations_ration ||--o{ rations_rationassignment : "назначение"
    core_housinggroup ||--o{ rations_rationassignment : "группа"
    finance_costcategory ||--o{ finance_costentry : "статья"
    finance_productionbatch ||--o{ finance_costentry : "партия"
    finance_productionbatch ||--o{ finance_revenueentry : "партия"
    iot_iotdevice {
        string external_id
        string device_type
        string status
        datetime last_seen_at
    }
    iot_telemetryrecord {
        string metric
        decimal value_numeric
        string unit
        string source_message_id
        datetime measured_at
    }
    feed_feedbatch {
        date expires_at
        decimal initial_quantity
        decimal unit_cost
    }
    finance_costentry {
        date event_date
        decimal amount
        uuid corrects_id
    }
```
