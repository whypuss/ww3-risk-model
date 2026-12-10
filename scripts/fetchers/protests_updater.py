#!/usr/bin/env python3
"""Automated Global Protest Activity Updater via GDELT 2.0 Events GCS Feed.

Samples recent 15-minute GDELT 2.0 static export ZIP files over the past 24 hours
from Google Cloud Storage (zero API key, zero 429 rate-limit) to aggregate:
- Global protest & demonstration events (CAMEO EventRootCode == '14')
- Country-level severity tiers, verified media source links, and top hotspots
- Regional armed-conflict flashpoint event telemetry (RootCodes 18, 19, 20)

Outputs to data/protests_snapshot.json while preserving existing snapshot if
upstream is completely unreachable or yields zero valid countries.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

USER_AGENT = "Mozilla/5.0 (compatible; ww3-risk-protests-updater/1.0)"
GDELT_V2_LASTUPDATE_URL = "https://storage.googleapis.com/data.gdeltproject.org/gdeltv2/lastupdate.txt"
GDELT_V2_GCS_PREFIX = "https://storage.googleapis.com/data.gdeltproject.org/"

# FIPS 10-4 country code (used by GDELT ActionGeo_CountryCode) -> (Chinese name, region, flag)
FIPS_COUNTRY_MAP: Dict[str, Tuple[str, str, str]] = {
    # 歐洲
    "FR": ("法國", "歐洲", "🇫🇷"),
    "IT": ("意大利", "歐洲", "🇮🇹"),
    "GM": ("德國", "歐洲", "🇩🇪"),
    "UK": ("英國", "歐洲", "🇬🇧"),
    "SP": ("西班牙", "歐洲", "🇪🇸"),
    "BE": ("比利時", "歐洲", "🇧🇪"),
    "PO": ("葡萄牙", "歐洲", "🇵🇹"),
    "GR": ("希臘", "歐洲", "🇬🇷"),
    "RI": ("塞爾維亞", "歐洲", "🇷🇸"),
    "AL": ("阿爾巴尼亞", "歐洲", "🇦🇱"),
    "AU": ("奧地利", "歐洲", "🇦🇹"),
    "SZ": ("瑞士", "歐洲", "🇨🇭"),
    "EI": ("愛爾蘭", "歐洲", "🇮🇪"),
    "PL": ("波蘭", "歐洲", "🇵🇱"),
    "NL": ("荷蘭", "歐洲", "🇳🇱"),
    "SW": ("瑞典", "歐洲", "🇸🇪"),
    "NO": ("挪威", "歐洲", "🇳🇴"),
    "DA": ("丹麥", "歐洲", "🇩🇰"),
    "FI": ("芬蘭", "歐洲", "🇫🇮"),
    "RO": ("羅馬尼亞", "歐洲", "🇷🇴"),
    "HU": ("匈牙利", "歐洲", "🇭🇺"),
    "EZ": ("捷克", "歐洲", "🇨🇿"),
    "LO": ("斯洛伐克", "歐洲", "🇸🇰"),
    "BU": ("保加利亞", "歐洲", "🇧🇬"),
    "HR": ("克羅地亞", "歐洲", "🇭🇷"),
    "BK": ("波士尼亞", "歐洲", "🇧🇦"),
    "GG": ("喬治亞", "歐洲", "🇬🇪"),
    "UP": ("烏克蘭", "歐洲", "🇺🇦"),
    "RS": ("俄羅斯", "歐洲", "🇷🇺"),
    "BO": ("白俄羅斯", "歐洲", "🇧🇾"),
    "MD": ("摩爾多瓦", "歐洲", "🇲🇩"),
    "AM": ("亞美尼亞", "歐洲", "🇦🇲"),
    # 美洲
    "US": ("美國", "美洲", "🇺🇸"),
    "CA": ("加拿大", "美洲", "🇨🇦"),
    "MX": ("墨西哥", "美洲", "🇲🇽"),
    "BR": ("巴西", "美洲", "🇧🇷"),
    "AR": ("阿根廷", "美洲", "🇦🇷"),
    "PE": ("秘魯", "美洲", "🇵🇪"),
    "CO": ("哥倫比亞", "美洲", "🇨🇴"),
    "CI": ("智利", "美洲", "🇨🇱"),
    "VE": ("委內瑞拉", "美洲", "🇻🇪"),
    "CU": ("古巴", "美洲", "🇨🇺"),
    "EC": ("厄瓜多爾", "美洲", "🇪🇨"),
    "BL": ("玻利維亞", "美洲", "🇧🇴"),
    "HA": ("海地", "美洲", "🇭🇹"),
    "GT": ("危地馬拉", "美洲", "🇬🇹"),
    "PM": ("巴拿馬", "美洲", "🇵🇦"),
    "UY": ("烏拉圭", "美洲", "🇺🇾"),
    "PA": ("巴拉圭", "美洲", "🇵🇾"),
    # 亞洲／中東
    "IN": ("印度", "亞洲/中東", "🇮🇳"),
    "CH": ("中國", "亞洲/中東", "🇨🇳"),
    "TW": ("台灣", "亞洲/中東", "🇹🇼"),
    "HK": ("香港", "亞洲/中東", "🇭🇰"),
    "JA": ("日本", "亞洲/中東", "🇯🇵"),
    "KS": ("南韓", "亞洲/中東", "🇰🇷"),
    "ID": ("印尼", "亞洲/中東", "🇮🇩"),
    "RP": ("菲律賓", "亞洲/中東", "🇵🇭"),
    "TH": ("泰國", "亞洲/中東", "🇹🇭"),
    "MY": ("馬來西亞", "亞洲/中東", "🇲🇾"),
    "VM": ("越南", "亞洲/中東", "🇻🇳"),
    "BM": ("緬甸", "亞洲/中東", "🇲🇲"),
    "PK": ("巴基斯坦", "亞洲/中東", "🇵🇰"),
    "BG": ("孟加拉", "亞洲/中東", "🇧🇩"),
    "NP": ("尼泊爾", "亞洲/中東", "🇳🇵"),
    "CE": ("斯里蘭卡", "亞洲/中東", "🇱🇰"),
    "AS": ("澳洲", "亞洲/中東", "🇦🇺"),
    "NZ": ("紐西蘭", "亞洲/中東", "🇳🇿"),
    "IS": ("以色列", "亞洲/中東", "🇮🇱"),
    "WE": ("巴勒斯坦（約旦河西岸）", "亞洲/中東", "🇵🇸"),
    "GZ": ("加沙地帶", "亞洲/中東", "🇵🇸"),
    "IR": ("伊朗", "亞洲/中東", "🇮🇷"),
    "IZ": ("伊拉克", "亞洲/中東", "🇮🇶"),
    "LE": ("黎巴嫩", "亞洲/中東", "🇱🇧"),
    "SY": ("敘利亞", "亞洲/中東", "🇸🇾"),
    "TU": ("土耳其", "亞洲/中東", "🇹🇷"),
    "JO": ("約旦", "亞洲/中東", "🇯🇴"),
    "YM": ("葉門", "亞洲/中東", "🇾🇪"),
    "SA": ("沙烏地阿拉伯", "亞洲/中東", "🇸🇦"),
    "AF": ("阿富汗", "亞洲/中東", "🇦🇫"),
    "KZ": ("哈薩克", "亞洲/中東", "🇰🇿"),
    # 非洲
    "SF": ("南非", "非洲", "🇿🇦"),
    "NI": ("奈及利亞", "非洲", "🇳🇬"),
    "KE": ("肯亞", "非洲", "🇰🇪"),
    "EG": ("埃及", "非洲", "🇪🇬"),
    "MO": ("摩洛哥", "非洲", "🇲🇦"),
    "TS": ("突尼西亞", "非洲", "🇹🇳"),
    "AG": ("阿爾及利亞", "非洲", "🇩🇿"),
    "GH": ("迦納", "非洲", "🇬🇭"),
    "UG": ("烏干達", "非洲", "🇺🇬"),
    "TZ": ("坦尚尼亞", "非洲", "🇹🇿"),
    "ET": ("衣索比亞", "非洲", "🇪🇹"),
    "SU": ("蘇丹", "非洲", "🇸🇩"),
    "MI": ("馬拉威", "非洲", "🇲🇼"),
    "SG": ("塞內加爾", "非洲", "🇸🇳"),
    "CG": ("剛果民主共和國", "非洲", "🇨🇩"),
    "ZI": ("辛巴威", "非洲", "🇿🇼"),
    "MZ": ("莫三比克", "非洲", "🇲🇿"),
    "AO": ("安哥拉", "非洲", "🇦🇴"),
    "LY": ("利比亞", "非洲", "🇱🇾"),
    "CM": ("喀麥隆", "非洲", "🇨🇲"),
    "IV": ("科特迪瓦", "非洲", "🇨🇮"),
}

KNOWN_MEDIA_NAMES: Dict[str, str] = {
    "reuters.com": "Reuters",
    "apnews.com": "AP News",
    "bbc.com": "BBC",
    "bbc.co.uk": "BBC",
    "aljazeera.com": "Al Jazeera",
    "theguardian.com": "The Guardian",
    "france24.com": "France 24",
    "dw.com": "DW",
    "lemonde.fr": "Le Monde",
    "nytimes.com": "NY Times",
    "washingtonpost.com": "Washington Post",
    "cnn.com": "CNN",
    "bloomberg.com": "Bloomberg",
    "ft.com": "Financial Times",
    "euronews.com": "Euronews",
    "politico.eu": "POLITICO Europe",
    "politico.com": "POLITICO",
    "scmp.com": "SCMP",
    "straitstimes.com": "The Straits Times",
    "thehindu.com": "The Hindu",
    "timesofindia.indiatimes.com": "Times of India",
    "indianexpress.com": "Indian Express",
    "abc.net.au": "ABC News AU",
    "cbc.ca": "CBC News",
    "npr.org": "NPR",
    "trtworld.com": "TRT World",
    "aa.com.tr": "Anadolu Agency",
    "yahoo.com": "Yahoo News",
    "msn.com": "MSN News",
    "arabnews.com": "Arab News",
    "timesofisrael.com": "Times of Israel",
    "jpost.com": "Jerusalem Post",
    "kyivindependent.com": "Kyiv Independent",
    "balkaninsight.com": "Balkan Insight",
    "africanews.com": "Africanews",
    "allafrica.com": "AllAfrica",
    "gulfnews.com": "Gulf News",
    "koreaherald.com": "Korea Herald",
    "japantimes.co.jp": "Japan Times",
    "focustaiwan.tw": "Focus Taiwan",
    "taipeitimes.com": "Taipei Times",
}

FLASHPOINT_THEATERS: Dict[str, set[str]] = {
    "ukraine_russia": {"UP", "RS", "BO"},
    "middle_east": {"IS", "IR", "LE", "GZ", "WE", "SY", "YM", "IZ"},
    "taiwan_strait": {"TW", "CH"},
    "south_china_sea": {"RP", "VM", "MY"},
}

PROTEST_SUBTYPE_LABELS = {
    "145": "暴力抗議／警民衝突",
    "143": "罷工／經濟抵制",
    "144": "封路／佔領抗爭",
    "141": "街頭示威遊行",
    "142": "絕食／靜坐請願",
    "140": "公民集會抗議",
}


def http_get_bytes(url: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _domain_to_media_name(url: str) -> Tuple[str, str]:
    """Extract normalized domain key and human-readable media name from a URL."""
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.netloc or "").lower().strip()
        if ":" in host:
            host = host.split(":", 1)[0]
        if host.startswith("www."):
            host = host[4:]
        if not host or "." not in host:
            return "", ""
        if host in KNOWN_MEDIA_NAMES:
            return host, KNOWN_MEDIA_NAMES[host]
        # Try last two labels for known media
        parts = host.split(".")
        base2 = ".".join(parts[-2:])
        if base2 in KNOWN_MEDIA_NAMES:
            return base2, KNOWN_MEDIA_NAMES[base2]
        # Clean fallback label
        label = parts[-2] if len(parts) >= 2 else host
        if label in ("co", "com", "org", "gov", "ac", "net") and len(parts) >= 3:
            label = parts[-3]
        pretty = label.replace("-", " ").title()
        return host, pretty
    except Exception:
        return "", ""


def get_latest_gdelt_timestamp() -> datetime:
    """Fetch latest available GDELT v2 15-minute export timestamp in UTC."""
    text = http_get_bytes(GDELT_V2_LASTUPDATE_URL, timeout=10).decode("utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[2].endswith(".export.CSV.zip"):
            m = re.search(r"/(\d{14})\.export\.CSV\.zip$", parts[2])
            if m:
                return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    raise ValueError("Could not parse latest GDELT v2 export timestamp from lastupdate.txt")


def build_sample_urls(latest_dt: datetime, sample_count: int = 24, step_minutes: int = 60) -> List[Tuple[datetime, str]]:
    """Build deterministic list of recent GDELT v2 export ZIP URLs covering ~24 hours."""
    urls: List[Tuple[datetime, str]] = []
    for i in range(sample_count):
        dt = latest_dt - timedelta(minutes=i * step_minutes)
        ts = dt.strftime("%Y%m%d%H%M%S")
        url = f"{GDELT_V2_GCS_PREFIX}gdeltv2/{ts}.export.CSV.zip"
        urls.append((dt, url))
    return urls


def fetch_single_gdelt_csv(url: str, timeout: int = 12) -> Optional[str]:
    try:
        raw = http_get_bytes(url, timeout=timeout)
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = zf.namelist()
            if not names:
                return None
            return zf.read(names[0]).decode("utf-8", errors="replace")
    except Exception:
        return None


def parse_gdelt_protests_and_conflicts(
    samples: List[Tuple[datetime, str]],
) -> Dict[str, Any]:
    """Parse multiple GDELT v2 CSV texts into country protest stats and flashpoint telemetry."""
    total_events = 0
    total_protests = 0
    by_country: Dict[str, Dict[str, Any]] = {}
    subtype_counter: Counter[str] = Counter()
    bucket_counts: Dict[str, int] = defaultdict(int)
    theater_conflicts: Dict[str, int] = {k: 0 for k in FLASHPOINT_THEATERS}
    total_conflicts = 0

    for sample_dt, csv_text in samples:
        bucket_label = sample_dt.strftime("%m/%d %H:00")
        reader = csv.reader(io.StringIO(csv_text), delimiter="\t")
        for row in reader:
            if len(row) <= 60:
                continue
            total_events += 1
            root_code = row[28].strip()
            event_code = row[26].strip()
            quad_class = row[29].strip()
            cc = row[53].strip() or row[51].strip() or row[7].strip() or row[17].strip()
            loc_name = row[52].strip()
            src_url = row[60].strip()

            # Track armed conflict flashpoints (RootCodes 18, 19, 20)
            if root_code in ("18", "19", "20") or quad_class == "4":
                total_conflicts += 1
                for theater, codes in FLASHPOINT_THEATERS.items():
                    if cc in codes:
                        theater_conflicts[theater] += 1

            # Track protests (RootCode == 14)
            if root_code != "14":
                continue

            total_protests += 1
            bucket_counts[bucket_label] += 1
            sub3 = event_code[:3] if len(event_code) >= 3 else "140"
            if sub3 not in PROTEST_SUBTYPE_LABELS:
                sub3 = "140"
            subtype_counter[sub3] += 1

            if cc not in FIPS_COUNTRY_MAP:
                continue

            entry = by_country.get(cc)
            if entry is None:
                name_zh, region, flag = FIPS_COUNTRY_MAP[cc]
                entry = {
                    "fips": cc,
                    "name_zh": name_zh,
                    "region": region,
                    "flag": flag,
                    "events": 0,
                    "violent": 0,
                    "strike": 0,
                    "blockade": 0,
                    "rally": 0,
                    "locations": Counter(),
                    "domains": {},  # domain -> {"name": ..., "url": ...}
                    "tones": [],
                }
                by_country[cc] = entry

            entry["events"] += 1
            if sub3 == "145":
                entry["violent"] += 1
            elif sub3 == "143":
                entry["strike"] += 1
            elif sub3 == "144":
                entry["blockade"] += 1
            else:
                entry["rally"] += 1

            if loc_name:
                city = loc_name.split(",")[0].strip()
                if city and len(city) <= 32:
                    entry["locations"][city] += 1

            try:
                tone = float(row[34])
                entry["tones"].append(tone)
            except Exception:
                pass

            if src_url.startswith(("http://", "https://")):
                dom_key, media_name = _domain_to_media_name(src_url)
                if dom_key and dom_key not in entry["domains"] and len(entry["domains"]) < 4:
                    entry["domains"][dom_key] = {"name": media_name, "url": src_url}

    return {
        "total_events": total_events,
        "total_protests": total_protests,
        "total_conflicts": total_conflicts,
        "theater_conflicts": theater_conflicts,
        "by_country": by_country,
        "subtype_counter": subtype_counter,
        "bucket_counts": dict(bucket_counts),
        "sample_count": len(samples),
    }


def _classify_level(entry: Dict[str, Any]) -> str:
    ev = entry["events"]
    violent = entry["violent"]
    if violent >= 2 or ev >= 12:
        return "severe"
    if ev >= 4 or (violent >= 1 and ev >= 2) or entry["strike"] >= 2 or entry["blockade"] >= 2:
        return "large"
    return "active"


def _build_country_summary(entry: Dict[str, Any], est_daily: int) -> str:
    parts = []
    if entry["violent"] > 0:
        parts.append(f"暴力衝突 {entry['violent']} 筆")
    if entry["strike"] > 0:
        parts.append(f"罷工抵制 {entry['strike']} 筆")
    if entry["blockade"] > 0:
        parts.append(f"封鎖佔領 {entry['blockade']} 筆")
    if entry["rally"] > 0:
        parts.append(f"集會遊行 {entry['rally']} 筆")
    breakdown = "、".join(parts) if parts else f"示威集會 {entry['events']} 筆"

    top_locs = [loc for loc, _ in entry["locations"].most_common(3)]
    loc_str = f"，主要集中於 {'、'.join(top_locs)}" if top_locs else ""
    src_cnt = len(entry["domains"])
    return (
        f"近 24 小時 GDELT 監測抽樣錄得 {entry['events']} 筆抗議事件（推算日均約 {est_daily} 宗），"
        f"涵蓋 {breakdown}{loc_str}；已擷取 {src_cnt} 家獨立媒體來源連結供即時查證。"
    )


def build_protests_snapshot(
    parsed: Dict[str, Any],
    now_utc: Optional[datetime] = None,
    step_minutes: int = 60,
) -> Dict[str, Any]:
    """Convert parsed GDELT protest statistics into dashboard-compatible protests_snapshot.json."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)

    as_of = now_utc.strftime("%Y-%m-%d")
    generated_at = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    sample_count = max(1, int(parsed.get("sample_count", 1)))
    # Each sample is a 15-minute slice. Total 24h has 96 slices -> scale factor = 96 / sample_count
    scale_to_24h = 96.0 / float(sample_count)
    total_protests_sampled = int(parsed.get("total_protests", 0))
    daily_estimated = max(total_protests_sampled, int(round(total_protests_sampled * scale_to_24h)))
    weekly_estimated = daily_estimated * 7

    # Filter countries with at least 1 valid HTTP(S) media source
    ranked = sorted(
        (c for c in parsed["by_country"].values() if len(c["domains"]) >= 1),
        key=lambda x: (-x["events"], -x["violent"], -len(x["domains"]), x["name_zh"]),
    )

    countries: List[Dict[str, Any]] = []
    for entry in ranked[:36]:
        sources = list(entry["domains"].values())
        evidence = "verified" if len(sources) >= 2 else "single"
        level = _classify_level(entry)
        est_daily = max(entry["events"], int(round(entry["events"] * scale_to_24h)))
        countries.append({
            "name_zh": entry["name_zh"],
            "fips": entry["fips"],
            "region": entry["region"],
            "level": level,
            "evidence": evidence,
            "events_sampled": entry["events"],
            "events_daily_est": est_daily,
            "violent_count": entry["violent"],
            "summary": _build_country_summary(entry, est_daily),
            "sources": sources,
        })

    # Hotspots: Top 5 most active countries globally
    hotspots: List[Dict[str, Any]] = []
    for c in countries[:5]:
        fips = c["fips"]
        flag = FIPS_COUNTRY_MAP.get(fips, ("", "", "🚩"))[2]
        violent_tag = f"・含暴力衝突 ({c['violent_count']})" if c["violent_count"] > 0 else ""
        hotspots.append({
            "country": c["name_zh"],
            "name_zh": c["name_zh"],
            "flag": flag,
            "summary": f"24h 抽樣 {c['events_sampled']} 宗（日估約 {c['events_daily_est']} 宗）{violent_tag}・{len(c['sources'])} 獨立媒體源",
            "next": f"GDELT 每小時自動滾動追蹤（截至 {as_of}）",
        })

    # Scale bars: Top 4 countries by estimated daily event volume (honest event counts)
    scale_bars: List[Dict[str, Any]] = []
    for c in countries[:4]:
        scale_bars.append({
            "country": c["name_zh"],
            "name_zh": c["name_zh"],
            "value": c["events_daily_est"],
            "unit": "宗/日(估)",
            "label": f"日估約 {c['events_daily_est']} 宗（24h 抽樣 {c['events_sampled']} 筆，{len(c['sources'])} 來源）",
        })

    # Qualitative themes ranked from actual CAMEO protest subtype counts
    subtype_counter: Counter[str] = parsed.get("subtype_counter", Counter())
    themes: List[str] = []
    for sub3, _ in subtype_counter.most_common(5):
        label = PROTEST_SUBTYPE_LABELS.get(sub3)
        if label and label not in themes:
            themes.append(label)
    default_themes = ["街頭示威遊行", "暴力抗議／警民衝突", "罷工／經濟抵制", "封路／佔領抗爭", "公民集會抗議"]
    for dt in default_themes:
        if len(themes) >= 5:
            break
        if dt not in themes:
            themes.append(dt)

    # Timeline: 4 chronological 6-hour observation windows over past 24h
    bucket_items = sorted(parsed.get("bucket_counts", {}).items())
    timeline: List[Dict[str, str]] = []
    if bucket_items:
        chunk_sz = max(1, (len(bucket_items) + 3) // 4)
        for idx in range(0, len(bucket_items), chunk_sz):
            grp = bucket_items[idx : idx + chunk_sz]
            if not grp:
                continue
            start_lbl = grp[0][0]
            grp_sum = sum(v for _, v in grp)
            timeline.append({
                "date": f"{start_lbl} UTC",
                "label": f"抽樣抗議 {grp_sum} 筆（{len(grp)} 個時窗）",
            })
        timeline = timeline[-4:]
    if not timeline:
        timeline = [{"date": f"{as_of} UTC", "label": "GDELT 2.0 自動監測已更新"}]

    # Key observations (3 concise factual points)
    ver_cnt = sum(1 for c in countries if c["evidence"] == "verified")
    sev_cnt = sum(1 for c in countries if c["level"] == "severe")
    reg_counter = Counter(c["region"] for c in countries)
    top_reg_str = "、".join(f"{r} {n} 國" for r, n in reg_counter.most_common(3))
    top_hotspot_names = "、".join(h["name_zh"] for h in hotspots[:3]) or "無"
    key_observations = [
        f"本快照於 {generated_at} 由 GDELT 2.0 全球事件串流全自動彙整（抽樣 {sample_count} 個 15 分鐘視窗，覆蓋 {parsed.get('total_events', 0):,} 筆全球事件），消除人工停滯。",
        f"近 24 小時抽樣共錄得 {total_protests_sampled} 筆抗議事件（推算單週約 {weekly_estimated:,} 宗），涵蓋 {len(countries)} 個具名國家（多源核實 {ver_cnt} 國、高強度衝突 {sev_cnt} 國）。",
        f"活躍熱點集中於 {top_hotspot_names}；區域分佈為 {top_reg_str}，每國均附真實新聞原始連結供查核。",
    ]

    return {
        "as_of": as_of,
        "generated_at": generated_at,
        "note": "GDELT 2.0 實時事件自動彙整（每日滾動更新）",
        "auto_updated": True,
        "weekly_events": {
            "value": weekly_estimated,
            "daily_estimated": daily_estimated,
            "sampled_protests": total_protests_sampled,
            "sample_windows": sample_count,
            "source": "GDELT 2.0 Global Events GCS Feed (RootCode 14)",
            "caveat": f"依過去 24 小時 {sample_count} 個 15 分鐘公開事件包（共 {parsed.get('total_events', 0):,} 筆全球事件）按比例年／週化推算，含各類集會與示威報導",
        },
        "hotspots": hotspots,
        "scale_bars": scale_bars,
        "themes": themes,
        "timeline": timeline,
        "countries": countries,
        "key_observations": key_observations,
        "gdelt_telemetry": {
            "total_events_sampled": parsed.get("total_events", 0),
            "total_protests_sampled": total_protests_sampled,
            "daily_protests_estimated": daily_estimated,
            "annualized_protests_estimated": daily_estimated * 365,
            "total_conflicts_sampled": parsed.get("total_conflicts", 0),
            "theater_conflicts_sampled": parsed.get("theater_conflicts", {}),
            "sample_windows": sample_count,
        },
    }


def run_protests_updater(
    output_path: str | Path = "data/protests_snapshot.json",
    sample_count: int = 24,
    step_minutes: int = 60,
    max_workers: int = 6,
    mock_samples: Optional[List[Tuple[datetime, str]]] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Fetch GDELT 2.0 protests and atomically update data/protests_snapshot.json."""
    out_p = Path(output_path)
    samples: List[Tuple[datetime, str]] = []

    if mock_samples is not None:
        samples = mock_samples
    else:
        latest_dt = get_latest_gdelt_timestamp()
        url_pairs = build_sample_urls(latest_dt, sample_count=sample_count, step_minutes=step_minutes)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fut_map = {pool.submit(fetch_single_gdelt_csv, url): dt for dt, url in url_pairs}
            for fut in as_completed(fut_map):
                dt = fut_map[fut]
                csv_text = fut.result()
                if csv_text:
                    samples.append((dt, csv_text))
        samples.sort(key=lambda x: x[0])

    if not samples:
        raise RuntimeError("No GDELT 2.0 export samples could be fetched; keeping existing snapshot.")

    parsed = parse_gdelt_protests_and_conflicts(samples)
    snapshot = build_protests_snapshot(parsed, now_utc=now_utc, step_minutes=step_minutes)

    if len(snapshot["countries"]) < 5:
        raise RuntimeError(
            f"Too few valid protest countries extracted ({len(snapshot['countries'])}); keeping existing snapshot."
        )

    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(out_p)
    return snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-update global protest snapshot from GDELT 2.0 GCS")
    parser.add_argument("--output", type=str, default="data/protests_snapshot.json", help="Output JSON path")
    parser.add_argument("--samples", type=int, default=24, help="Number of 15-min windows to sample over 24h")
    parser.add_argument("--step-minutes", type=int, default=60, help="Interval in minutes between samples")
    args = parser.parse_args()

    try:
        snap = run_protests_updater(
            output_path=args.output,
            sample_count=args.samples,
            step_minutes=args.step_minutes,
        )
        print(
            f"Protests snapshot updated: as_of={snap['as_of']} | countries={len(snap['countries'])} "
            f"| weekly_est={snap['weekly_events']['value']} | hotspots={[h['name_zh'] for h in snap['hotspots']]}"
        )
    except Exception as e:
        print(f"WARNING: Protests updater fell back to existing snapshot: {e}")


if __name__ == "__main__":
    main()
