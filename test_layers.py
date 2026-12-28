import os
import threading

import numpy as np
import pytest

import imagery
from layers import LAYER_BANDS, clear_share, mark_missed_clouds, may_hide_clouds, render


def make_bands(**values):
    return {band: np.full((1, 1), value, np.float32) for band, value in values.items()}


RAPESEED = make_bands(B02=0.05, B03=0.14, B04=0.12, B08=0.55, B8A=0.55, B11=0.2)
MEADOW = make_bands(B02=0.03, B03=0.06, B04=0.03, B08=0.35, B8A=0.4, B11=0.2)
LAKE = make_bands(B02=0.05, B03=0.04, B04=0.03, B08=0.01, B8A=0.01, B11=0.01)
CLEAR = np.array([[4]])


def is_painted(layer, bands, classes=CLEAR):
    return render(layer, bands, classes)[0, 0, 3] == 255


def test_bloom_paints_only_yellow_fields():
    assert is_painted("bloom", RAPESEED)
    assert not is_painted("bloom", MEADOW)
    assert not is_painted("bloom", LAKE)


def test_water_paints_only_water():
    assert is_painted("water", LAKE)
    assert not is_painted("water", MEADOW)


@pytest.mark.parametrize("scene_class", [0, 3, 8, 9, 10, 11])
def test_indexes_skip_clouds_and_snow(scene_class):
    classes = np.array([[scene_class]])
    assert not is_painted("vegetation", MEADOW, classes)
    assert not is_painted("moisture", MEADOW, classes)


def test_color_keeps_clouds():
    assert is_painted("color", MEADOW, np.array([[9]]))


def test_clear_share_ignores_obscured_pixels():
    assert clear_share(np.array([[4, 5], [9, 0]])) == 0.5


def test_bright_ground_is_treated_as_missed_cloud():
    classes = np.array([[5, 5, 11]])
    blue = np.array([[0.05, 0.31, 0.5]])
    assert mark_missed_clouds(classes, blue).tolist() == [[5, 8, 11]]


def test_only_bare_scenes_need_a_cloud_recheck():
    assert may_hide_clouds(np.array([[5, 5, 5, 4]]))
    assert not may_hide_clouds(np.array([[4, 4, 5, 5]]))
    assert not may_hide_clouds(np.array([[11, 11, 11, 5]]))


def test_clearest_scene_is_picked_per_day():
    scenes = [
        {"id": "a", "date": "2026-05-02", "clear": 0.9},
        {"id": "b", "date": "2026-05-01", "clear": 0.85},
        {"id": "c", "date": "2026-05-02", "clear": 1.0},
        {"id": "d", "date": "2026-05-03", "clear": 0.2},
    ]
    assert [scene["id"] for scene in imagery.pick_clearest_per_day(scenes)] == ["b", "c"]


@pytest.mark.parametrize(
    "scene_id, layer", [("../secret", "color"), ("S2A_MSIL2A_1", "color")]
)
def test_unknown_scenes_are_rejected(scene_id, layer):
    with pytest.raises(imagery.NotFound):
        imagery.get_image(scene_id, layer, 58, 25)


def test_oldest_files_are_pruned(tmp_path, monkeypatch):
    monkeypatch.setattr(imagery, "CACHE_DIR", tmp_path)
    for age, name in enumerate(["new", "middle", "old"]):
        (tmp_path / name).write_bytes(b"x" * 10)
        os.utime(tmp_path / name, (1000 - age, 1000 - age))
    imagery.prune_cache(max_bytes=20)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["middle", "new"]


def test_full_queue_is_reported_as_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(imagery, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(imagery, "QUEUE_TIMEOUT_SECONDS", 0.01)
    slots = threading.BoundedSemaphore(1)
    with slots, pytest.raises(imagery.Busy):
        imagery.cached("key", lambda: b"", slots)
    assert imagery.cached("key", lambda: b"ok", slots) == b"ok"


def test_every_layer_has_bands():
    assert set(LAYER_BANDS) == {"color", "vegetation", "moisture", "bloom", "water"}
