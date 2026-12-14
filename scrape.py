#!/usr/bin/env python3
"""Collect every afterbefore.pl photo + its map location into one GeoJSON file.

Where the data comes from (all public WordPress REST endpoints):
  /?rest_route=/wp/v2/posts          post title, link, date, HTML (holds the then/now image URLs)
  /?rest_route=/wp/v2/categories     category names (Gdańsk, Gdynia, ...)
  /?rest_route=/mapp/v1/maps/<id>    one MapPress map: "oid" = post id, "pois" = lat/lng points

The map *list* endpoint is not public, so map ids are scanned one by one until a
long run of misses. Hits are cached in cache/maps/, so reruns only ask for new ids.

Writes, next to this script (or --out):
  data.geojson   one Point feature per map POI
  data.js        same data as `window.AB_DATA = ...` so index.html also works from file://
  missing.txt    posts that ended up without any location

Standard library only.
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "afterbefore-personal-map/1.0 (private, non-public use)"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Client:
    def __init__(self, base, delay):
        self.base = base.rstrip("/")
        self.delay = delay
        self._last = 0.0

    def rest(self, route, **params):
        q = {"rest_route": route, **params}
        return f"{self.base}/?{urllib.parse.urlencode(q, safe='/,')}"

    def get(self, url, binary=False):
        """Return (status, headers, body). status None = network failure after retries."""
        attempt = 0
        while True:
            attempt += 1
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*" if binary else "application/json, text/html"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                body = e.read() if e.fp else b""
                if e.code == 429 and attempt <= 5:
                    pause = int(e.headers.get("Retry-After", "0") or 0) or 10 * attempt
                    log(f"  rate limited, sleeping {pause}s")
                    time.sleep(pause)
                    continue
                if e.code >= 500 and attempt <= 1:
                    time.sleep(2)
                    continue
                return e.code, e.headers, body
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt <= 3:
                    time.sleep(3 * attempt)
                    continue
                log(f"  network error for {url}: {e}")
                return None, {}, b""


def paginate(c, route, fields):
    out, page = [], 1
    while True:
        st, h, body = c.get(c.rest(route, per_page=100, page=page, _fields=fields))
        if st == 400 and page > 1:  # rest_post_invalid_page_number
            break
        if st != 200:
            sys.exit(f"{route} page {page}: HTTP {st}\n{body[:300]!r}")
        batch = json.loads(body)
        if not batch:
            break
        out += batch
        total = h.get("X-WP-TotalPages")
        log(f"  {route}: page {page}/{total or '?'} ({len(out)} so far)")
        if total and page >= int(total):
            break
        page += 1
    return out


# ---------------------------------------------------------------- maps

def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).replace("\xa0", " ").strip()


def normalize_map(m):
    """MapPress map JSON -> dict(oid, otype, title, points) or None if it isn't a map."""
    if isinstance(m, dict) and "pois" not in m and isinstance(m.get("map"), dict):
        m = m["map"]
    if not isinstance(m, dict) or ("code" in m and "message" in m):
        return None
    if not any(k in m for k in ("pois", "center", "oid")):
        return None
    pts = []
    for p in m.get("pois") or []:
        pt = (p or {}).get("point") or {}
        try:
            lat, lng = float(pt["lat"]), float(pt["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        label = strip_tags(p.get("title")) or strip_tags(p.get("body"))
        pts.append({"lat": lat, "lng": lng, "label": label, "approx": False})
    if not pts and isinstance(m.get("center"), dict):
        try:  # map with no pin: fall back to its centre, flagged as approximate
            pts.append({"lat": float(m["center"]["lat"]), "lng": float(m["center"]["lng"]), "label": "", "approx": True})
        except (KeyError, TypeError, ValueError):
            pass
    try:
        oid = int(m.get("oid") or 0)
    except (TypeError, ValueError):
        oid = 0
    return {"oid": oid, "otype": m.get("otype") or "", "title": m.get("title") or "", "points": pts}


def scan_maps(c, cache_dir, max_id, max_misses, refresh):
    os.makedirs(cache_dir, exist_ok=True)
    hits_cached = set() if refresh else {int(f[:-5]) for f in os.listdir(cache_dir) if f.endswith(".json") and f[:-5].isdigit()}
    highest_known = max(hits_cached, default=0)
    maps, misses, errors, mid = {}, 0, [], 0
    while mid < max_id:
        mid += 1
        hit_path = os.path.join(cache_dir, f"{mid}.json")
        miss_path = os.path.join(cache_dir, f"{mid}.miss")
        if mid in hits_cached:
            with open(hit_path, encoding="utf-8") as fh:
                maps[mid] = normalize_map(json.load(fh))
            misses = 0
            continue
        if not refresh and mid < highest_known and os.path.exists(miss_path):
            continue
        st, _, body = c.get(c.rest(f"/mapp/v1/maps/{mid}"))
        m = None
        if st == 200:
            try:
                raw = json.loads(body)
                m = normalize_map(raw)
            except ValueError:
                pass
        if m is not None:
            with open(hit_path, "w", encoding="utf-8") as fh:
                json.dump(raw, fh, ensure_ascii=False)
            maps[mid] = m
            misses = 0
        else:
            if st is None or st >= 500:
                errors.append((mid, st))
            if st is not None:
                open(miss_path, "w").close()
            misses += 1
        if mid % 50 == 0:
            log(f"  maps: checked up to id {mid}, {len(maps)} found")
        if misses >= max_misses and mid >= highest_known:
            break
    log(f"  maps: stopped at id {mid} after {misses} misses in a row; {len(maps)} maps found")
    if errors:
        log(f"  maps: {len(errors)} ids answered with a server error/no response (treated as missing), e.g. {errors[:5]}")
    return maps


# ---------------------------------------------------------------- posts

TAG_RE = re.compile(r"<[a-zA-Z][^>]*>", re.S)
ATTR_RE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def extract_images(content):
    """Before/after widget: <img class='wpw-auto-init-ba' src=THEN data-pic=NOW>."""
    pairs, imgs = [], []
    for tag in TAG_RE.findall(content or ""):
        attrs = {k.lower(): html.unescape(a or b) for k, a, b in ATTR_RE.findall(tag)}
        if attrs.get("data-pic") and attrs.get("src"):
            pairs.append({"then": attrs["src"], "now": attrs["data-pic"]})
        elif tag[:4].lower() == "<img" and attrs.get("src") and "/wp-content/uploads/" in attrs["src"]:
            if attrs["src"] not in imgs:
                imgs.append(attrs["src"])
    return pairs, imgs


POINT_RE = re.compile(r'"point"\s*:\s*\{\s*"lat"\s*:\s*"?(-?\d+(?:\.\d+)?)"?\s*,\s*"lng"\s*:\s*"?(-?\d+(?:\.\d+)?)"?')
MAPID_RE = re.compile(r"""(?:data-mapid|"mapid"|mapid)\s*[:=]\s*["']?(\d+)""")


def points_from_post_page(c, post_id, maps_by_id):
    """Fallback: look for MapPress data inlined in the rendered post page."""
    st, _, body = c.get(f"{c.base}/?p={post_id}")
    if st != 200:
        return []
    text = body.decode("utf-8", "replace").replace('\\"', '"').replace("&quot;", '"')
    pts = [{"lat": float(a), "lng": float(b), "label": "", "approx": False} for a, b in POINT_RE.findall(text)]
    if pts:
        return pts
    for mid in {int(x) for x in MAPID_RE.findall(text)}:
        if mid in maps_by_id:
            pts += maps_by_id[mid]["points"]
            continue
        st, _, b = c.get(c.rest(f"/mapp/v1/maps/{mid}"))
        if st == 200:
            try:
                m = normalize_map(json.loads(b))
            except ValueError:
                m = None
            if m:
                pts += m["points"]
    return pts


# ---------------------------------------------------------------- images

def localize_images(c, features, out_dir):
    img_dir = os.path.join(out_dir, "images")
    os.makedirs(img_dir, exist_ok=True)
    done = {}

    def local(url):
        if url in done:
            return done[url]
        path = urllib.parse.urlparse(url).path
        name = path.split("/wp-content/uploads/", 1)[-1].strip("/").replace("/", "_") or "img"
        name = re.sub(r"[^\w.\-]", "_", name)
        dest = os.path.join(img_dir, name)
        if not os.path.exists(dest):
            st, _, body = c.get(url, binary=True)
            if st != 200 or not body:
                log(f"  image failed ({st}): {url}")
                done[url] = url
                return url
            with open(dest, "wb") as fh:
                fh.write(body)
        done[url] = f"images/{name}"
        return done[url]

    for i, f in enumerate(features, 1):
        p = f["properties"]
        p["pairs"] = [{"then": local(x["then"]), "now": local(x["now"])} for x in p["pairs"]]
        p["images"] = [local(u) for u in p["images"]]
        if i % 25 == 0:
            log(f"  images: {i}/{len(features)} features")


# ---------------------------------------------------------------- main

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="https://afterbefore.pl")
    ap.add_argument("--out", default=here, help="output folder (default: this script's folder)")
    ap.add_argument("--delay", type=float, default=0.4, help="seconds between requests (be nice)")
    ap.add_argument("--max-id", type=int, default=6000, help="never scan map ids above this")
    ap.add_argument("--max-misses", type=int, default=300, help="stop after this many missing map ids in a row")
    ap.add_argument("--refresh", action="store_true", help="ignore the map cache and rescan everything")
    ap.add_argument("--html-fallback", action="store_true", help="for posts with no map found, scan the post page itself")
    ap.add_argument("--download-images", action="store_true", help="save all photos under images/ for offline use")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    c = Client(args.base, args.delay)

    log("1/4 posts and categories")
    posts = paginate(c, "/wp/v2/posts", "id,link,title,content,date,categories")
    cats = {x["id"]: html.unescape(x["name"]) for x in paginate(c, "/wp/v2/categories", "id,name")}
    by_id = {p["id"]: p for p in posts}

    log("2/4 maps")
    maps = scan_maps(c, os.path.join(args.out, "cache", "maps"), args.max_id, args.max_misses, args.refresh)

    points = {}  # post id -> list of (map id, point)
    orphan_maps = 0
    for mid, m in sorted(maps.items()):
        if m["oid"] in by_id:
            points.setdefault(m["oid"], []).extend((mid, pt) for pt in m["points"])
        else:
            orphan_maps += 1

    without = [pid for pid in by_id if not points.get(pid)]
    if args.html_fallback and without:
        log(f"3/4 html fallback for {len(without)} posts without a map")
        for i, pid in enumerate(without, 1):
            pts = points_from_post_page(c, pid, maps)
            if pts:
                points[pid] = [(None, pt) for pt in pts]
            if i % 25 == 0:
                log(f"  fallback: {i}/{len(without)}")
    else:
        log("3/4 html fallback skipped")

    features = []
    for pid, plist in points.items():
        post = by_id[pid]
        pairs, imgs = extract_images(post.get("content", {}).get("rendered", ""))
        seen = set()
        for mid, pt in plist:
            key = (round(pt["lat"], 6), round(pt["lng"], 6))
            if key in seen:
                continue
            seen.add(key)
            features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [pt["lng"], pt["lat"]]},
                "properties": {
                    "post_id": pid,
                    "map_id": mid,
                    "title": html.unescape(post["title"]["rendered"]).strip(),
                    "link": post["link"],
                    "date": (post.get("date") or "")[:10],
                    "categories": [cats.get(cid, str(cid)) for cid in post.get("categories", [])],
                    "label": pt["label"],
                    "approx": pt["approx"],
                    "pairs": pairs,
                    "images": [] if pairs else imgs,
                },
            })

    if args.download_images:
        log("4/4 downloading images")
        localize_images(c, features, args.out)
    else:
        log("4/4 image download skipped (photos load from afterbefore.pl)")

    fc = {"type": "FeatureCollection", "generated": time.strftime("%Y-%m-%d %H:%M"), "features": features}
    with open(os.path.join(args.out, "data.geojson"), "w", encoding="utf-8") as fh:
        json.dump(fc, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(args.out, "data.js"), "w", encoding="utf-8") as fh:
        fh.write("window.AB_DATA = ")
        json.dump(fc, fh, ensure_ascii=False)
        fh.write(";\n")

    missing = [by_id[pid] for pid in by_id if not points.get(pid)]
    with open(os.path.join(args.out, "missing.txt"), "w", encoding="utf-8") as fh:
        for p in missing:
            fh.write(f"{p['id']}\t{html.unescape(p['title']['rendered'])}\t{p['link']}\n")

    located = len(points)
    log("")
    log(f"posts: {len(posts)}   with location: {located}   without: {len(missing)} (see missing.txt)")
    log(f"maps found: {len(maps)}   not tied to a post: {orphan_maps}   map points written: {len(features)}")
    log(f"no slider found in {sum(1 for f in features if not f['properties']['pairs'])} points (single images shown instead)")
    log("done -> data.geojson / data.js; open index.html")


if __name__ == "__main__":
    main()
