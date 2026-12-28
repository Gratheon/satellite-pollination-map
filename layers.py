import numpy as np

NO_DATA, SATURATED, SHADOW, VEGETATION = 0, 1, 3, 4
CLOUD_MEDIUM, CLOUD_HIGH, CIRRUS, SNOW = 8, 9, 10, 11
OBSCURED = [NO_DATA, SATURATED, SHADOW, CLOUD_MEDIUM, CLOUD_HIGH, CIRRUS]

CLOUD_BLUE_REFLECTANCE = 0.2

TRUE_COLOR_GAIN = 4.5
TRUE_COLOR_GAMMA = 1.4


def normalized_difference(a, b):
    total = a + b
    return np.divide(a - b, total, out=np.zeros_like(total), where=total > 0)


def vegetation(bands):
    return normalized_difference(bands["B08"], bands["B04"])


def moisture(bands):
    return normalized_difference(bands["B8A"], bands["B11"])


def water(bands):
    index = normalized_difference(bands["B03"], bands["B08"])
    return np.where(index > 0, index, np.nan)


def yellow_bloom(bands):
    brightness = bands["B08"] * (bands["B04"] + bands["B03"])
    yellowness = normalized_difference(bands["B03"], bands["B02"])
    is_yellow_crop = (vegetation(bands) > 0.3) & (yellowness > 0.35)
    return np.where(is_yellow_crop & (brightness > 0.075), brightness, np.nan)


INDEX_LAYERS = {
    "vegetation": {
        "bands": ["B04", "B08"],
        "compute": vegetation,
        "stops": [
            [0.0, "#a0673a"],
            [0.25, "#e6cf7a"],
            [0.5, "#a6d96a"],
            [0.7, "#3f9f48"],
            [0.9, "#00532b"],
        ],
    },
    "moisture": {
        "bands": ["B8A", "B11"],
        "compute": moisture,
        "stops": [
            [-0.25, "#b2182b"],
            [-0.05, "#f4a261"],
            [0.1, "#fdf3c0"],
            [0.3, "#74b9e0"],
            [0.6, "#14509b"],
        ],
    },
    "bloom": {
        "bands": ["B02", "B03", "B04", "B08"],
        "compute": yellow_bloom,
        "stops": [[0.075, "#ffe95c"], [0.11, "#ffc400"], [0.15, "#ff7b00"]],
    },
    "water": {
        "bands": ["B03", "B08"],
        "compute": water,
        "stops": [[0.0, "#58b7ff"], [0.6, "#0039b3"]],
    },
}

LAYER_BANDS = {
    "color": ["B02", "B03", "B04"],
    **{name: layer["bands"] for name, layer in INDEX_LAYERS.items()},
}


def describe_layers():
    return [{"id": "color", "stops": []}] + [
        {"id": name, "stops": layer["stops"]} for name, layer in INDEX_LAYERS.items()
    ]


def hex_to_rgb(color):
    return [int(color[start : start + 2], 16) for start in (1, 3, 5)]


def colorize(index, stops):
    values = [value for value, _ in stops]
    colors = np.array([hex_to_rgb(color) for _, color in stops])
    filled = np.nan_to_num(index, nan=values[0])
    return np.stack(
        [np.interp(filled, values, colors[:, channel]) for channel in range(3)], axis=-1
    )


def render(layer, bands, classes):
    if layer == "color":
        rgb = np.stack([bands["B04"], bands["B03"], bands["B02"]], axis=-1)
        rgb = np.clip(rgb * TRUE_COLOR_GAIN, 0, 1) ** (1 / TRUE_COLOR_GAMMA) * 255
        visible = classes != NO_DATA
    else:
        index = INDEX_LAYERS[layer]["compute"](bands)
        rgb = colorize(index, INDEX_LAYERS[layer]["stops"])
        visible = ~np.isin(classes, OBSCURED + [SNOW]) & ~np.isnan(index)
    alpha = np.where(visible, 255, 0)
    return np.dstack([rgb, alpha]).round().astype(np.uint8)


def mark_missed_clouds(classes, blue):
    missed = (blue > CLOUD_BLUE_REFLECTANCE) & ~np.isin(classes, OBSCURED + [SNOW])
    return np.where(missed, CLOUD_MEDIUM, classes)


def may_hide_clouds(classes):
    return bool(np.isin(classes, [VEGETATION, SNOW]).mean() < 0.4)


def snow_share(classes):
    return float((classes == SNOW).mean())


def clear_share(classes):
    return float(1 - np.isin(classes, OBSCURED).mean())
