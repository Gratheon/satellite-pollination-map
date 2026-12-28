import io
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "20")
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "2")

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

from layers import (
    LAYER_BANDS,
    clear_share,
    describe_layers,
    mark_missed_clouds,
    may_hide_clouds,
    render,
    snow_share,
)

CATALOG = "https://planetarycomputer.microsoft.com/api"
COLLECTION = "sentinel-2-l2a"
SCENE_ID = re.compile(r"S2[A-D]_MSIL2A_\d{8}T\d{6}_R\d{3}_T\w{5}_\d{8}T\d{6}")

RADIUS_METERS = 3000
METERS_PER_DEGREE = 111_320
IMAGE_SIZE = 600
PREVIEW_SIZE = 75
PREVIEW_OVERVIEW = 2
HISTORY_DAYS = 365
MAX_SCENE_CLOUDS = 80
MIN_CLEAR_SHARE = 0.8
MAX_FAILED_SHARE = 0.05
SCENES_TTL_SECONDS = 6 * 3600
REFLECTANCE_OFFSET = 1000
REFLECTANCE_SCALE = 10000

MAX_SCENE_SEARCHES = 3
MAX_IMAGE_RENDERS = 6
QUEUE_TIMEOUT_SECONDS = 30
MAX_CACHE_BYTES = int(os.environ.get("MAX_CACHE_MB", "2048")) * 1024 * 1024
PRUNE_INTERVAL_SECONDS = 600

CACHE_DIR = Path(os.environ.get("CACHE_DIR", Path(__file__).parent / "cache"))

scene_readers = ThreadPoolExecutor(16)
image_readers = ThreadPoolExecutor(16)
token_lock = threading.Lock()
key_locks = [threading.Lock() for _ in range(256)]
scene_slots = threading.BoundedSemaphore(MAX_SCENE_SEARCHES)
image_slots = threading.BoundedSemaphore(MAX_IMAGE_RENDERS)
token = {"value": "", "expires": 0}


class NotFound(Exception):
    pass


class Busy(Exception):
    pass


def fetch_json(url, body=None):
    request = Request(
        url,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def get_token():
    with token_lock:
        if token["expires"] < time.time() + 300:
            fresh = fetch_json(f"{CATALOG}/sas/v1/token/{COLLECTION}")
            expiry = datetime.fromisoformat(fresh["msft:expiry"].replace("Z", "+00:00"))
            token.update(value=fresh["token"], expires=expiry.timestamp())
        return token["value"]


def snap(value):
    return round(value, 3)


def get_bounds(lat, lng):
    d_lat = RADIUS_METERS / METERS_PER_DEGREE
    d_lng = d_lat / math.cos(math.radians(lat))
    return lng - d_lng, lat - d_lat, lng + d_lng, lat + d_lat


def read_band(href, bounds, size, resampling, **options):
    target = transform_bounds("EPSG:4326", "EPSG:3857", *bounds)
    with rasterio.open(f"{href}?{get_token()}", **options) as source:
        with WarpedVRT(
            source,
            crs="EPSG:3857",
            transform=from_bounds(*target, size, size),
            width=size,
            height=size,
            resampling=resampling,
        ) as warped:
            return warped.read(1)


def read_reflectance(href, bounds, size, **options):
    values = read_band(href, bounds, size, Resampling.bilinear, **options)
    values = values.astype(np.float32)
    return np.clip((values - REFLECTANCE_OFFSET) / REFLECTANCE_SCALE, 0, None)


def lock_for(key):
    return key_locks[hash(key) % len(key_locks)]


@contextmanager
def held(lock):
    if not lock.acquire(timeout=QUEUE_TIMEOUT_SECONDS):
        raise Busy()
    try:
        yield
    finally:
        lock.release()


def prune_cache(max_bytes=MAX_CACHE_BYTES):
    files = [(path, path.stat()) for path in CACHE_DIR.rglob("*") if path.is_file()]
    total = sum(stat.st_size for _, stat in files)
    for path, stat in sorted(files, key=lambda file: file[1].st_mtime):
        if total <= max_bytes:
            break
        path.unlink(missing_ok=True)
        total -= stat.st_size


def keep_cache_small():
    while True:
        try:
            prune_cache()
        except OSError as error:
            print(f"Cache cleanup failed: {error}", flush=True)
        time.sleep(PRUNE_INTERVAL_SECONDS)


def cached(key, produce, slots, ttl=None):
    path = CACHE_DIR / key

    def is_fresh():
        return path.exists() and (
            ttl is None or time.time() - path.stat().st_mtime < ttl
        )

    with held(lock_for(key)):
        if not is_fresh():
            with held(slots):
                content = produce()
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".partial")
            partial.write_bytes(content)
            partial.replace(path)
            return content
        return path.read_bytes()


