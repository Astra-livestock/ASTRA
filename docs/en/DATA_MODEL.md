[Русский](../DATA_MODEL.md) | **English**

# Applications and data model

The Django applications and the key tables. The diagrams are written in Mermaid; GitHub renders them right on the page.

## Applications

21 applications, 89 models (not counting history tables).

| Area | Application | What it does |
|---|---|---|
| Foundation | `accounts` | Farms, users, roles and the permission matrix, registration, audit, JWT, sign-in protection, maintenance mode |
| | `licensing` | Modules and license, support service tokens, JWT blacklist |
| | `monitoring` | Health and heartbeat, server checks with notifications, backups, base backups, log retention |
| | `notifications` | In-app and email notifications (sent after the transaction commits) |
| Herd and records | `core` | Animals, species, breeds, locations, groups, identifiers, attachments, import/export, PWA, the state service |
| | `events` | Weighings, transfers, culling |
| | `veterinary` | Veterinary actions, drugs, plans |
| | `species_mrs`, `species_cattle_dairy`, `species_cattle_beef`, `species_equine` | Species-specific events for small ruminants, dairy and beef cattle, horses |
| | `analytics` | Dashboards, charts, PDF reports |
| Integration | `integration` | VetIS: outbox, AMS operations, SOAP/simulator transport, dictionaries, reconciliation |
| | `cis` | CIS country profiles, exports to government systems |
| Cameras and CV | `cameras` | Cameras and their adapters, capture and recording sessions, point clouds, camera agent |
| | `cv` | Head counting, video processing, condition scoring, the `ModelVersion` model registry, inference |
| | `cv_lab` | Lab sessions, datasets and annotation, runs and metrics, live sessions, training and fine-tuning |
| IoT | `iot` | Devices, telemetry, MQTT consumer, broker accounts |
| Farm operations | `feed` | Feed warehouse: items, suppliers, warehouses, batches, movements, stock |
| | `rations` | Rations, assignments to groups, feeding records |
| | `finance` | Cost centres and categories, costs, revenue, production batches, allocation, production cost |

## Data model (ERD)

The diagrams below are grouped by topic and show the key fields of each table. Almost every table has `tenant_id` (the farm) and a UUID key; the link to the farm is shown once.

Reference data and text created in the database store both languages: `core_species.name_en`, `core_breed.name_en`, `finance_costcategory.name_en`, `notifications_notification.title_en` / `message_en`; the interface picks the value for the current language.

## Farm, users, herd

```mermaid
erDiagram
    accounts_tenant ||--o{ accounts_user : "staff"
    accounts_tenant ||--o{ core_animal : "herd"
    accounts_tenant ||--o{ core_location : "locations"
    core_location ||--o{ core_housinggroup : "groups"
    core_housinggroup ||--o{ core_animal : "current group"
    core_species ||--o{ core_breed : "breeds"
    core_breed ||--o{ core_animal : "breed"
    core_animal ||--o{ core_animal : "dam, sire"
    core_animal ||--o{ core_animalidentifier : "tags, RFID"
    core_animal ||--o{ core_attachment : "photos, documents"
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

## Records and VetIS

All events (weighing, transfer, culling, veterinary action, species-specific events) share one base with a correction chain.

```mermaid
erDiagram
    core_animal ||--o{ events_weighingrecord : "weighings"
    core_animal ||--o{ events_transferrecord : "transfers"
    core_animal ||--o{ events_cullingdecision : "disposal"
    core_animal ||--o{ veterinary_veterinaryaction : "treatments"
    veterinary_vetdrug ||--o{ veterinary_veterinaryaction : "drug"
    events_weighingrecord ||--o| events_weighingrecord : "correction_of, cancels"
    events_weighingrecord ||..o{ integration_outboxevent : "VetIS application (entity_id)"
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

## Cameras, counting and models

```mermaid
erDiagram
    cameras_cameradevice ||--o{ cameras_camerasession : "capture sessions"
    cameras_camerasession ||--o{ cameras_capture : "frames"
    cameras_cameradevice ||--o{ cv_countingsession : "counting"
    cv_countingsession ||--o{ cv_countingevent : "crossings"
    cv_countingsession ||--o{ cv_countingcorrection : "review decisions"
    cv_countingsession ||--o| cv_headcountreconciliation : "reconciliation"
    core_housinggroup ||--o{ cv_countingsession : "target group"
    cv_headcountreconciliation }o--o{ events_transferrecord : "register fix"
    cv_headcountreconciliation }o--o{ events_cullingdecision : "register fix"
    cv_modelversion ||--o{ cv_countingsession : "model"
    cv_modelversion ||--o{ cv_healthassessment : "model"
    core_animal ||--o{ cv_healthassessment : "assessments"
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

`CountingCorrection` is immutable: every review decision (confirmation,
correction, a later correction) is a new entry. A session has a recorded
value only when `status = completed` and `review_outcome` is "confirmed" or
"corrected". `HeadcountReconciliation` keeps a snapshot of the register at
the recording time (`snapshot_at` = `CountingSession.recorded_at`, otherwise
the session start) and the number of animals that changed in the group's
records after the recording (`changed_since_recording`); it never changes the
register, it links to the
events that corrected it.
A reconciliation is created only for a session whose purpose is a full group
recount (`purpose = full_recount`); a session that moves part of a group
shows the difference from `expected_count` instead. In
`pipeline_params.candidates` a session stores the number of boxes above the
working threshold and of weak candidates, which drives the possible
undercount warning.

## CV Lab: datasets, runs, training

```mermaid
erDiagram
    cv_lab_labsession ||--o{ cv_lab_labdataset : "datasets"
    cv_lab_labdataset ||--o{ cv_lab_labdatasetitem : "frames"
    cv_lab_labdatasetitem ||--o{ cv_lab_labannotation : "annotations"
    cv_lab_labdataset ||--o{ cv_lab_labcountinggt : "passage reference"
    cv_lab_labsession ||--o{ cv_lab_labrun : "runs"
    cv_lab_labrun ||--o{ cv_lab_labmetricsnapshot : "metrics"
    cv_lab_labsession ||--o{ cv_lab_labtrainingjob : "training"
    cv_lab_labtrainingjob ||--o{ cv_lab_labtrainingmetric : "epochs"
    cv_modelversion ||--o{ cv_lab_labtrainingjob : "base model"
    cv_lab_labtrainingjob |o--o| cv_modelversion : "result"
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

## Sensors, feed, finance

```mermaid
erDiagram
    iot_iotdevice ||--o{ iot_telemetryrecord : "readings"
    core_housinggroup ||--o{ iot_iotdevice : "installed at"
    feed_feeditem ||--o{ feed_feedbatch : "batches"
    feed_feedbatch ||--o{ feed_feedstockmovement : "receipt, issue"
    feed_feedwarehouse ||--o{ feed_feedstockmovement : "warehouse"
    rations_ration ||--o{ rations_rationline : "composition"
    rations_ration ||--o{ rations_rationassignment : "assignment"
    core_housinggroup ||--o{ rations_rationassignment : "group"
    finance_costcategory ||--o{ finance_costentry : "category"
    finance_productionbatch ||--o{ finance_costentry : "batch"
    finance_productionbatch ||--o{ finance_revenueentry : "batch"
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
