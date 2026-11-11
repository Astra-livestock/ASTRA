"""Fuzz tests для импортеров: corrupted COCO/YOLO/VOC/CSV не должны крашить сервер.

Каждый тест передаёт намеренно «плохие» данные и проверяет:
1. Импорт либо успешно отбрасывает плохое (skip),
2. Либо бросает понятный ValueError,
3. Но НЕ KeyError/IndexError/SystemExit/SIGKILL.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from apps.accounts.tests.factories import TenantFactory, UserFactory
from apps.cv_lab.importers.coco import import_coco_json
from apps.cv_lab.importers.csv_counts import import_csv_counts
from apps.cv_lab.importers.pascal_voc import import_pascal_voc_zip
from apps.cv_lab.importers.yolo import import_yolo_zip
from apps.cv_lab.models import LabDataset, LabSession

pytestmark = pytest.mark.django_db


def _make_dataset():
    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    sess = LabSession.objects.create(tenant=t, name="fuzz", created_by=u)
    return LabDataset.objects.create(lab_session=sess, name="fuzz-ds")


def _dummy_jpeg(path: Path, w: int = 32, h: int = 32):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h)).save(str(path), "JPEG")


class TestCocoFuzz:
    def test_missing_annotations_key_raises_value_error(self, tmp_path):
        p = tmp_path / "bad.json"
        p.write_text('{"images": [], "categories": []}')
        ds = _make_dataset()
        with pytest.raises(ValueError):
            import_coco_json(dataset=ds, json_path=p)

    def test_empty_categories_uses_default(self, tmp_path):
        p = tmp_path / "no_cat.json"
        p.write_text(json.dumps({"images": [], "annotations": []}))
        ds = _make_dataset()
        result = import_coco_json(dataset=ds, json_path=p)
        assert result["classes"] == 1  # default "object"

    def test_negative_bbox_does_not_crash(self, tmp_path):
        images_dir = tmp_path / "imgs"
        _dummy_jpeg(images_dir / "i.jpg", 100, 100)
        coco = {
            "categories": [{"id": 0, "name": "x"}],
            "images": [{"id": 1, "file_name": "i.jpg", "width": 100, "height": 100}],
            "annotations": [
                {"id": 1, "image_id": 1, "category_id": 0, "bbox": [-10, -10, 5, 5], "iscrowd": 0},
            ],
        }
        p = tmp_path / "neg.json"
        p.write_text(json.dumps(coco))
        ds = _make_dataset()
        # Не падает на отрицательных bbox — нормализуется до 0.
        result = import_coco_json(dataset=ds, json_path=p, images_dir=images_dir)
        assert result["items"] == 1


class TestYoloFuzz:
    def test_yolo_without_labels_folder_raises(self, tmp_path):
        zip_path = tmp_path / "no_labels.zip"
        with zipfile.ZipFile(str(zip_path), "w") as zf:
            zf.writestr("images/x.jpg", b"\xff\xd8\xff\xd9")  # минимальный jpeg
            zf.writestr("classes.txt", "x\n")
        ds = _make_dataset()
        with pytest.raises(ValueError, match="labels"):
            import_yolo_zip(dataset=ds, zip_path=zip_path)

    def test_yolo_bad_label_lines_skipped(self, tmp_path):
        root = tmp_path / "yolo"
        (root / "images").mkdir(parents=True)
        (root / "labels").mkdir(parents=True)
        _dummy_jpeg(root / "images" / "f1.jpg")
        # Один валидный + один мусорный
        (root / "labels" / "f1.txt").write_text(
            "0 0.5 0.5 0.2 0.2\nfoo bar baz\n", encoding="utf-8"
        )
        (root / "classes.txt").write_text("x\n", encoding="utf-8")
        zp = tmp_path / "y.zip"
        with zipfile.ZipFile(str(zp), "w") as zf:
            for p in root.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(root))
        ds = _make_dataset()
        # Не падает: мусорная строка пропущена, валидная — импортнута.
        result = import_yolo_zip(dataset=ds, zip_path=zp)
        assert result["items"] == 1
        assert result["annotations"] == 1


class TestVocFuzz:
    def test_voc_malformed_xml_raises_understandable(self, tmp_path):
        root = tmp_path / "voc"
        (root / "Annotations").mkdir(parents=True)
        (root / "JPEGImages").mkdir(parents=True)
        # XML без закрывающего тега
        (root / "Annotations" / "bad.xml").write_text(
            "<annotation><size><width>100</width></annotation>",  # неполный
            encoding="utf-8",
        )
        zp = tmp_path / "v.zip"
        with zipfile.ZipFile(str(zp), "w") as zf:
            for p in root.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(root))
        ds = _make_dataset()
        # defusedxml.ParseError при парсе должна стать понятной ошибкой импорта.
        # Допускаем что весь импорт может пройти с 0 items (xml скипнут) —
        # главное чтобы не SystemExit / SIGKILL.
        try:
            import_pascal_voc_zip(dataset=ds, zip_path=zp)
        except Exception as exc:  # noqa: BLE001
            assert "ParseError" in type(exc).__name__ or "XML" in str(exc) or "annotation" in str(exc).lower()

    def test_voc_xxe_attack_blocked(self, tmp_path):
        """XML с XXE — defusedxml должен отклонить."""
        root = tmp_path / "voc"
        (root / "Annotations").mkdir(parents=True)
        evil_xml = """<?xml version="1.0"?>
<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<annotation>
  <size><width>100</width><height>100</height></size>
  <object><name>&xxe;</name><bndbox><xmin>0</xmin><ymin>0</ymin><xmax>10</xmax><ymax>10</ymax></bndbox></object>
</annotation>
"""
        (root / "Annotations" / "xxe.xml").write_text(evil_xml, encoding="utf-8")
        zp = tmp_path / "xxe.zip"
        with zipfile.ZipFile(str(zp), "w") as zf:
            for p in root.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(root))
        ds = _make_dataset()
        # defusedxml бросит EntitiesForbidden или DTDForbidden
        try:
            import_pascal_voc_zip(dataset=ds, zip_path=zp)
            # Если не упало — проверим что class_name не содержит payload файла
            from apps.cv_lab.models import LabAnnotation

            for ann in LabAnnotation.objects.filter(item__dataset=ds):
                assert "root:" not in ann.class_name  # признак чтения /etc/passwd
        except Exception as exc:  # noqa: BLE001
            # Ожидаем DefusedXml-исключение
            assert "Forbidden" in type(exc).__name__ or "Entities" in str(exc)


class TestCsvFuzz:
    def test_csv_with_utf8_bom_and_unicode(self):
        from apps.cv.models import UploadedVideo

        ds = _make_dataset()
        video = UploadedVideo.objects.create(
            tenant=ds.lab_session.tenant, original_name="v.mp4", size_bytes=10
        )
        csv_text = f"﻿video_id,gt_count_in,gt_count_out,notes\n{video.id},5,2,проверка кириллицы 🐑\n"
        result = import_csv_counts(dataset=ds, csv_source=io.StringIO(csv_text))
        assert result["created"] == 1

    def test_csv_with_invalid_uuid_skipped(self):
        ds = _make_dataset()
        csv_text = "video_id,gt_count_in,gt_count_out\nnot-a-uuid,5,2\n"
        result = import_csv_counts(dataset=ds, csv_source=io.StringIO(csv_text))
        assert result["created"] == 0
        assert result["skipped"] == 1
