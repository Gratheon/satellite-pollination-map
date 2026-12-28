## gratheon/satellite-pollination-map
Satellite imagery proxy for the web-app. For an apiary location it lists cloudless Sentinel-2 scenes of the last year and renders map layers within 3 km.

No API keys are needed: source files are read from [Microsoft Planetary Computer](https://planetarycomputer.microsoft.com/dataset/sentinel-2-l2a).

## URLs
- Dev: http://localhost:9500
- Prod: https://satellite.gratheon.com

## API
- `GET /scenes?lat=58.357&lng=26.296` - image bounds, layer color scales and scenes that are at least 80% clear around the apiary
- `GET /images/{sceneId}/{layer}.png?lat=58.357&lng=26.296` - layer image, only for scenes from the list above
- `GET /health`

| Layer | Meaning | Source |
| --- | --- | --- |
| `color` | natural colors | B04, B03, B02 |
| `vegetation` | plant density | NDVI |
| `moisture` | water in plants | NDMI |
| `bloom` | yellow blooming fields, such as rapeseed | B02, B03, B04, B08 thresholds |
| `water` | open water | NDWI |

Coordinates are rounded to 3 decimals. Results are cached in `CACHE_DIR` (`./cache` by default): scene lists for 6 hours, images until the cache exceeds `MAX_CACHE_MB` (2048 by default), then the oldest files are removed. After changing colors in `layers.py`, delete `cache/images`.

The `bloom` thresholds were checked on one location in Estonia (58.357, 26.296) on 2026-05-23: 93% of declared winter rapeseed area was detected and 0.1% of other fields.

## Architecture
```mermaid
flowchart LR
	web-app --> proxy[satellite-pollination-map :9500]
	proxy -- scene search --> stac[Planetary Computer catalog]
	proxy -- only the needed part of each file --> cog[Sentinel-2 files]
	proxy --> cache[(disk cache)]
```

## Development
```
docker compose -f docker-compose.dev.yml up
```
or natively with Python 3.12:
```
pip install -r requirements.txt pytest
python proxy.py
pytest test_layers.py
```

## Legacy
`server.py` and the notebooks are the 2023 hackathon crop classifier. They are not used by the proxy.
