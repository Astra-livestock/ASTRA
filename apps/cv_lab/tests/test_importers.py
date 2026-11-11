"""Тесты импортеров COCO / YOLO / Pascal VOC / CSV → LabDataset."""
from __future__ import annotations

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
from apps.cv_lab.models import LabAnnotation, LabCountingGT, LabDataset, LabSession

pytestmark = pytest.mark.django_db


@pytest.fixture
def lab_session():
    t = TenantFactory()
    u = UserFactory(tenant=t, role="admin")
    return LabSession.objects.create(tenant=t, name="t", created_by=u)


def _write_dummy_jpeg(path: Path, w: int = 64, h: int = 64) -> None:
    im = Image.new("RGB", (w, h), color=(100, 150, 200))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(str(path), format="JPEG")


# ---------------------------------------------------------------------------
# COCO
# ---------------------------------------------------------------------------
class TestCocoImporter:
    def test_basic_import(self, tmp_path, lab_session):
        # Подготовим картинку
        images_dir = tmp_path / "images"
        _write_dummy_jpeg(images_dir / "img1.jpg", 100, 80)

        coco_json = {
            "categories": [
                {"id": 1, "name": "sheep"},
                {"id": 2, "name": "dog"},
            ],
            "images": [
                {"id": 10, "file_name": "img1.jpg", "width": 100, "height": 80},
            ],
            "annotations": [
                {
                    "id": 1, "image_id": 10, "category_id": 1,
                    "bbox": [10, 20, 30, 40],  # [x, y, w, h]
                    "iscrowd": 0,
                },
                {
                    "id": 2, "image_id": 10, "category_id": 2,
                    "bbox": [50, 30, 20, 20],
                    "iscrowd": 0,
                },
            ],
        }
        json_path = tmp_path / "ann.json"
        json_path.write_text(json.dumps(coco_json), encoding="utf-8")

        dataset = LabDataset.objects.create(
            lab_session=lab_session, name="coco-1", kind=LabDataset.Kind.BBOX_DETECTION
        )
        result = import_coco_json(
            dataset=dataset, json_path=json_path, images_dir=images_dir
        )
        assert result["items"] == 1
        assert result["annotations"] == 2
        assert result["classes"] == 2

        dataset.refresh_from_db()
        assert dataset.num_items == 1
        assert dataset.num_annotations == 2
        assert dataset.num_classes == 2

        # bbox конвертирован [x,y,w,h] → [x1,y1,x2,y2].
        # Аннотация для класса sheep (cat_id=1) — bbox [10,20,30,40] → [10,20,40,60].
        ann_sheep = LabAnnotation.objects.filter(
            item__dataset=dataset, class_name="sheep"
        ).first()
        assert ann_sheep is not None
        assert ann_sheep.bbox_json["abs"][:4] == [10.0, 20.0, 40.0, 60.0]
        assert ann_sheep.source == LabAnnotation.Source.IMPORT
        # Аннотация для dog (cat_id=2) — bbox [50,30,20,20] → [50,30,70,50].
        ann_dog = LabAnnotation.objects.filter(
            item__dataset=dataset, class_name="dog"
        ).first()
        assert ann_dog is not None
        assert ann_dog.bbox_json["abs"][:4] == [50.0, 30.0, 70.0, 50.0]

    def test_missing_images_key_raises(self, tmp_path, lab_session):
        bad_json = tmp_path / "bad.json"
        bad_json.write_text('{"images": []}', encoding="utf-8")
        dataset = LabDataset.objects.create(lab_session=lab_session, name="bad")
        with pytest.raises(ValueError, match="annotations"):
            import_coco_json(dataset=dataset, json_path=bad_json)


