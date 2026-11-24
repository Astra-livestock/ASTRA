**Русский** · [English](README.en.md)

# Дополнительные материалы S1–S9

Исходные результаты оценки компьютерного зрения к статье *ASTRA: Verification-Gated Camera Counting for Traceable Small-Ruminant Inventory Records*. По ним построены таблицы и рисунки статьи. Архивы опубликованы в выпуске [supplementary-s1-s9](https://github.com/Astra-livestock/ASTRA/releases/tag/supplementary-s1-s9), а не в дереве кода, чтобы не утяжелять клон репозитория.

| Файл | Содержание | В статье | Размер |
|---|---|---|---|
| [S1](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S1_evaluation_icaerus_clip13.zip) | Оценка на ролике 13 ICAERUS, дообученные и предобученные YOLO11: хэши весов, отпечаток набора, параметры, железо; подсчёты по кадрам; метрики; парное сравнение | Таблицы 2 и 4, рис. 4 и 6 | 926 КБ |
| [S2](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S2_evaluation_auth_sheep.zip) | То же на 200 кадрах AUTH-Sheep | Таблица 7, рис. 6 | 445 КБ |
| [S3](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S3_production_session_clip13.zip) | Запись рабочей сессии подсчёта: параметры, цель подсчёта, кандидаты, 46 событий с кадром и временем, решение проверки, журнал | Рис. 3 | 4 КБ |
| [S4](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S4_models.zip) | Экспорт и обучение моделей: хэши, кривые обучения, аргументы, устройства | Раздел 2.6 | 11 КБ |
| [S5](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S5_test_report.zip) | Отчёт тестов: JUnit XML, coverage XML, вывод консоли (2 729 прошли, 8 пропущено, покрытие строк 100 %) | Таблица 1, раздел 3.1 | 129 КБ |
| [S6](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S6_lovo.zip) | Перекрёстная проверка по видео: оценки фолдов 8, 10 и 12 (фолд 13 — S1), записи обучения, разбиения, сводка | Таблица 5 | 2,8 МБ |
| [S7](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S7_ablations.zip) | Абляции на сохранённых детекциях: шаг кадров, ByteTrack, признак недосчёта по сессиям и кадрам; кэш детекций | Таблицы 6 и 8 | 379 КБ |
| [S8](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S8_generations.zip) | Сравнение 15 моделей пяти поколений YOLO: 60 обучений, оценки на тестовых роликах и внешних наборах, проход, задержка, проверка предупреждения о недосчёте при фиксированном пороге | Таблицы 9–11, рис. 7 | 38,3 МБ |
| [S9](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S9_data_provenance.zip) | Происхождение данных: эталоны прохода всех роликов ICAERUS, разбиения, отчёты выборки AUTH-Sheep с номерами кадров и seed, контрольные суммы всех скачанных файлов | Раздел 2.6 | 6 КБ |

## Как получены

Файлы получены кодом из этого репозитория: скриптами `scripts/experiment_*.py` и командой `cv_evaluate`. Порядок запуска и параметры описаны в [docs/CV.md](../docs/CV.md), раздел 4.5. Обучение шло на GPU, инференс и метрики считались на CPU. Локальные пути в файлах заменены на `<repo>`.

## Что не входит

- **Наборы данных.** Они открыты в Zenodo под CC BY 4.0: ICAERUS (10.5281/zenodo.12094356, 10.5281/zenodo.18889623, 10.5281/zenodo.14929694) и AUTH-Sheep (10.5281/zenodo.13843376). Контрольные суммы скачанных файлов записаны в S9.
- **Веса дообученных моделей.** Они получены из весов Ultralytics и подпадают под AGPL-3.0, поэтому не включены. Их SHA-256 есть в S4 и S8.

## Контрольные суммы SHA-256

```
8f39041c1b19617040f6ad0b6bd9a396c6e5c667a5825034904882aabbe5557b  ASTRA_S1_evaluation_icaerus_clip13.zip
ddae3d70c4790bc1af635f49709376225a450c9eac5ee9c4698ebad0a3a3cc6d  ASTRA_S2_evaluation_auth_sheep.zip
994be55c54be82d64ac7fd1366353acc8ba57ad4bec99a7d41f0fc2419502dbd  ASTRA_S3_production_session_clip13.zip
a6a997066860e84c13f6121a121e731532f5feaeb97a9527390082b4b1117ab7  ASTRA_S4_models.zip
7f31b8b30e33df4275b0b2d3d3df3cbce5f7644116570e41f45fc4ccda7c026b  ASTRA_S5_test_report.zip
b0baa204a3b5f1c84ee774b5d4730c6d2de98b77f413abc1862f55ba4391fbd2  ASTRA_S6_lovo.zip
1a9115b9bf905738daca5b9c0477ddb87547c75b04678f0057d44df2246818fd  ASTRA_S7_ablations.zip
e2a46d2df0e04d39add61b882dde4613721da287c5f7c56207fdd3ade5f97c63  ASTRA_S8_generations.zip
422c452153b2507d3f9e31fd4ba6db3090e434a20470d4700f9b0f91d042c7c0  ASTRA_S9_data_provenance.zip
```

Те же суммы лежат в файле [SHA256SUMS](SHA256SUMS). Чтобы проверить архивы, скачайте их в одну папку вместе с этим файлом и выполните:

```bash
sha256sum -c SHA256SUMS
```
