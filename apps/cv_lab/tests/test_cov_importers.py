"""
Импортёры датасетов: краевые случаи YOLO (data.yaml, classes.txt, вложенные
папки, кадры без изображения), COCO (zip и папка с изображениями, ссылки на
несуществующие кадры), Pascal VOC и CSV счётчиков, нормализация bbox.
"""
import io
import json
import zipfile

import pytest
from PIL import Image

from apps.accounts.tests.factories import TenantFactory
from apps.cv.models import UploadedVideo
from apps.cv_lab.importers._common import attach_image_from_path, normalize_bbox
from apps.cv_lab.importers.coco import import_coco_json
from apps.cv_lab.importers.csv_counts import import_csv_counts
from apps.cv_lab.importers.pascal_voc import import_pascal_voc_zip
from apps.cv_lab.importers.yolo import _image_size, _load_classes, import_yolo_zip
from apps.cv_lab.models import LabAnnotation, LabCountingGT, LabDataset, LabSession


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def dataset(db):
    sess = LabSession.objects.create(tenant=TenantFactory(), name="lab")
    return LabDataset.objects.create(lab_session=sess, name="d")


def png(w=20, h=10):
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, format="PNG")
    return buf.getvalue()


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


class TestNormalizeBbox:
    def test_unknown_size_and_swapped_corners(self):
        assert normalize_bbox(1, 2, 3, 4, 0, 10) == {"abs": [1.0, 2.0, 3.0, 4.0], "norm": None}
        assert normalize_bbox(8, 9, 2, 1, 10, 10)["abs"] == [2.0, 1.0, 8.0, 9.0]

    def test_missing_image_is_ignored(self, dataset, tmp_path):
        item = dataset.items.create(frame_index=0)
        attach_image_from_path(item, tmp_path / "gone.png")
        assert not item.image


class TestYolo:
    def test_class_sources(self, tmp_path):
        (tmp_path / "data.yaml").write_text("names: {1: ram, 0: ewe}\n", encoding="utf-8")
        assert _load_classes(tmp_path) == [{"id": 0, "name": "ewe"}, {"id": 1, "name": "ram"}]
        (tmp_path / "data.yaml").write_text("names: [a, b]\n", encoding="utf-8")
        assert [c["name"] for c in _load_classes(tmp_path)] == ["a", "b"]
        (tmp_path / "data.yaml").write_text("names: [unclosed\n", encoding="utf-8")
        (tmp_path / "classes.txt").write_text("sheep\n\ngoat\n", encoding="utf-8")
        assert [c["name"] for c in _load_classes(tmp_path)] == ["sheep", "goat"]
        (tmp_path / "classes.txt").unlink()
        assert _load_classes(tmp_path) == [{"id": 0, "name": "object"}]

    def test_image_size_of_broken_file(self, tmp_path):
        bad = tmp_path / "x.jpg"
        bad.write_bytes(b"not an image")
        assert _image_size(bad) == (0, 0)

    def test_nested_layout_and_orphans(self, dataset, tmp_path):
        archive = make_zip(tmp_path / "y.zip", {
            "classes.txt": "sheep\n",
            "train/labels/a.txt": "0 0.5 0.5 0.2 0.2\nbroken line\n7 0.1 0.1 0.1 0.1\n",
            "train/labels/orphan.txt": "0 0.5 0.5 0.2 0.2\n",
            "train/images/train/a.png": png(),
            "flat/labels/b.txt": "0 0.5 0.5 1 1\n",
            "flat/b.png": png(),
        })
        result = import_yolo_zip(dataset=dataset, zip_path=archive)
        assert result == {"items": 2, "annotations": 3, "classes": 1}
        assert set(LabAnnotation.objects.values_list("class_name", flat=True)) == {"sheep", "object"}

    def test_no_labels_dir(self, dataset, tmp_path):
        with pytest.raises(ValueError):
            import_yolo_zip(dataset=dataset, zip_path=make_zip(tmp_path / "e.zip", {"x.txt": "1"}))


class TestCoco:
    def coco(self, tmp_path, categories=None):
        data = {"images": [{"id": 1, "file_name": "a.png", "width": 20, "height": 10}],
                "annotations": [{"image_id": 1, "category_id": 3, "bbox": [1, 1, 4, 4]},
                                {"image_id": 99, "category_id": 3, "bbox": [1, 1, 4, 4]}]}
        if categories is not None:
            data["categories"] = categories
        path = tmp_path / "c.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_images_zip(self, dataset, tmp_path):
        archive = make_zip(tmp_path / "imgs.zip", {"a.png": png()})
        result = import_coco_json(dataset=dataset, json_path=self.coco(tmp_path), images_zip=archive)
        assert result == {"items": 1, "annotations": 1, "classes": 1}
        assert dataset.items.get().image

    def test_images_dir_and_categories(self, dataset, tmp_path):
        images = tmp_path / "imgs"
        images.mkdir()
        result = import_coco_json(dataset=dataset, json_path=self.coco(tmp_path, [{"id": 3, "name": "ewe"}]),
                                  images_dir=images)
        assert result["annotations"] == 1 and not dataset.items.get().image
        assert LabAnnotation.objects.get().class_name == "ewe"

    def test_missing_keys(self, dataset, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(ValueError):
            import_coco_json(dataset=dataset, json_path=path)


VOC_XML = """<annotation><size><width>20</width><height>10</height></size>
<object><name>ewe</name><bndbox><xmin>1</xmin><ymin>1</ymin><xmax>5</xmax><ymax>5</ymax></bndbox></object>
<object><name>no-box</name></object>
<object><name>bad</name><bndbox><xmin>x</xmin></bndbox></object>
</annotation>"""


class TestPascalVoc:
    def test_flat_layout_skips_bad_objects(self, dataset, tmp_path):
        archive = make_zip(tmp_path / "v.zip", {"voc/Annotations/a.xml": VOC_XML, "voc/a.png": png()})
        result = import_pascal_voc_zip(dataset=dataset, zip_path=archive)
        assert result["annotations"] == 1

    def test_no_annotations_dir(self, dataset, tmp_path):
        with pytest.raises(ValueError):
            import_pascal_voc_zip(dataset=dataset, zip_path=make_zip(tmp_path / "e.zip", {"a.png": png()}))


class TestCsvCounts:
    def test_rows(self, dataset):
        video = UploadedVideo.objects.create(tenant=dataset.lab_session.tenant, original_name="v.mp4", size_bytes=1)
        csv_bytes = ("﻿video_id,count_in,count_out,notes\n"
                     f"{video.id},3,1,ok\n"
                     ",1,1,\n"
                     f"{video.id},many,1,\n").encode()
        assert import_csv_counts(dataset=dataset, csv_source=io.BytesIO(csv_bytes)) == {"created": 1, "skipped": 2}
        assert LabCountingGT.objects.get().gt_total == 4