def search_scenes(lat, lng):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=HISTORY_DAYS)
    return fetch_json(
        f"{CATALOG}/stac/v1/search",
        {
            "collections": [COLLECTION],
            "intersects": {"type": "Point", "coordinates": [lng, lat]},
            "datetime": f"{since:%Y-%m-%dT%H:%M:%SZ}/{now:%Y-%m-%dT%H:%M:%SZ}",
            "query": {"eo:cloud_cover": {"lt": MAX_SCENE_CLOUDS}},
            "limit": 500,
        },
    )["features"]


def pick_clearest_per_day(scenes):
    by_date = {}
    for scene in scenes:
        best = by_date.get(scene["date"])
        if best is None or scene["clear"] > best["clear"]:
            by_date[scene["date"]] = scene
    return sorted(
        (scene for scene in by_date.values() if scene["clear"] >= MIN_CLEAR_SHARE),
        key=lambda scene: scene["date"],
    )


def get_scenes(lat, lng):
    lat, lng = snap(lat), snap(lng)
    bounds = get_bounds(lat, lng)

    def measure(item):
        try:
            classes = read_band(
                item["assets"]["SCL"]["href"], bounds, PREVIEW_SIZE, Resampling.nearest
            )
            if clear_share(classes) >= MIN_CLEAR_SHARE and may_hide_clouds(classes):
                blue = read_reflectance(
                    item["assets"]["B02"]["href"],
                    bounds,
                    PREVIEW_SIZE,
                    overview_level=PREVIEW_OVERVIEW,
                )
                classes = mark_missed_clouds(classes, blue)
        except rasterio.errors.RasterioError as error:
            print(f"Skipping {item['id']}: {type(error).__name__}", flush=True)
            return None
        return {
            "id": item["id"],
            "date": item["properties"]["datetime"][:10],
            "clear": round(clear_share(classes), 3),
            "snow": round(snow_share(classes), 3),
        }

    def produce():
        items = search_scenes(lat, lng)
        measured = [scene for scene in scene_readers.map(measure, items) if scene]
        failed = len(items) - len(measured)
        if failed > len(items) * MAX_FAILED_SHARE:
            raise RuntimeError(f"{failed} of {len(items)} scenes could not be read")
        west, south, east, north = bounds
        return json.dumps(
            {
                "bounds": [[south, west], [north, east]],
                "layers": describe_layers(),
                "scenes": pick_clearest_per_day(measured),
            }
        ).encode()

    return cached(f"scenes/{lat}_{lng}.json", produce, scene_slots, SCENES_TTL_SECONDS)


def get_image(scene_id, layer, lat, lng):
    if layer not in LAYER_BANDS or not SCENE_ID.fullmatch(scene_id):
        raise NotFound()
    lat, lng = snap(lat), snap(lng)
    listed = json.loads(get_scenes(lat, lng))["scenes"]
    if scene_id not in {scene["id"] for scene in listed}:
        raise NotFound()

    def produce():
        item = fetch_json(f"{CATALOG}/stac/v1/collections/{COLLECTION}/items/{scene_id}")
        bounds = get_bounds(lat, lng)
        classes = image_readers.submit(
            read_band, item["assets"]["SCL"]["href"], bounds, IMAGE_SIZE, Resampling.nearest
        )
        pending = {
            band: image_readers.submit(
                read_reflectance, item["assets"][band]["href"], bounds, IMAGE_SIZE
            )
            for band in {"B02", *LAYER_BANDS[layer]}
        }
        bands = {band: future.result() for band, future in pending.items()}
        clouds = mark_missed_clouds(classes.result(), bands["B02"])
        output = io.BytesIO()
        Image.fromarray(render(layer, bands, clouds)).save(output, "PNG")
        return output.getvalue()

    return cached(f"images/{lat}_{lng}/{scene_id}_{layer}.png", produce, image_slots)
