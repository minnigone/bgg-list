#!/usr/bin/env python3
"""
BGG XML API2 Collection & Stats Synchronizer -> data.js

- Non-commercial static catalog updater for GitHub Actions + GitHub Pages
- Uses Python 3 standard library only (zero external pip dependencies)
- Respects BGG API guidelines:
  * Authorization: Bearer <BGG_TOKEN>
  * Handles HTTP 202 queued responses with retry wait
  * Batches /thing requests up to 20 IDs per call with 5-second delay
  * Merges Korean titles/aliases from config/ko_titles.json
  * Supports single-user mode and multi-member club mode via config/members.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
MEMBERS_PATH = CONFIG_DIR / "members.json"
KO_TITLES_PATH = CONFIG_DIR / "ko_titles.json"
OUTPUT_DATA_JS = ROOT_DIR / "data.js"

BGG_API_BASE = "https://boardgamegeek.com/xmlapi2"
USER_AGENT = "GwangyangBoardGameLab40-CatalogSync/1.0 (+https://boardgamegeek.com)"
KST = timezone(timedelta(hours=9))

MECH_DEFS: list[list[str]] = [
    ["Hand Management", "핸드 관리"],
    ["Solo / Solitaire Game", "솔로"],
    ["Variable Player Powers", "비대칭"],
    ["Cooperative Game", "협력"],
    ["Dice Rolling", "주사위"],
    ["Open Drafting", "오픈 드래프팅"],
    ["Deck, Bag, and Pool Building", "덱·백·풀 빌딩"],
    ["End Game Bonuses", "종료 시 점수"],
    ["Tile Placement", "타일 놓기"],
    ["Set Collection", "셋콜렉션"],
    ["Modular Board", "모듈식"],
    ["Worker Placement", "일꾼 놓기"],
    ["Area Majority / Influence", "영향력"],
    ["Scenario / Mission / Campaign Game", "시나리오 / 캠페인"],
    ["Income", "수입"],
    ["Contracts", "계약 / 미션 달성"],
    ["Push Your Luck", "푸시유어럭"],
    ["Simultaneous Action Selection", "동시 액션 선택"],
    ["Tech Trees / Tech Tracks", "기술 트리 / 트랙"],
    ["Multi-Use Cards", "다용도 카드"],
    ["Take That", "직접 견제 (테이크 댓)"],
    ["Action Points", "액션 포인트"],
    ["Grid Movement", "그리드 이동"],
    ["Auction / Bidding", "경매"],
    ["Deduction", "디덕션"],
    ["Point to Point Movement", "지점 간 이동"],
    ["Trick-taking", "트릭테이킹"],
    ["Chaining", "엔진/연쇄"],
    ["Pick-up and Deliver", "픽업 앤 딜리버리"],
    ["Closed Drafting", "비공개 드래프팅"],
    ["Hidden Roles", "히든 롤"],
    ["Team-Based Game", "팀전"],
    ["Betting and Bluffing", "블러핑"],
    ["Real-Time", "실시간"],
    ["Memory", "메모리"],
]

MECH_INDEX_BY_EN: dict[str, int] = {
    en.strip().lower(): idx for idx, (en, _ko) in enumerate(MECH_DEFS)
}


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_existing_data_js(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    m = re.match(r"^window\.BGG_DATA\s*=\s*(.*?);?\s*$", raw, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return {}


def parse_float(val: str | None) -> float | None:
    if not val:
        return None
    try:
        num = float(val)
        return round(num, 2) if num > 0 else None
    except ValueError:
        return None


def parse_int(val: str | None) -> int | None:
    if not val:
        return None
    try:
        num = int(float(val))
        return num if num > 0 else None
    except ValueError:
        return None


def fetch_xml(
    endpoint: str,
    params: dict[str, str],
    token: str,
    max_retries: int = 12,
    base_wait: float = 5.0,
) -> ET.Element:
    query = urllib.parse.urlencode(params)
    url = f"{BGG_API_BASE}/{endpoint}?{query}"
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Accept": "application/xml, text/xml, */*",
    }

    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                status = resp.getcode()
                body = resp.read()
                if status == 202:
                    wait_sec = min(base_wait + attempt * 2.0, 20.0)
                    print(
                        f"  [202 Queued] {endpoint} waiting {wait_sec:.0f}s "
                        f"(attempt {attempt}/{max_retries})...",
                        flush=True,
                    )
                    time.sleep(wait_sec)
                    continue
                if status == 200:
                    root = ET.fromstring(body)
                    # Some BGG responses return 200 with a <message> queue notice
                    if root.tag == "message" and "queued" in (root.text or "").lower():
                        wait_sec = min(base_wait + attempt * 2.0, 20.0)
                        print(
                            f"  [Queued msg] {endpoint} waiting {wait_sec:.0f}s "
                            f"(attempt {attempt}/{max_retries})...",
                            flush=True,
                        )
                        time.sleep(wait_sec)
                        continue
                    return root
                raise RuntimeError(f"Unexpected HTTP status {status} for {url}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError(
                    "BGG API 401 Unauthorized: BGG_TOKEN이 유효하지 않거나 승인되지 않았습니다."
                ) from e
            if e.code in (429, 500, 502, 503, 504):
                wait_sec = min(base_wait * attempt, 30.0)
                print(
                    f"  [HTTP {e.code}] retrying in {wait_sec:.0f}s "
                    f"(attempt {attempt}/{max_retries})...",
                    flush=True,
                )
                time.sleep(wait_sec)
                continue
            raise RuntimeError(f"HTTP {e.code} error fetching {url}: {e.reason}") from e
        except urllib.error.URLError as e:
            wait_sec = min(base_wait * attempt, 20.0)
            print(
                f"  [Network error] {e.reason}; retrying in {wait_sec:.0f}s "
                f"(attempt {attempt}/{max_retries})...",
                flush=True,
            )
            time.sleep(wait_sec)

    raise RuntimeError(f"Exceeded max retries ({max_retries}) for {url}")


def fetch_member_collection(username: str, token: str, delay_sec: float) -> list[dict[str, Any]]:
    """Fetch owned boardgames + expansions for a BGG username."""
    print(f"Fetching owned collection for '{username}'...", flush=True)
    root = fetch_xml(
        "collection",
        {
            "username": username,
            "own": "1",
            "stats": "1",
        },
        token=token,
        base_wait=delay_sec,
    )

    entries: list[dict[str, Any]] = []
    for item in root.findall("item"):
        obj_id = parse_int(item.attrib.get("objectid"))
        if not obj_id:
            continue
        subtype = item.attrib.get("subtype", "boardgame")
        if subtype not in ("boardgame", "boardgameexpansion"):
            subtype = "boardgame"
        name_el = item.find("name")
        thumb_el = item.find("thumbnail")
        year_el = item.find("yearpublished")
        entries.append(
            {
                "id": obj_id,
                "name": (name_el.text or "").strip() if name_el is not None else "",
                "subtype": subtype,
                "year": parse_int(year_el.text if year_el is not None else None),
                "thumb": (thumb_el.text or "").strip() if thumb_el is not None else "",
            }
        )
    print(f"  -> {len(entries)} collection entries loaded for '{username}'.", flush=True)
    return entries


def parse_player_poll(item_el: ET.Element) -> tuple[list[int], list[int]]:
    """Compute best_players and rec_players from BGG suggested_numplayers poll."""
    poll = None
    for p in item_el.findall("poll"):
        if p.attrib.get("name") == "suggested_numplayers":
            poll = p
            break
    if poll is None:
        return [], []

    total_voters = parse_int(poll.attrib.get("totalvotes")) or 0
    if total_voters <= 0:
        return [], []

    rec_players: list[int] = []
    best_candidates: list[tuple[int, int, float]] = []

    for results in poll.findall("results"):
        num_str = (results.attrib.get("numplayers") or "").strip()
        if not num_str.isdigit():
            continue
        n = int(num_str)
        votes = {"Best": 0, "Recommended": 0, "Not Recommended": 0}
        for res in results.findall("result"):
            val = res.attrib.get("value", "")
            cnt = int(res.attrib.get("numvotes") or 0)
            if val in votes:
                votes[val] = cnt

        row_total = votes["Best"] + votes["Recommended"] + votes["Not Recommended"]
        if row_total <= 0:
            continue

        if (votes["Best"] + votes["Recommended"]) > votes["Not Recommended"]:
            rec_players.append(n)

        if votes["Best"] > 0 and votes["Best"] >= votes["Not Recommended"]:
            ratio = votes["Best"] / row_total
            best_candidates.append((n, votes["Best"], ratio))

    best_players: list[int] = []
    if best_candidates:
        max_best_votes = max(c[1] for c in best_candidates)
        for n, best_cnt, ratio in best_candidates:
            if best_cnt >= max_best_votes * 0.8 and ratio >= 0.35:
                best_players.append(n)
        if not best_players:
            top_n = max(best_candidates, key=lambda c: (c[1], c[2]))[0]
            best_players = [top_n]

    return sorted(best_players), sorted(rec_players)


def fetch_thing_details(
    game_ids: list[int], token: str, batch_size: int = 20, delay_sec: float = 5.0
) -> dict[int, dict[str, Any]]:
    details: dict[int, dict[str, Any]] = {}
    total_batches = (len(game_ids) + batch_size - 1) // batch_size

    for b_idx in range(total_batches):
        chunk = game_ids[b_idx * batch_size : (b_idx + 1) * batch_size]
        id_str = ",".join(str(gid) for gid in chunk)
        print(
            f"Fetching /thing batch {b_idx + 1}/{total_batches} ({len(chunk)} games)...",
            flush=True,
        )
        root = fetch_xml(
            "thing",
            {"id": id_str, "stats": "1"},
            token=token,
            base_wait=delay_sec,
        )

        for item_el in root.findall("item"):
            gid = parse_int(item_el.attrib.get("id"))
            if not gid:
                continue

            item_type = item_el.attrib.get("type", "boardgame")
            subtype = (
                "boardgameexpansion"
                if item_type == "boardgameexpansion"
                else "boardgame"
            )

            primary_name = ""
            for name_el in item_el.findall("name"):
                if name_el.attrib.get("type") == "primary":
                    primary_name = (name_el.attrib.get("value") or "").strip()
                    break

            year_el = item_el.find("yearpublished")
            minp_el = item_el.find("minplayers")
            maxp_el = item_el.find("maxplayers")
            thumb_el = item_el.find("thumbnail")

            ratings_el = item_el.find("./statistics/ratings")
            avg = bayes = weight = None
            usersrated = 0
            rank = None

            if ratings_el is not None:
                avg_el = ratings_el.find("average")
                bayes_el = ratings_el.find("bayesaverage")
                rated_el = ratings_el.find("usersrated")
                weight_el = ratings_el.find("averageweight")
                avg = parse_float(avg_el.attrib.get("value") if avg_el is not None else None)
                bayes = parse_float(
                    bayes_el.attrib.get("value") if bayes_el is not None else None
                )
                usersrated = (
                    parse_int(rated_el.attrib.get("value") if rated_el is not None else None)
                    or 0
                )
                weight = parse_float(
                    weight_el.attrib.get("value") if weight_el is not None else None
                )
                for rank_el in ratings_el.findall("./ranks/rank"):
                    if rank_el.attrib.get("name") == "boardgame":
                        rank = parse_int(rank_el.attrib.get("value"))
                        break

            best_players, rec_players = parse_player_poll(item_el)

            mechs: list[int] = []
            for link_el in item_el.findall("link"):
                if link_el.attrib.get("type") == "boardgamemechanic":
                    val = (link_el.attrib.get("value") or "").strip().lower()
                    if val in MECH_INDEX_BY_EN:
                        idx = MECH_INDEX_BY_EN[val]
                        if idx not in mechs:
                            mechs.append(idx)
            mechs.sort()

            details[gid] = {
                "id": gid,
                "name": primary_name,
                "year": parse_int(year_el.attrib.get("value") if year_el is not None else None),
                "subtype": subtype,
                "average": avg,
                "bayesaverage": bayes,
                "usersrated": usersrated,
                "weight": weight,
                "rank": rank,
                "minplayers": parse_int(
                    minp_el.attrib.get("value") if minp_el is not None else None
                ),
                "maxplayers": parse_int(
                    maxp_el.attrib.get("value") if maxp_el is not None else None
                ),
                "best_players": best_players,
                "rec_players": rec_players,
                "m": mechs,
                "thumb": (thumb_el.text or "").strip() if thumb_el is not None else "",
            }

        if b_idx < total_batches - 1:
            time.sleep(delay_sec)

    return details


def merge_titles(
    item: dict[str, Any], ko_entry: dict[str, Any] | None
) -> dict[str, Any]:
    """Apply Korean titles & aliases from config/ko_titles.json without losing English names."""
    bgg_name = item.get("name") or f"Game #{item['id']}"
    alt: list[str] = []

    if ko_entry:
        ko_main = (ko_entry.get("name") or "").strip()
        ko_sub = (ko_entry.get("name_ko") or "").strip()
        ko_alt = ko_entry.get("alt") or []

        if ko_main:
            item["name"] = ko_main
            item["name_ko"] = ko_sub or bgg_name
        elif ko_sub:
            item["name"] = bgg_name
            item["name_ko"] = ko_sub
        else:
            item["name"] = bgg_name

        for a in ko_alt:
            if a and a not in alt:
                alt.append(a)
        if bgg_name and bgg_name != item["name"] and bgg_name != item.get("name_ko"):
            if bgg_name not in alt:
                alt.append(bgg_name)
    else:
        item["name"] = bgg_name

    item["alt"] = alt
    return item


def build_dataset(token: str, delay_sec: float) -> dict[str, Any]:
    members_cfg = load_json(MEMBERS_PATH, {})
    ko_titles = load_json(KO_TITLES_PATH, {})
    existing = load_existing_data_js(OUTPUT_DATA_JS)
    existing_by_id = {
        int(it["id"]): it for it in existing.get("items", []) if it.get("id")
    }

    enabled_members = [
        m for m in members_cfg.get("members", []) if m.get("enabled") and m.get("bgg_username")
    ]
    enabled_manuals = [
        g for g in members_cfg.get("manual_games", []) if g.get("enabled") and g.get("bgg_id")
    ]

    if not enabled_members and not enabled_manuals:
        raise RuntimeError("config/members.json에 활성화된 멤버 또는 수동 게임이 없습니다.")

    club_mode = bool(members_cfg.get("club_mode")) or len(enabled_members) > 1 or bool(enabled_manuals)
    aggregated: dict[int, dict[str, Any]] = {}
    total_entries = 0

    for idx, member in enumerate(enabled_members):
        username = member["bgg_username"].strip()
        display_name = (member.get("name") or username).strip()
        entries = fetch_member_collection(username, token=token, delay_sec=delay_sec)
        total_entries += len(entries)

        for entry in entries:
            gid = entry["id"]
            if gid not in aggregated:
                aggregated[gid] = {
                    "id": gid,
                    "fallback_name": entry["name"],
                    "subtype": entry["subtype"],
                    "year": entry["year"],
                    "thumb": entry["thumb"],
                    "copies": 1,
                    "owners": [display_name],
                }
            else:
                aggregated[gid]["copies"] += 1
                if display_name not in aggregated[gid]["owners"]:
                    aggregated[gid]["owners"].append(display_name)
                if not aggregated[gid]["thumb"] and entry["thumb"]:
                    aggregated[gid]["thumb"] = entry["thumb"]

        if idx < len(enabled_members) - 1:
            time.sleep(delay_sec)

    for manual in enabled_manuals:
        gid = int(manual["bgg_id"])
        owner = (manual.get("owner") or "모임원").strip()
        copies = int(manual.get("copies") or 1)
        total_entries += copies
        if gid not in aggregated:
            aggregated[gid] = {
                "id": gid,
                "fallback_name": "",
                "subtype": "boardgame",
                "year": None,
                "thumb": "",
                "copies": copies,
                "owners": [owner],
            }
        else:
            aggregated[gid]["copies"] += copies
            if owner not in aggregated[gid]["owners"]:
                aggregated[gid]["owners"].append(owner)

    unique_ids = sorted(aggregated.keys())
    print(f"Total unique games across collection(s): {len(unique_ids)}", flush=True)

    thing_map = fetch_thing_details(unique_ids, token=token, batch_size=20, delay_sec=delay_sec)

    items: list[dict[str, Any]] = []
    base_count = 0
    exp_count = 0

    for gid in unique_ids:
        agg = aggregated[gid]
        detail = thing_map.get(gid, {})
        prev = existing_by_id.get(gid, {})

        subtype = detail.get("subtype") or agg["subtype"] or "boardgame"
        if subtype == "boardgameexpansion":
            exp_count += 1
        else:
            base_count += 1

        item: dict[str, Any] = {
            "id": gid,
            "name": detail.get("name") or agg["fallback_name"] or prev.get("name") or f"Game #{gid}",
            "year": detail.get("year") or agg["year"] or prev.get("year"),
            "subtype": subtype,
            "average": detail.get("average"),
            "bayesaverage": detail.get("bayesaverage"),
            "usersrated": detail.get("usersrated", 0),
            "weight": detail.get("weight"),
            "rank": detail.get("rank"),
            "minplayers": detail.get("minplayers"),
            "maxplayers": detail.get("maxplayers"),
            "best_players": detail.get("best_players", []),
            "rec_players": detail.get("rec_players", []),
            "alt": [],
            "m": detail.get("m", []),
        }

        thumb = detail.get("thumb") or agg["thumb"] or prev.get("thumb")
        if thumb:
            item["thumb"] = thumb
        if prev.get("sp"):
            item["sp"] = prev["sp"]
        if agg["copies"] > 1:
            item["copies"] = agg["copies"]
        if club_mode:
            item["owners"] = agg["owners"]

        item = merge_titles(item, ko_titles.get(str(gid)))
        items.append(item)

    items.sort(key=lambda x: (x["name"] or "").lower())

    usernames = [m["bgg_username"] for m in enabled_members]
    catalog_title = members_cfg.get("catalog_title") or (
        ", ".join(usernames) if usernames else "보드게임 보유 목록"
    )

    return {
        "username": usernames[0] if len(usernames) == 1 else ", ".join(usernames),
        "catalog_title": catalog_title,
        "synced_at": datetime.now(KST).isoformat(timespec="seconds"),
        "source": "BoardGameGeek XML API2 (automated weekly sync)",
        "total": len(items),
        "base_count": base_count,
        "expansion_count": exp_count,
        "collection_entries": total_entries,
        "merged_duplicate_games": max(0, total_entries - len(items)),
        "items": items,
        "mech_defs": MECH_DEFS,
    }


def write_data_js(dataset: dict[str, Any], out_path: Path) -> None:
    payload = json.dumps(dataset, ensure_ascii=False, separators=(",", ":"))
    out_path.write_text(f"window.BGG_DATA = {payload};\n", encoding="utf-8")
    print(
        f"Wrote {out_path} ({dataset['total']} games: "
        f"{dataset['base_count']} base, {dataset['expansion_count']} expansions).",
        flush=True,
    )


def check_config() -> int:
    members_cfg = load_json(MEMBERS_PATH, {})
    ko_titles = load_json(KO_TITLES_PATH, {})
    existing = load_existing_data_js(OUTPUT_DATA_JS)

    enabled_members = [m for m in members_cfg.get("members", []) if m.get("enabled")]
    enabled_manuals = [g for g in members_cfg.get("manual_games", []) if g.get("enabled")]
    print(f"Config OK:")
    print(f"  - members.json: {len(enabled_members)} enabled member(s), {len(enabled_manuals)} enabled manual game(s)")
    print(f"  - ko_titles.json: {len(ko_titles)} Korean title/alias entries")
    print(f"  - existing data.js: {len(existing.get('items', []))} items")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync BGG collection to data.js")
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate config files and existing data.js without calling BGG API",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=float(os.environ.get("BGG_DELAY_SEC", "5.0")),
        help="Delay in seconds between BGG API batch calls (default: 5.0)",
    )
    args = parser.parse_args()

    if args.check_config:
        return check_config()

    token = os.environ.get("BGG_TOKEN", "").strip()
    if not token:
        print(
            "ERROR: BGG_TOKEN 환경 변수가 설정되지 않았습니다.\n"
            "BGG(https://boardgamegeek.com/applications)에서 비상업용 API 토큰을 발급받은 뒤\n"
            "GitHub Secrets(BGG_TOKEN) 또는 로컬 환경 변수로 등록해 주세요.",
            file=sys.stderr,
        )
        return 1

    dataset = build_dataset(token=token, delay_sec=args.delay)
    write_data_js(dataset, OUTPUT_DATA_JS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