# ---------------------------------------------------------------------------
# YOLO
# ---------------------------------------------------------------------------
class TestYoloImporter:
    def _make_yolo_zip(self, tmp_path: Path) -> Path:
        """Сделать минимальный YOLO-zip: images/+labels/+classes.txt."""
        root = tmp_path / "yolo_src"
        (root / "images").mkdir(parents=True)
        (root / "labels").mkdir(parents=True)
        _write_dummy_jpeg(root / "images" / "frame_001.jpg", 200, 100)
        (root / "labels" / "frame_001.txt").write_text(
            # class cx cy w h (нормированные)
            "0 0.25 0.5 0.2 0.4\n"
            "0 0.75 0.5 0.1 0.2\n",
            encoding="utf-8",
        )
        (root / "classes.txt").write_text("sheep\n", encoding="utf-8")

        zip_path = tmp_path / "yolo.zip"
        with zipfile.ZipFile(str(zip_path), "w") as zf:
            for p in root.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(root))
        return zip_path

    def test_basic_import(self, tmp_path, lab_session):
        zip_path = self._make_yolo_zip(tmp_path)
        dataset = LabDataset.objects.create(
            lab_session=lab_session, name="yolo-1", kind=LabDataset.Kind.BBOX_DETECTION
        )
        result = import_yolo_zip(dataset=dataset, zip_path=zip_path)
        assert result["items"] == 1
        assert result["annotations"] == 2
        assert result["classes"] == 1

        dataset.refresh_from_db()
        assert dataset.num_items == 1
        assert dataset.num_annotations == 2

        anns = list(LabAnnotation.objects.filter(item__dataset=dataset))
        # YOLO формат конвертирован в абсолютные пиксели
        for a in anns:
            assert a.class_name == "sheep"
            box = a.bbox_json["abs"]
            assert box[0] < box[2]
            assert box[1] < box[3]


# ---------------------------------------------------------------------------
# Pascal VOC
# ---------------------------------------------------------------------------
class TestVocImporter:
    def _make_voc_zip(self, tmp_path: Path) -> Path:
        root = tmp_path / "voc_src"
        (root / "Annotations").mkdir(parents=True)
        (root / "JPEGImages").mkdir(parents=True)
        _write_dummy_jpeg(root / "JPEGImages" / "img01.jpg", 200, 100)
        (root / "Annotations" / "img01.xml").write_text(
            """<annotation>
              <size><width>200</width><height>100</height><depth>3</depth></size>
              <object>
                <name>sheep</name>
                <bndbox><xmin>10</xmin><ymin>20</ymin><xmax>50</xmax><ymax>80</ymax></bndbox>
              </object>
            </annotation>""",
            encoding="utf-8",
        )
        zip_path = tmp_path / "voc.zip"
        with zipfile.ZipFile(str(zip_path), "w") as zf:
            for p in root.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(root))
        return zip_path

    def test_basic_import(self, tmp_path, lab_session):
        zip_path = self._make_voc_zip(tmp_path)
        dataset = LabDataset.objects.create(
            lab_session=lab_session, name="voc-1", kind=LabDataset.Kind.BBOX_DETECTION
        )
        result = import_pascal_voc_zip(dataset=dataset, zip_path=zip_path)
        assert result["items"] == 1
        assert result["annotations"] == 1
        assert result["classes"] == 1
        ann = LabAnnotation.objects.filter(item__dataset=dataset).first()
        assert ann.class_name == "sheep"
        assert ann.bbox_json["abs"] == [10.0, 20.0, 50.0, 80.0]


# ---------------------------------------------------------------------------
# CSV counts
# ---------------------------------------------------------------------------
class TestCsvCountsImporter:
    def test_basic_import(self, tmp_path, lab_session):
        # Создадим фейк UploadedVideo
        from apps.cv.models import UploadedVideo

        video = UploadedVideo.objects.create(
            tenant=lab_session.tenant,
            original_name="demo.mp4",
            size_bytes=1024,
        )

        csv_path = tmp_path / "counts.csv"
        csv_path.write_text(
            "video_id,gt_count_in,gt_count_out,notes\n"
            f"{video.id},12,3,gate scenario\n"
            "00000000-0000-0000-0000-000000000000,5,2,unknown video\n",
            encoding="utf-8",
        )
        dataset = LabDataset.objects.create(
            lab_session=lab_session, name="csv-1", kind=LabDataset.Kind.COUNTING_GT
        )
        result = import_csv_counts(dataset=dataset, csv_source=csv_path)
        assert result["created"] == 1
        assert result["skipped"] == 1
        gt = LabCountingGT.objects.get(dataset=dataset)
        assert gt.gt_count_in == 12
        assert gt.gt_count_out == 3
        assert gt.gt_total == 15
