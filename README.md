# afterbefore.pl on one map

![](ss.png)

## How to run

Put `scrape.py` and `index.html` in one folder.

```
python3 scrape.py                    # ~10 min the first time (polite 0.4 s delay)
python3 -m http.server 8000          # then open http://localhost:8000
```

Opening `index.html` straight from disk also works, but OpenStreetMap may refuse
tiles to pages with no referrer. If the map is blank, switch to "Carto Voyager"
in the layer menu or use the local server.

## Options

| flag | what it does |
|---|---|
| `--html-fallback` | for posts with no map found via the API, look for MapPress data inside the post page |
| `--download-images` | save every photo to `images/` so it works offline and doesn't hotlink |
| `--refresh` | ignore `cache/maps/` and rescan all map ids |
| `--max-misses N` | stop scanning after N missing map ids in a row (default 300) |
| `--delay S` | seconds between requests (default 0.4) |

## How it works

- `/?rest_route=/wp/v2/posts`: titles, links, dates and post HTML. The slider is
  `<img class='wpw-auto-init-ba' src=THEN data-pic=NOW>`.
- `/?rest_route=/mapp/v1/maps/<id>`: one MapPress map. `oid` is the post id and
  `pois[].point` holds lat/lng. The map list endpoint isn't public, so ids are
  scanned upward until a long run of misses. Found maps are cached in `cache/maps/`,
  so a rerun only asks for new ids.
- Output: `data.geojson`, `data.js` (the same data, loadable from `file://`) and
  `missing.txt` (posts that ended up without coordinates).

Yellow dots are maps with no pin, placed at the map's centre, so they're approximate.

Sidebar: shows the 40 photos nearest the map centre and updates as you pan. Supports
a title filter (accent-insensitive, so `zabianka` matches `Żabianka`), a city filter
and "Near me".
