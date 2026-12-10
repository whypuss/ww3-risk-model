#!/usr/bin/env python3
"""Strategic Airspace Live Telemetry Fetcher (ADSB.fi primary / OpenSky fallback).

Fetches live visible aircraft counts across four strategic monitoring zones:
- Baltic Sea
- Black Sea
- Persian Gulf
- Taiwan Strait

Designed to run from GitHub Actions (non-Cloudflare ASN) and push into D1
live_feed_snapshots['opensky'] hourly, bypassing Cloudflare Worker ASN blocks
on OpenSky / ADSB.fi.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Tuple

USER_AGENT = "Mozilla/5.0 (compatible; ww3-risk-airspace/1.0)"

ZONES = [
    {"name": "baltic", "lat": 56.5, "lon": 20.0, "dist": 250, "lamin": 53, "lamax": 60, "lomin": 10, "lomax": 30},
    {"name": "black_sea", "lat": 44.0, "lon": 35.0, "dist": 250, "lamin": 41, "lamax": 47, "lomin": 28, "lomax": 42},
    {"name": "persian_gulf", "lat": 27.0, "lon": 52.5, "dist": 250, "lamin": 24, "lamax": 30, "lomin": 48, "lomax": 57},
    {"name": "taiwan_strait", "lat": 24.5, "lon": 119.0, "dist": 180, "lamin": 22, "lamax": 27, "lomin": 117, "lomax": 121},
]


def _fetch_zone_adsbfi(zone: Dict[str, Any], timeout: int = 12) -> Tuple[bool, Dict[str, Any]]:
    url = f"https://opendata.adsb.fi/api/v2/lat/{zone['lat']}/lon/{zone['lon']}/dist/{zone['dist']}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            ac = data.get("aircraft") or data.get("ac") or []
            visible = sum(
                1 for a in ac if isinstance(a, dict) and (a.get("lat") is not None and a.get("lon") is not None)
            )
            if visible == 0 and isinstance(data.get("resultCount"), int) and data["resultCount"] > 0:
                visible = int(data["resultCount"])
            return True, {"visible": visible}
    except Exception as e:
        return False, {"error": str(e), "visible": 0}


def _fetch_zone_opensky(zone: Dict[str, Any], timeout: int = 10) -> Tuple[bool, Dict[str, Any]]:
    url = (
        f"https://opensky-network.org/api/states/all"
        f"?lamin={zone['lamin']}&lamax={zone['lamax']}&lomin={zone['lomin']}&lomax={zone['lomax']}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            states = data.get("states") or []
            visible = sum(1 for s in states if len(s) > 6 and s[5] is not None and s[6] is not None)
            return True, {"visible": visible}
    except Exception as e:
        return False, {"error": str(e), "visible": 0}


def fetch_airspace_snapshot() -> Dict[str, Any]:
    """Fetch visible aircraft counts across all 4 strategic zones (respecting 1 req/s on ADSB.fi)."""
    boxes: Dict[str, Dict[str, Any]] = {}
    total_visible = 0
    ok_count = 0
    source_used = "adsb.fi"

    for idx, z in enumerate(ZONES):
        if idx > 0:
            time.sleep(1.15)
        ok, res = _fetch_zone_adsbfi(z)
        if not ok:
            ok2, res2 = _fetch_zone_opensky(z)
            if ok2:
                ok, res = ok2, res2
                source_used = "mixed"
        boxes[z["name"]] = res
        if ok:
            ok_count += 1
            total_visible += int(res.get("visible", 0))

    # Preserve canonical zone order
    ordered_boxes = {z["name"]: boxes[z["name"]] for z in ZONES}
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "fetched_at": fetched_at,
        "status": "ok" if ok_count > 0 else "error",
        "source": source_used,
        "zones_ok": ok_count,
        "total_visible": total_visible,
        "boxes": ordered_boxes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch strategic airspace aircraft counts via ADSB.fi")
    parser.add_argument("--output", type=str, default="data/airspace_latest.json")
    args = parser.parse_args()

    snap = fetch_airspace_snapshot()
    out_p = Path(args.output)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Airspace snapshot ({snap['source']}): status={snap['status']} | zones_ok={snap['zones_ok']}/4 "
        f"| total_visible={snap['total_visible']} | boxes={ {k: v.get('visible', 0) for k, v in snap['boxes'].items()} }"
    )


if __name__ == "__main__":
    main()
