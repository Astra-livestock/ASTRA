"""Сопоставление классов COCO с классами разметки и отбор по порогу."""
from apps.cv_lab.metrics.class_policy import apply_class_policy, class_policy_from_params, filter_by_score


def _p(cid, score=0.9):
    return {"class_id": cid, "score": score, "bbox_json": {"abs": [0, 0, 10, 10]}}


def test_policy_from_empty_params():
    pol = class_policy_from_params(None)
    assert pol == {"keep_classes": [], "gt_keep_classes": [], "class_map": {}, "class_agnostic": False}


def test_coco_sheep_mapped_to_dataset_class():
    pol = class_policy_from_params({"keep_classes": [18], "class_map": {"18": 0}})
    preds, gts = apply_class_policy({0: [_p(18), _p(0), _p(19)]}, {0: [{"class_id": 0}]}, pol)
    assert [p["class_id"] for p in preds[0]] == [0]  # человек (0) и корова (19) отброшены
    assert gts[0] == [{"class_id": 0}]


def test_unmapped_classes_keep_their_id():
    pol = class_policy_from_params({"class_map": {"18": 0}})
    preds, _ = apply_class_policy({0: [_p(18), _p(5)]}, {}, pol)
    assert [p["class_id"] for p in preds[0]] == [0, 5]


def test_class_agnostic_and_gt_filter():
    pol = class_policy_from_params({"class_agnostic": True, "gt_keep_classes": [1]})
    preds, gts = apply_class_policy(
        {0: [_p(18), _p(3)]}, {0: [{"class_id": 1}, {"class_id": 2}]}, pol,
    )
    assert [p["class_id"] for p in preds[0]] == [0, 0]
    assert gts[0] == [{"class_id": 0}]


def test_filter_by_score():
    out = filter_by_score({0: [_p(0, 0.1), _p(0, 0.25), _p(0, 0.9)], 1: []}, 0.25)
    assert [p["score"] for p in out[0]] == [0.25, 0.9]
    assert out[1] == []
