#!/usr/bin/env python3
"""Mechanical backdrop generator for the William Shakespeare 1595/2025 journal.

Generates the non-LLM spine of the journal tree:
1. `config/journal.json` (identity, timezone, setup; NO thinking provider or lane).
2. `entities/<id>/entity.json` for all 71 world § 3 cast slugs + 16 facet entities
   (`william_shakespeare` has `is_principal: true`).
3. `facets/<facet>/` (`company`, `writing`, `household`, `stratford`) with `facet.json`,
   `activities/activities.jsonl`, and `entities/<id>/{entity.json,observations.jsonl}`
   from `content/facets.md`.
4. All 794 calendar notes (`chronicle/<day>/calendar/<seg>/calendar_<sha256>.jsonl`)
   from `calendar/merged/calendar.json`, clamped to
   `2025-01-01` when `created < 2025-01-01` so no chronicle day precedes 2025.
5. `chronicle/<day>/import.apple_health/060000_300/body.jsonl` from world § 7.8 and
   `dayplan.md` (with deterministic per-date seeded draws for banded values).
6. `chronicle/<day>/phone/<seg>/location.jsonl` from world § 7.9, § 4 coordinates,
   and `dayplan.md`.
7. `streams/<name>.json` and `<segment>/stream.json` chronological chains for every
   stream (`calendar`, `obsidian`, `screenshots`, `import.apple_health`, `phone`),
   validated against the pinned `solstone-journal` contract bundle before writing.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import re
import shutil
import sys
from typing import Any
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from contracts import (  # type: ignore[import-not-found]
        DEFAULT_SOLSTONE_REPO,
        ContractRegistry,
        validate_body_rows,
        validate_calendar_file_bytes,
        validate_location_lines,
        validate_stream_record,
    )
    from world_data import (  # type: ignore[import-not-found]
        CANON_CAST,
        CANON_PLACES,
        FACET_DEFINITIONS,
        FACET_EXTRA_ENTITIES,
        CastEntity,
        generate_body_metrics_for_day,
        resolve_day_type_key,
        SPECIAL_DAY_BODY_OVERRIDES,
    )
else:
    from .contracts import (
        DEFAULT_SOLSTONE_REPO,
        ContractRegistry,
        validate_body_rows,
        validate_calendar_file_bytes,
        validate_location_lines,
        validate_stream_record,
    )
    from .world_data import (
        CANON_CAST,
        CANON_PLACES,
        FACET_DEFINITIONS,
        FACET_EXTRA_ENTITIES,
        CastEntity,
        generate_body_metrics_for_day,
        resolve_day_type_key,
        SPECIAL_DAY_BODY_OVERRIDES,
    )


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CALENDAR_JSON = PROJECT_ROOT / "calendar" / "merged" / "calendar.json"
DEFAULT_DAYPLAN_MD = PROJECT_ROOT / "content" / "weeks" / "2025-03-09" / "dayplan.md"
DEFAULT_DAYPLANS_WEEKS_DIR = PROJECT_ROOT / "content" / "dayplans" / "weeks"
DEFAULT_OUTPUT_JOURNAL = PROJECT_ROOT / "build" / "journal"

LONDON_TZ = ZoneInfo("Europe/London")
SETUP_COMPLETED_AT_MS = 1735689600000  # 2025-01-01T00:00:00Z
# Wall-to-wall days. Sleep clamping is universal (see `_sleep_intervals`).
# These three still thin the location track and feed heart-rate exertion spans.
PACKED_DAYS = {
    "2025-08-10": "2025-08-10",
    "2025-10-22": "2025-10-19",
    "2025-12-30": "2025-12-28",
}

SOURCE_NAMES = {
    "talk": "gathered talk",
    "calls": "a voice at a distance",
    "memos": "working speech",
    "obsidian": "commonplace book and papers",
    "desk": "the page before him",
    "import.image": "a still",
    "phone": "the day's walk",
}

ALL_ENTITIES: tuple[CastEntity, ...] = (*CANON_CAST, *FACET_EXTRA_ENTITIES)
CAST_BY_SLUG: dict[str, CastEntity] = {ent.slug: ent for ent in ALL_ENTITIES}
PRINCIPAL_FACET_ROLES = {
    "company": "Sharer, player, and poet in the Lord Chamberlain's Men.",
    "writing": "Poet and playwright at the table in Bishopsgate.",
    "household": "Lodger at Mistress Ansell's house in St Helen's parish, Bishopsgate.",
    "stratford": "Husband to Anne, father to Susanna, Hamnet, and Judith, son to John and Mary in Henley Street.",
}


@dataclass(frozen=True)
class PlaceStop:
    """One place stop or waypoint on a day's itinerary."""

    place_slug: str
    start_time: time
    end_time: time
    is_waypoint: bool = False
    transit_mode_before: str = "walk"


@dataclass(frozen=True)
class DayPlanRow:
    """Parsed row from `dayplan.md` (or synthesized full-year day plan)."""

    date_iso: str
    day_type_label: str
    explicit_steps: int | None
    stops: list[PlaceStop]
    raw_places: str
    sources: str


def _deterministic_cid(stream_name: str) -> str:
    digest = hashlib.sha256(f"william-journal:stream:{stream_name}".encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def write_device_descriptions(journal_root: Path) -> None:
    """Write descriptive metadata for the synthetic stream CIDs without pairing anything."""
    descriptions = {}
    for stream, label in SOURCE_NAMES.items():
        if not (journal_root / "streams" / f"{stream}.json").is_file():
            continue
        reported = None
        if stream == "import.image":
            # The world gives the stills a modern phone camera (§ 2.9).
            reported = dict(name=None, platform=None, device_type="phone",
                            app_id=None, app_version=None)
        descriptions[_deterministic_cid(stream)] = {
            "protocol_version": 1,
            "revision": 1,
            "reported": reported,
            "owner_label": label,
            "updated_at": "2025-01-01T00:00:00Z",
        }
    _write_json_pretty(journal_root / "link" / "client-descriptions.json", descriptions)


def _write_json_pretty(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def _write_json_compact(path: Path, payload: Any, sort_keys: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, sort_keys=sort_keys, separators=(",", ":"), ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def write_journal_config(journal_root: Path) -> None:
    """Write `config/journal.json` with NO thinking provider or lane."""
    config = {
        "identity": {
            "name": "William Shakespeare",
            "preferred": "Will",
            "timezone": "Europe/London",
        },
        "timezone": "Europe/London",
        "setup": {
            "completed_at": SETUP_COMPLETED_AT_MS,
        },
    }
    _write_json_pretty(journal_root / "config" / "journal.json", config)


_ACTIVITY_DAY_FILE = re.compile(r"^\d{8}\.jsonl$")


def _consider_last_seen(
    latest: dict[tuple[str, str], str],
    facet: str,
    entity: object,
    day: object,
) -> None:
    if not isinstance(entity, str) or not entity:
        return
    if not isinstance(day, str) or len(day) != 8 or not day.isdigit():
        return
    key = (facet, entity)
    prev = latest.get(key)
    if prev is None or day > prev:
        latest[key] = day


def facet_entity_last_seen_index(journal_root: Path) -> dict[tuple[str, str], str]:
    """Latest `YYYYMMDD` for each `(facet, entity)`.

    Dated `activities/<YYYYMMDD>.jsonl` participation counts, and so does any
    observation row that is not a seed baseline. `activities/activities.jsonl`
    is the activity-definition file and is skipped. A seed row is not a sighting.
    """
    latest: dict[tuple[str, str], str] = {}
    facets_root = journal_root / "facets"
    if not facets_root.is_dir():
        return latest
    for facet_dir in sorted(path for path in facets_root.iterdir() if path.is_dir()):
        facet = facet_dir.name
        activities = facet_dir / "activities"
        if activities.is_dir():
            for path in sorted(activities.iterdir()):
                if not path.is_file() or _ACTIVITY_DAY_FILE.fullmatch(path.name) is None:
                    continue
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    day = obj.get("day") if isinstance(obj.get("day"), str) else path.stem
                    for person in obj.get("participation") or []:
                        if isinstance(person, dict):
                            _consider_last_seen(latest, facet, person.get("entity_id"), day)
        entities = facet_dir / "entities"
        if not entities.is_dir():
            continue
        for obs_path in sorted(entities.glob("*/observations.jsonl")):
            slug = obs_path.parent.name
            for line in obs_path.read_text(encoding="utf-8").splitlines():
                if not line.strip() or _is_seed_baseline_line(line):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    _consider_last_seen(latest, facet, slug, obj.get("source_day"))
    return latest


def _facet_link_description(facet_slug: str, ent: CastEntity) -> str:
    if ent.is_principal:
        return PRINCIPAL_FACET_ROLES[facet_slug]
    return ent.description


def _facet_link_payload(
    facet_slug: str,
    ent: CastEntity,
    *,
    attached_at: int,
    updated_at: int,
    last_seen: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity_id": ent.slug,
        "description": _facet_link_description(facet_slug, ent),
        "attached_at": attached_at,
        "updated_at": updated_at,
    }
    if last_seen:
        payload["last_seen"] = last_seen
    return payload


def write_facet_link_entity_json(
    journal_root: Path,
    facet_slug: str,
    ent: CastEntity,
    last_seen_index: dict[tuple[str, str], str] | None = None,
) -> None:
    """Write only the facet-link `entity.json`.

    Never copies a root `entities/<slug>/entity.json`, and never writes
    `observations.jsonl`. `attached_at` stays the journal setup clock: that
    field is when the link was attached, not the day the person was first met.
    `last_seen` is omitted when the facet has no activity and no non-seed
    observation for this entity.
    """
    if last_seen_index is None:
        last_seen_index = facet_entity_last_seen_index(journal_root)
    payload = _facet_link_payload(
        facet_slug,
        ent,
        attached_at=SETUP_COMPLETED_AT_MS,
        updated_at=SETUP_COMPLETED_AT_MS,
        last_seen=last_seen_index.get((facet_slug, ent.slug)),
    )
    _write_json_pretty(
        journal_root / "facets" / facet_slug / "entities" / ent.slug / "entity.json",
        payload,
    )


def _write_facet_entity_link(
    journal_root: Path,
    facet_slug: str,
    ent: CastEntity,
    last_seen_index: dict[tuple[str, str], str] | None = None,
) -> None:
    """Write one `facets/<facet>/entities/<slug>/` link. Overwrites that link."""
    if last_seen_index is None:
        last_seen_index = facet_entity_last_seen_index(journal_root)
    desc = _facet_link_description(facet_slug, ent)
    payload = _facet_link_payload(
        facet_slug,
        ent,
        attached_at=SETUP_COMPLETED_AT_MS,
        updated_at=SETUP_COMPLETED_AT_MS,
        last_seen=last_seen_index.get((facet_slug, ent.slug)),
    )
    ent_dir = journal_root / "facets" / facet_slug / "entities" / ent.slug
    _write_json_pretty(ent_dir / "entity.json", payload)

    obs_texts = _seed_observation_texts(ent, facet_slug)
    if obs_texts:
        obs_lines = [_baseline_observation_line(obs_idx, obs_text) for obs_idx, obs_text in enumerate(obs_texts, start=1)]
        (ent_dir / "observations.jsonl").write_text("\n".join(obs_lines) + "\n", encoding="utf-8")


def ensure_facet_entity_links(journal_root: Path) -> int:
    """Add facet links named in world data when the directory is missing.

    An existing link is left as it was, including one whose facet has no
    activity. Returns how many links were created.
    """
    created = 0
    last_seen_index = facet_entity_last_seen_index(journal_root)
    for ent in sorted(ALL_ENTITIES, key=lambda e: e.slug):
        for facet_slug in ent.facets:
            link = journal_root / "facets" / facet_slug / "entities" / ent.slug / "entity.json"
            if link.is_file():
                continue
            _write_facet_entity_link(journal_root, facet_slug, ent, last_seen_index)
            created += 1
    return created


def _seed_observation_texts(ent: CastEntity, facet_slug: str) -> list[str]:
    """Seed sentences for one facet link.

    The principal carries a distinct role sentence per facet. Every other
    entity carries its seed facts on its primary facet (`ent.facets[0]`) only,
    matching the journal's one-observation-one-facet contract.
    """
    if ent.is_principal:
        return [PRINCIPAL_FACET_ROLES[facet_slug]]
    if ent.facets and facet_slug != ent.facets[0]:
        return []
    if ent.observations:
        return list(ent.observations)
    return [ent.description]


def pick_observation_facet(
    journal_root: Path,
    slug: str,
    day_key: str,
    allowed_facets: list[str] | tuple[str, ...],
) -> str:
    """Choose the single facet where one day's observation for `slug` belongs.

    Checks that day's per-facet entity detections first (`entities/<day>.jsonl`),
    then scores activity participation, `active_entities`, and text mentions in
    `activities/<day>.jsonl`. Ties and unmentioned days fall back to
    `allowed_facets[0]` (the entity's primary facet).
    """
    if not allowed_facets:
        return "company"
    if len(allowed_facets) == 1:
        return allowed_facets[0]

    det_hits: list[str] = []
    for facet_slug in allowed_facets:
        det_path = journal_root / "facets" / facet_slug / "entities" / f"{day_key}.jsonl"
        if not det_path.is_file():
            continue
        for line in det_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("id") == slug:
                det_hits.append(facet_slug)
                break
    if len(det_hits) == 1:
        return det_hits[0]

    ent = CAST_BY_SLUG.get(slug)
    names: list[str] = []
    if ent is not None:
        names = [ent.name.lower()] + [aka.lower() for aka in ent.aka if len(aka) >= 4]

    candidates = det_hits if det_hits else list(allowed_facets)
    scores: dict[str, int] = {}
    for facet_slug in candidates:
        act_path = journal_root / "facets" / facet_slug / "activities" / f"{day_key}.jsonl"
        if not act_path.is_file():
            continue
        score = 0
        for line in act_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            participation = obj.get("participation")
            if isinstance(participation, list) and any(
                isinstance(p, dict) and p.get("entity_id") == slug for p in participation
            ):
                score += 4
            active_entities = obj.get("active_entities")
            if ent is not None and isinstance(active_entities, list) and any(
                isinstance(ae, str) and ae.lower() == ent.name.lower() for ae in active_entities
            ):
                score += 3
            if names:
                story = obj.get("story")
                story_body = story.get("body", "") if isinstance(story, dict) else ""
                blob = " ".join(
                    part for part in (obj.get("title", ""), obj.get("description", ""), story_body) if isinstance(part, str)
                ).lower()
                if any(name in blob for name in names):
                    score += 1
        if score > 0:
            scores[facet_slug] = score

    if scores:
        best = max(scores.values())
        for facet_slug in candidates:
            if scores.get(facet_slug) == best:
                return facet_slug
    if det_hits:
        return det_hits[0]
    return allowed_facets[0]


def _baseline_observation_line(index: int, content: str) -> str:
    return json.dumps(
        {
            "id": index,
            "content": content,
            "source_day": "20250101",
            "observed_at": SETUP_COMPLETED_AT_MS,
        },
        ensure_ascii=False,
    )


def _is_seed_baseline_line(line: str) -> bool:
    """A backdrop seed row (`source_day` 20250101 with an `id`), never a week's own."""
    if not line.strip():
        return False
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return False
    return isinstance(obj, dict) and obj.get("source_day") == "20250101" and "id" in obj


def refresh_seed_observations(
    journal_root: Path,
    only_slugs: set[str] | None = None,
) -> dict[str, Any]:
    """Rewrite `source_day` 20250101 seed rows from world data.

    Weekly observation lines stay byte-for-byte, in their original order.
    `entity.json` is not opened for writing. A file whose seed lines already
    match is not rewritten. A missing `observations.jsonl` is reported and
    not created.
    """
    known = {ent.slug for ent in ALL_ENTITIES}
    if only_slugs is not None:
        unknown = sorted(only_slugs - known)
        if unknown:
            raise ValueError("unknown entity slugs: " + ", ".join(unknown))

    updated: list[str] = []
    unchanged = 0
    missing: list[str] = []
    for ent in sorted(ALL_ENTITIES, key=lambda item: item.slug):
        if only_slugs is not None and ent.slug not in only_slugs:
            continue
        for facet_slug in ent.facets:
            obs_path = journal_root / "facets" / facet_slug / "entities" / ent.slug / "observations.jsonl"
            rel = obs_path.relative_to(journal_root).as_posix()
            seed_texts = _seed_observation_texts(ent, facet_slug)
            if not obs_path.is_file():
                if seed_texts:
                    missing.append(rel)
                continue
            original = obs_path.read_text(encoding="utf-8")
            other = [line for line in original.splitlines() if line.strip() and not _is_seed_baseline_line(line)]
            desired = [
                _baseline_observation_line(index, text)
                for index, text in enumerate(seed_texts, start=1)
            ]
            if not desired and not other:
                obs_path.unlink()
                updated.append(rel)
                continue
            new_text = "\n".join(desired + other) + "\n"
            if new_text == original:
                unchanged += 1
                continue
            obs_path.write_text(new_text, encoding="utf-8")
            updated.append(rel)
    return {
        "updated": updated,
        "updated_count": len(updated),
        "unchanged": unchanged,
        "missing": missing,
    }


def _json_pretty(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def refresh_entity_metadata(
    journal_root: Path,
    only_slugs: set[str] | None = None,
) -> dict[str, Any]:
    """Update descriptions, facet `last_seen`, and seed rows already on disk.

    Root `entity.json` changes only its `description`, and only when the text
    differs. A facet link keeps `attached_at` and `updated_at`. A link with no
    `entity_id` is a root-schema copy and is rebuilt at the setup clock.
    `last_seen` is the latest activity or non-seed observation in that facet,
    and the key is omitted when there is none.

    Seed rows are rewritten only in a file that already has one. A weekly-only
    file, including one whose only `20250101` row has no `id`, is not given a
    seed and is not rewritten. A missing `observations.jsonl` is not created.
    """
    known = {ent.slug for ent in ALL_ENTITIES}
    if only_slugs is not None:
        unknown = sorted(only_slugs - known)
        if unknown:
            raise ValueError("unknown entity slugs: " + ", ".join(unknown))

    last_seen_index = facet_entity_last_seen_index(journal_root)
    root_updated: list[str] = []
    root_unchanged = 0
    root_missing: list[str] = []
    facet_updated: list[str] = []
    facet_unchanged = 0
    facet_missing: list[str] = []
    observations_updated: list[str] = []
    observations_unchanged = 0
    observations_missing: list[str] = []
    observations_left_without_seed: list[str] = []

    for ent in sorted(ALL_ENTITIES, key=lambda item: item.slug):
        if only_slugs is not None and ent.slug not in only_slugs:
            continue
        root_path = journal_root / "entities" / ent.slug / "entity.json"
        root_rel = root_path.relative_to(journal_root).as_posix()
        if not root_path.is_file():
            root_missing.append(root_rel)
        else:
            original = root_path.read_text(encoding="utf-8")
            obj = json.loads(original)
            if isinstance(obj, dict) and obj.get("description") != ent.description:
                obj["description"] = ent.description
                new_text = _json_pretty(obj)
                if new_text != original:
                    root_path.write_text(new_text, encoding="utf-8")
                    root_updated.append(root_rel)
                else:
                    root_unchanged += 1
            else:
                root_unchanged += 1

        for facet_slug in ent.facets:
            link_path = journal_root / "facets" / facet_slug / "entities" / ent.slug / "entity.json"
            link_rel = link_path.relative_to(journal_root).as_posix()
            last_seen = last_seen_index.get((facet_slug, ent.slug))
            if not link_path.is_file():
                facet_missing.append(link_rel)
            else:
                original = link_path.read_text(encoding="utf-8")
                try:
                    stored = json.loads(original)
                except json.JSONDecodeError:
                    stored = None
                if not isinstance(stored, dict) or "entity_id" not in stored:
                    attached_at = SETUP_COMPLETED_AT_MS
                    updated_at = SETUP_COMPLETED_AT_MS
                else:
                    attached_at = stored["attached_at"] if "attached_at" in stored else SETUP_COMPLETED_AT_MS
                    updated_at = stored["updated_at"] if "updated_at" in stored else SETUP_COMPLETED_AT_MS
                payload = _facet_link_payload(
                    facet_slug,
                    ent,
                    attached_at=attached_at,
                    updated_at=updated_at,
                    last_seen=last_seen,
                )
                new_text = _json_pretty(payload)
                if new_text == original:
                    facet_unchanged += 1
                else:
                    link_path.write_text(new_text, encoding="utf-8")
                    facet_updated.append(link_rel)

            obs_path = link_path.parent / "observations.jsonl"
            obs_rel = obs_path.relative_to(journal_root).as_posix()
            seed_texts = _seed_observation_texts(ent, facet_slug)
            if not obs_path.is_file():
                if seed_texts:
                    observations_missing.append(obs_rel)
                continue
            original = obs_path.read_text(encoding="utf-8")
            lines = original.splitlines()
            if not any(_is_seed_baseline_line(line) for line in lines):
                observations_left_without_seed.append(obs_rel)
                continue
            other = [line for line in lines if line.strip() and not _is_seed_baseline_line(line)]
            desired = [
                _baseline_observation_line(index, text)
                for index, text in enumerate(seed_texts, start=1)
            ]
            if not desired and not other:
                obs_path.unlink()
                observations_updated.append(obs_rel)
                continue
            new_text = "\n".join(desired + other) + "\n"
            if new_text == original:
                observations_unchanged += 1
                continue
            obs_path.write_text(new_text, encoding="utf-8")
            observations_updated.append(obs_rel)

    return {
        "root_updated": root_updated,
        "root_updated_count": len(root_updated),
        "root_unchanged": root_unchanged,
        "root_missing": root_missing,
        "facet_updated": facet_updated,
        "facet_updated_count": len(facet_updated),
        "facet_unchanged": facet_unchanged,
        "facet_missing": facet_missing,
        "observations_updated": observations_updated,
        "observations_updated_count": len(observations_updated),
        "observations_unchanged": observations_unchanged,
        "observations_missing": observations_missing,
        "observations_left_without_seed": observations_left_without_seed,
    }


@dataclass(frozen=True)
class DatedEntityNote:
    """One 2025 observation that may be appended when its evidence is on the tree."""

    slug: str
    facet: str
    source_day: str
    content: str
    needles: tuple[str, ...]
    chronicle_needles: tuple[str, ...] = ()


# Representative 1595 events for entities that had only a 1 Jan seed. A row is
# written only when every needle occurs in one non-import activity that day
# (title, description, story body, topics, participation context) and, when
# set, every chronicle needle occurs in one chronicle text file. import_*
# activities are not evidence. Each tree is updated on its own.
DATED_ENTITY_NOTES: tuple[DatedEntityNote, ...] = (
    DatedEntityNote(
        "a_midsummer_nights_dream", "writing", "20251117",
        "The tradesmen and the lion go on the tables. The day he walked stays out of the note.",
        ("Wrote of hard-handed men afraid of the lion", "tradesmen and the lion"),
    ),
    DatedEntityNote(
        "a_midsummer_nights_dream", "writing", "20251201",
        "A page holds the tailor who cannot read, and the man who plays the wall. The scene is not finished.",
        ("Wrote a page of the hard-handed men", "tailor who cannot read", "man who plays the wall"),
    ),
    DatedEntityNote(
        "a_midsummer_nights_dream", "writing", "20251212",
        "The weaver's failure goes on the leaf in prose. The queen is left unwritten, and the play is not closed.",
        ("Wrote the weaver waking", "left the queen unwritten"),
    ),
    DatedEntityNote(
        "a_midsummer_nights_dream", "writing", "20251230",
        "One page runs from the rehearsal to the waking. No ending is written.",
        ("Wrote the page from the workmen to the queen", "one page from the rehearsal to the waking", "did not write an ending"),
    ),
    DatedEntityNote(
        "richard_ii", "writing", "20250319",
        "The second volume falls at the second Richard. Four columns are read standing, and no speech is begun.",
        ("fell at the second Richard", "did not begin a speech"),
    ),
    DatedEntityNote(
        "richard_ii", "writing", "20250604",
        "The deposing, the prison and the end are named, and not drafted.",
        ("Named the deposing, the prison and the end", "did not draft them"),
    ),
    DatedEntityNote(
        "richard_ii", "company", "20250630",
        "The king goes whole. Dick takes the forty leaves.",
        ("Agreed to send the king whole", "Dick took the forty leaves"),
    ),
    DatedEntityNote(
        "richard_ii", "company", "20250827",
        "The joins come back, and Gaunt is played from a stool.",
        ("Got the joins back and played Gaunt from a stool", "You played Gaunt from it"),
    ),
    DatedEntityNote(
        "richard_ii", "company", "20250930",
        "Thursday's bill names Richard the Second. Two kings, no author, no takings.",
        ("Thursday's Richard the Second", "Two kings. No author. No takings."),
    ),
    DatedEntityNote(
        "richard_ii", "company", "20251204",
        "The cut book is opened. The deposition is not in the roll.",
        ("Opened the cut book of Richard the Second", "the deposition is not in the roll"),
    ),
    DatedEntityNote(
        "romeo_and_juliet", "writing", "20251020",
        "The Capulet house goes down as orders and meats. He stays home from the play.",
        ("Wrote the Capulet house", "orders and the meats", "stayed home from the play"),
    ),
    DatedEntityNote(
        "romeo_and_juliet", "company", "20251104",
        "Juliet is set a third under the note. No word is struck.",
        ("Heard Juliet set a third under the note", "struck no word"),
    ),
    DatedEntityNote(
        "romeo_and_juliet", "company", "20251201",
        "The window is kept to eight lines for Juliet.",
        ("Kept the window to eight lines for Juliet",),
    ),
    DatedEntityNote(
        "romeo_and_juliet", "company", "20251203",
        "The tragedy is run in apparel, and stopped on two hearings of one word.",
        ("Ran the tragedy in apparel", "two hearings of one word"),
    ),
    DatedEntityNote(
        "loves_labours_lost", "writing", "20250102",
        "Berowne is folded for the walk back. The speech is not finished.",
        ("Folded Berowne for the walk back", "did not finish the speech"),
    ),
    DatedEntityNote(
        "loves_labours_lost", "company", "20250121",
        "Heminges's line says Navarre ended this day. Nothing is written under it.",
        ("Navarre ended this day", "Nothing was added under it"),
    ),
    DatedEntityNote(
        "loves_labours_lost", "company", "20250421",
        "Navarre is played on a stage twice the Cross Keys.",
        ("Walked the stage and played Navarre", "twice the Cross Keys"),
    ),
    DatedEntityNote(
        "loves_labours_lost", "company", "20251103",
        "Love's Labour's Lost is played. The Rose's title is read, and he does not go.",
        ("played Love's Labour's Lost", "did not go to the other"),
    ),
    DatedEntityNote(
        "loves_labours_lost", "company", "20251120",
        "Navarre is rehearsed as the book already has it.",
        ("Rehearsed Navarre", "Took Navarre as written"),
    ),
    DatedEntityNote(
        "lucrece", "writing", "20250122",
        "No copy of Lucrece is taken from the stall.",
        ("did not take a copy of Lucrece",),
    ),
    DatedEntityNote(
        "venus_and_adonis", "writing", "20250122",
        "Harrison says how the two poems sell, and asks for a third. None is promised.",
        ("Heard how the two poems go", "did not promise a third poem"),
    ),
    DatedEntityNote(
        "venus_and_adonis", "writing", "20250226",
        "Venus will be printed again, smaller.",
        ("Heard Venus will be printed again, smaller",),
    ),
    DatedEntityNote(
        "sonnets", "writing", "20250207",
        "A sonnet is fair-copied by one candle, with no title, number, or name.",
        ("Fair-copied a sonnet by one candle", "did not put a title"),
    ),
    DatedEntityNote(
        "sonnets", "writing", "20250720",
        "The keyboard sonnet is fair-copied onto one leaf. One word in the couplet changes, and no name is put on it.",
        ("Fair-copied the keyboard sonnet", "changed one word in the couplet"),
    ),
    DatedEntityNote(
        "sonnets", "writing", "20250919",
        "A sonnet can lie by leaving a man out. A letter cannot.",
        ("a sonnet can lie by leaving a man out", "a letter cannot"),
    ),
    DatedEntityNote(
        "holinshed", "writing", "20250319",
        "The second volume falls at the second Richard and goes home. No speech is begun.",
        ("second volume", "fell at the second Richard", "did not begin a speech"),
    ),
    DatedEntityNote(
        "holinshed", "writing", "20250513",
        "Holinshed and Daniel lie open at Richard's return from Ireland. No sentence is taken onto the sheet.",
        ("Holinshed and Daniel lay open", "took no sentence onto the sheet"),
    ),
    DatedEntityNote(
        "holinshed", "writing", "20250621",
        "The king is written dying in a fight, and Gib stays on the Holinshed.",
        ("Wrote him dying in a fight", "Stayed on the Holinshed"),
    ),
    DatedEntityNote(
        "goldings_ovid", "writing", "20250113",
        "The Golding stays under Gib. Fourteen lines are on the sheet, and forsworn comes three times.",
        ("The Golding stayed under Gib", "forsworn comes three times"),
    ),
    DatedEntityNote(
        "goldings_ovid", "writing", "20250705",
        "The cat stays on the Golding while Brooke is opened at the Lent blank. No word goes into the dash.",
        ("Opened Brooke at the Lent blank", "The cat stayed on the Golding"),
    ),
    DatedEntityNote(
        "goldings_ovid", "writing", "20251102",
        "Ovid is named among the dead who are in books. The tomb is not opened.",
        ("Named Ovid, Marlowe, Kyd, and Greene", "did not open the tomb"),
    ),
    DatedEntityNote(
        "arthur_brooke", "writing", "20250316",
        "The two houses in Brooke are read, and no speech is added.",
        ("Read the two houses in Brooke", "added no speech"),
    ),
    DatedEntityNote(
        "arthur_brooke", "writing", "20250823",
        "Brooke is opened. No line is taken out of it.",
        ("Opened Brooke", "did not take a line out of it"),
    ),
    DatedEntityNote(
        "arthur_brooke", "writing", "20251005",
        "Brooke is read under the weight. The pen is not dipped.",
        ("Read Brooke under the weight", "did not dip the pen"),
    ),
    DatedEntityNote(
        "norths_plutarch", "writing", "20250504",
        "The Plutarch is coming off in sheets. No price and no day are set.",
        ("the Plutarch is coming off in sheets", "no price and no day"),
    ),
    DatedEntityNote(
        "norths_plutarch", "writing", "20250516",
        "The Plutarch lies unbound under a board. No sentence is copied.",
        ("unbound under a board", "copied no sentence"),
    ),
    DatedEntityNote(
        "the_theatre", "company", "20250421",
        "On the way up to the Theatre, the Rose's bill and the company's own are read at the Bishopsgate post.",
        ("On your way up to the Theatre", "the Rose's and your own company's"),
    ),
    DatedEntityNote(
        "cross_keys_inn", "company", "20250204",
        "The songs are rehearsed at the Cross Keys. A third song is refused.",
        ("Rehearsed the songs at the Cross Keys", "refused a third song"),
    ),
    DatedEntityNote(
        "cross_keys_inn", "company", "20250310",
        "The winter house at the Cross Keys is cleared. Thirteen and four go into the host's hand.",
        ("Cleared the winter house at the Cross Keys", "Thirteen and four"),
    ),
    DatedEntityNote(
        "henley_street", "stratford", "20250330",
        "Mother takes an arm at the Henley Street door, and says the two years.",
        ("Gave Mother an arm at the Henley Street door", "said the two years"),
    ),
    DatedEntityNote(
        "henley_street", "stratford", "20250404",
        "The three shops are paid to the penny, and silence is bought at the Henley Street door.",
        ("bought silence at the Henley Street door", "to the penny"),
    ),
    DatedEntityNote(
        "henley_street", "stratford", "20251124",
        "One pound comes back and one pound is still owed. The Henley Street news is taken and not improved.",
        ("Took one pound back and heard the Henley Street news", "left one pound still owed"),
    ),
    DatedEntityNote(
        "new_place", "stratford", "20250816",
        "She walks him to the great house without its name. He looks a long time, asks neither whose nor what it cost, and offers three years, which are not taken.",
        ("without the name", "asked neither whose nor what it cost", "did not take the three years"),
    ),
    DatedEntityNote(
        "lord_chamberlains_men", "company", "20250315",
        "The company's twenty pound stays under expected and does not go into the purse. Thirty-seven shillings and sixpence is entered as received.",
        ("company's twenty pound stays under expected", "Entered thirty-seven shillings and sixpence as received"),
    ),
    DatedEntityNote(
        "lord_chamberlains_men", "company", "20251229",
        "My lord is content. Ten shillings come out of his purse, and the Queen's three nights stay on the other leaf.",
        ("Heard my lord is content and took ten shillings", "ten shillings of his purse", "Queen's three nights"),
    ),
    DatedEntityNote(
        "edward_hoby", "company", "20251207",
        "Sir Edward summons him to Canon Row. The house and the hour are given, and no guest's name is put in the gap.",
        ("Heard Sir Edward's summons to Canon Row", "whose house"),
    ),
    DatedEntityNote(
        "edward_hoby", "company", "20251209",
        "He presents his father-in-law's men and asks for no preface.",
        ("edward_hoby", "Presented his father-in-law's men, and asked for no preface."),
    ),
    DatedEntityNote(
        "margaret_hoby", "company", "20251209",
        "She moves the candles, places the chair, and keeps the players standing.",
        ("margaret_hoby", "Moved the candles, placed the chair, and kept the players standing."),
    ),
    DatedEntityNote(
        "john_sincler", "company", "20250129",
        "He is told to think of the reckoning. The lawyers are not claimed as a thing seen.",
        ("Told Sincler to think of the reckoning", "did not claim the lawyers"),
    ),
    DatedEntityNote(
        "john_sincler", "company", "20250218",
        "He comes in in black, slower, and then nothing.",
        ("Told Sincler to come slower, then nothing", "come slower, then nothing"),
    ),
    DatedEntityNote(
        "john_sincler", "company", "20251226",
        "He sets the quiet of the last, the owl, and the chair stirring.",
        ("john_sincler", "Set the quiet of the last, and the owl, and the chair stirring."),
    ),
    DatedEntityNote(
        "abraham_sturley", "stratford", "20250805",
        "He asks the price, the measure and the place, and keeps their names off the table.",
        ("abraham_sturley", "Asked the price, the measure and the place, and kept their names off the table."),
    ),
    DatedEntityNote(
        "robert_devereux", "household", "20251117",
        "He runs against Cumberland and does not speak.",
        ("robert_devereux", "Ran against Cumberland. He did not speak to you."),
    ),
    DatedEntityNote(
        "thomas_heneage", "company", "20251017",
        "Sir Thomas Heneage is dead this day at the Savoy. Duty is sent with no request, and the question is who signs.",
        ("Sent duty on Sir Thomas's death and asked who signs", "with no request"),
        ("Sir Thomas Heneage died this day at the Savoy.",),
    ),
    DatedEntityNote(
        "robert_southwell", "writing", "20250220",
        "He is heard condemned, and it is to be tomorrow. The trial was not seen.",
        ("Heard Southwell was condemned", "The answer was tomorrow"),
    ),
    DatedEntityNote(
        "robert_southwell", "writing", "20250221",
        "He is hanged. The hanging is not attended, and a likeness with the play is refused.",
        ("Said Southwell was hanged", "did not go to the hanging", "refused a likeness"),
    ),
    DatedEntityNote(
        "giles_allen", "company", "20250225",
        "Allen's law is left with the family. A price is refused, and two Lent mornings are promised.",
        ("left Allen's law with the family", "refused a price", "two Lent mornings"),
    ),
    DatedEntityNote(
        "giles_allen", "company", "20250510",
        "Allen's four-and-twenty pound a year is heard against the fourteen. A king is offered, and no term is agreed.",
        ("Heard Allen's four-and-twenty pound a year", "against the fourteen", "agreed no term"),
    ),
    DatedEntityNote(
        "giles_allen", "company", "20250512",
        "Four-and-twenty pound is heard again. A long king is offered, and no term.",
        ("Heard four-and-twenty pound and offered a long king", "offered a long king and no term"),
    ),
    DatedEntityNote(
        "francis_langley", "company", "20250719",
        "The goldsmith's name is heard from the boat, and the new timber. The boat is not left.",
        ("goldsmith's name", "stayed in the boat", "Langley"),
    ),
)

_CHRONICLE_TEXT_SUFFIXES = {".md", ".json", ".jsonl", ".txt"}
_CHRONICLE_TEXT_MAX_BYTES = 400_000


def _validate_dated_entity_notes() -> None:
    seen: set[tuple[str, str, str, str]] = set()
    for note in DATED_ENTITY_NOTES:
        ent = CAST_BY_SLUG.get(note.slug)
        if ent is None or note.facet not in ent.facets:
            raise ValueError(f"dated note facet is not on the entity: {note.slug} {note.facet}")
        if len(note.source_day) != 8 or not note.source_day.isdigit():
            raise ValueError(f"dated note source_day is not YYYYMMDD: {note.slug} {note.source_day}")
        if not note.content or not note.needles:
            raise ValueError(f"dated note needs content and activity needles: {note.slug} {note.source_day}")
        if "New Place" in note.content or "Hamnet" in note.content:
            raise ValueError(f"dated note carries a forbidden name: {note.slug} {note.source_day}")
        key = (note.slug, note.facet, note.source_day, note.content)
        if key in seen:
            raise ValueError(f"duplicate dated note: {note.slug} {note.facet} {note.source_day}")
        seen.add(key)


def _observed_at_2100_london_ms(source_day: str) -> int:
    """21:00 Europe/London on `source_day`, in epoch milliseconds. Same clock as weekly notes."""
    moment = datetime(
        int(source_day[0:4]),
        int(source_day[4:6]),
        int(source_day[6:8]),
        21,
        0,
        tzinfo=LONDON_TZ,
    )
    return int(moment.timestamp() * 1000)


def _dated_observation_line(content: str, source_day: str) -> str:
    return json.dumps(
        {
            "content": content,
            "observed_at": _observed_at_2100_london_ms(source_day),
            "source_day": source_day,
        },
        sort_keys=True,
        ensure_ascii=False,
    )


def _activity_record_text(obj: dict[str, Any]) -> str:
    story = obj.get("story") if isinstance(obj.get("story"), dict) else {}
    parts = [
        str(obj.get("title") or ""),
        str(obj.get("description") or ""),
        str(story.get("body") or ""),
    ]
    topics = story.get("topics") or []
    if isinstance(topics, list):
        parts.extend(str(topic) for topic in topics)
    for person in obj.get("participation") or []:
        if isinstance(person, dict):
            parts.append(str(person.get("entity_id") or ""))
            parts.append(str(person.get("context") or ""))
    return "\n".join(parts)


def _day_activity_texts(journal_root: Path, source_day: str) -> list[str]:
    """Non-import activity text for one day, across every facet."""
    texts: list[str] = []
    facets = journal_root / "facets"
    if not facets.is_dir():
        return texts
    for path in sorted(facets.glob(f"*/activities/{source_day}.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if str(obj.get("id") or "").startswith("import_"):
                continue
            texts.append(_activity_record_text(obj))
    return texts


def _day_chronicle_texts(journal_root: Path, source_day: str) -> list[str]:
    day_dir = journal_root / "chronicle" / source_day
    if not day_dir.is_dir():
        return []
    texts: list[str] = []
    for path in sorted(day_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _CHRONICLE_TEXT_SUFFIXES:
            continue
        try:
            if path.stat().st_size > _CHRONICLE_TEXT_MAX_BYTES:
                continue
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return texts


def _needles_in_one(texts: list[str], needles: tuple[str, ...]) -> bool:
    if not needles:
        return True
    return any(all(needle in text for needle in needles) for text in texts)


def dated_note_supported(journal_root: Path, note: DatedEntityNote) -> bool:
    """True when this tree, on this day, holds every needle outside import_* activities."""
    if not _needles_in_one(_day_activity_texts(journal_root, note.source_day), note.needles):
        return False
    if not note.chronicle_needles:
        return True
    return _needles_in_one(_day_chronicle_texts(journal_root, note.source_day), note.chronicle_needles)


def _line_source_day(line: str) -> str:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return ""
    day = obj.get("source_day") if isinstance(obj, dict) else ""
    return day if isinstance(day, str) else ""


def _observation_present(lines: list[str], source_day: str, content: str) -> bool:
    for line in lines:
        if not line.strip() or _is_seed_baseline_line(line):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("source_day") == source_day and obj.get("content") == content:
            return True
    return False


def _insert_dated_observation(lines: list[str], new_line: str, source_day: str) -> list[str]:
    """Keep seed lines and existing other lines. Place the new row by source_day."""
    seeds: list[str] = []
    others: list[str] = []
    for line in lines:
        if not line.strip():
            continue
        if _is_seed_baseline_line(line):
            seeds.append(line)
        else:
            others.append(line)
    placed = False
    merged: list[str] = []
    for line in others:
        if not placed and _line_source_day(line) > source_day:
            merged.append(new_line)
            placed = True
        merged.append(line)
    if not placed:
        merged.append(new_line)
    return seeds + merged


def apply_dated_entity_notes(journal_root: Path) -> dict[str, Any]:
    """Append grounded dated notes, then refresh seeds, descriptions, and last_seen.

    A note is skipped when its needles are not on this tree. An existing
    weekly row is not rewritten. A missing observations file is not created.
    `william_shakespeare` is refreshed with the noted entities so the writing
    role and every last_seen stay on the on-disk index. `last_seen` is omitted
    when the index has none, and is never written as null.
    """
    _validate_dated_entity_notes()
    activity_cache: dict[str, list[str]] = {}
    chronicle_cache: dict[str, list[str]] = {}

    def supported(note: DatedEntityNote) -> bool:
        if note.source_day not in activity_cache:
            activity_cache[note.source_day] = _day_activity_texts(journal_root, note.source_day)
        if not _needles_in_one(activity_cache[note.source_day], note.needles):
            return False
        if not note.chronicle_needles:
            return True
        if note.source_day not in chronicle_cache:
            chronicle_cache[note.source_day] = _day_chronicle_texts(journal_root, note.source_day)
        return _needles_in_one(chronicle_cache[note.source_day], note.chronicle_needles)

    grouped: dict[tuple[str, str], list[DatedEntityNote]] = {}
    for note in DATED_ENTITY_NOTES:
        grouped.setdefault((note.slug, note.facet), []).append(note)

    added: list[str] = []
    already_present = 0
    skipped_no_evidence: list[str] = []
    missing_observations: list[str] = []

    for (slug, facet), notes in grouped.items():
        obs_path = journal_root / "facets" / facet / "entities" / slug / "observations.jsonl"
        link_path = obs_path.parent / "entity.json"
        rel = obs_path.relative_to(journal_root).as_posix()
        if not obs_path.is_file() and not link_path.is_file():
            for note in notes:
                if supported(note):
                    missing_observations.append(f"{rel}:{note.source_day}")
                else:
                    skipped_no_evidence.append(f"{facet}/{slug}/{note.source_day}")
            continue
        lines = obs_path.read_text(encoding="utf-8").splitlines() if obs_path.is_file() else []
        changed = False
        for note in notes:
            label = f"{facet}/{slug}/{note.source_day}"
            if not supported(note):
                skipped_no_evidence.append(label)
                continue
            if _observation_present(lines, note.source_day, note.content):
                already_present += 1
                continue
            new_line = _dated_observation_line(note.content, note.source_day)
            lines = _insert_dated_observation(lines, new_line, note.source_day)
            changed = True
            added.append(f"{rel}:{note.source_day}")
        if changed:
            obs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    slugs = {note.slug for note in DATED_ENTITY_NOTES}
    slugs.add("william_shakespeare")
    metadata = refresh_entity_metadata(journal_root, only_slugs=slugs)
    return {
        "added": added,
        "added_count": len(added),
        "already_present": already_present,
        "skipped_no_evidence": skipped_no_evidence,
        "missing_observations": missing_observations,
        "metadata": metadata,
    }


def deduplicate_observations(journal_root: Path) -> dict[str, Any]:
    """Place each observation on a single facet and refresh facet metadata.

    - Non-principal seed rows (`source_day == "20250101"` with `id`) stay on
      `ent.facets[0]` only; principal keeps one distinct role per facet.
    - Non-seed rows repeated across facets move to the single facet selected
      by `DATED_ENTITY_NOTES` (if listed there) or `pick_observation_facet`.
    - Empty `observations.jsonl` files are removed and `refresh_entity_metadata`
      recomputes every facet link's `last_seen`.
    """
    dated_lookup = {
        (note.slug, note.source_day, note.content): note.facet
        for note in DATED_ENTITY_NOTES
    }
    rows_before = 0
    rows_after = 0
    files_updated: list[str] = []
    files_removed: list[str] = []

    for ent in sorted(ALL_ENTITIES, key=lambda item: item.slug):
        non_seed_groups: dict[tuple[str, str], tuple[list[str], str]] = {}
        existing_by_facet: dict[str, str | None] = {}
        for facet_slug in ent.facets:
            obs_path = journal_root / "facets" / facet_slug / "entities" / ent.slug / "observations.jsonl"
            if not obs_path.is_file():
                existing_by_facet[facet_slug] = None
                continue
            text = obs_path.read_text(encoding="utf-8")
            existing_by_facet[facet_slug] = text
            for line in text.splitlines():
                if not line.strip():
                    continue
                rows_before += 1
                if _is_seed_baseline_line(line):
                    continue
                obj = json.loads(line)
                key = (str(obj.get("source_day", "")), str(obj.get("content", "")))
                if key not in non_seed_groups:
                    non_seed_groups[key] = ([facet_slug], line)
                else:
                    non_seed_groups[key][0].append(facet_slug)

        target_non_seed: dict[str, list[str]] = {f: [] for f in ent.facets}
        for (source_day, content), (seen_facets, raw_line) in non_seed_groups.items():
            dated_facet = dated_lookup.get((ent.slug, source_day, content))
            if dated_facet is not None and dated_facet in target_non_seed:
                chosen = dated_facet
            elif len(seen_facets) == 1:
                chosen = seen_facets[0]
            else:
                chosen = pick_observation_facet(journal_root, ent.slug, source_day, list(ent.facets))
            target_non_seed[chosen].append(raw_line)

        for facet_slug in ent.facets:
            obs_path = journal_root / "facets" / facet_slug / "entities" / ent.slug / "observations.jsonl"
            rel = obs_path.relative_to(journal_root).as_posix()
            seed_texts = _seed_observation_texts(ent, facet_slug)
            desired_seeds = [
                _baseline_observation_line(index, text)
                for index, text in enumerate(seed_texts, start=1)
            ]
            non_seed_lines = sorted(
                target_non_seed[facet_slug],
                key=lambda ln: (
                    str(json.loads(ln).get("source_day", "")),
                    int(json.loads(ln).get("observed_at", 0)),
                    str(json.loads(ln).get("content", "")),
                ),
            )
            out_lines = desired_seeds + non_seed_lines
            rows_after += len(out_lines)
            if not out_lines:
                if obs_path.is_file():
                    obs_path.unlink()
                    files_removed.append(rel)
                continue
            new_text = "\n".join(out_lines) + "\n"
            if existing_by_facet.get(facet_slug) != new_text:
                obs_path.parent.mkdir(parents=True, exist_ok=True)
                obs_path.write_text(new_text, encoding="utf-8")
                files_updated.append(rel)

    metadata = refresh_entity_metadata(journal_root)
    return {
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_removed": rows_before - rows_after,
        "files_updated": files_updated,
        "files_updated_count": len(files_updated),
        "files_removed": files_removed,
        "files_removed_count": len(files_removed),
        "metadata": metadata,
    }


def write_entities_and_facets(journal_root: Path) -> dict[str, int]:
    """Write all `entities/<id>/entity.json` and `facets/<facet>/` files."""
    entity_count = 0

    for ent in sorted(ALL_ENTITIES, key=lambda e: e.slug):
        entity_obj: dict[str, Any] = {
            "id": ent.slug,
            "name": ent.name,
            "type": ent.entity_type,
            "aka": list(ent.aka),
            "description": ent.description,
            "created_at": SETUP_COMPLETED_AT_MS,
        }
        if ent.is_principal:
            entity_obj["is_principal"] = True
        _write_json_pretty(journal_root / "entities" / ent.slug / "entity.json", entity_obj)
        entity_count += 1

    facet_link_count = 0
    for facet_slug, fdef in sorted(FACET_DEFINITIONS.items()):
        facet_dir = journal_root / "facets" / facet_slug
        facet_json = {
            "id": fdef["id"],
            "title": fdef["title"],
            "description": fdef["description"],
            "color": fdef["color"],
            "emoji": fdef["emoji"],
            "muted": False,
        }
        _write_json_pretty(facet_dir / "facet.json", facet_json)

        act_lines = []
        for act in fdef["activities"]:
            act_lines.append(
                json.dumps(
                    {
                        "id": act["id"],
                        "name": act["name"],
                        "description": act["description"],
                        "priority": act.get("priority", "medium"),
                    },
                    ensure_ascii=False,
                )
            )
        act_path = facet_dir / "activities" / "activities.jsonl"
        act_path.parent.mkdir(parents=True, exist_ok=True)
        act_path.write_text("\n".join(act_lines) + "\n", encoding="utf-8")

    last_seen_index = facet_entity_last_seen_index(journal_root)
    for facet_slug in sorted(FACET_DEFINITIONS):
        for ent in sorted(ALL_ENTITIES, key=lambda e: e.slug):
            if facet_slug not in ent.facets:
                continue
            _write_facet_entity_link(journal_root, facet_slug, ent, last_seen_index)
            facet_link_count += 1

    return {
        "entities": entity_count,
        "facets": len(FACET_DEFINITIONS),
        "facet_entity_links": facet_link_count,
    }


def write_stream_chain(
    journal_root: Path,
    stream_name: str,
    segments: list[tuple[str, str]],
    source: str | None,
    registry: ContractRegistry,
    kind: str = "observer",
    platform: str | None = None,
) -> None:
    """Write `<segment>/stream.json` chain and `streams/<stream_name>.json`."""
    sorted_segments = sorted(set(segments))
    prev_day: str | None = None
    prev_seg: str | None = None

    for seq_idx, (day_key, seg_key) in enumerate(sorted_segments, start=1):
        marker = {
            "stream": stream_name,
            "prev_day": prev_day,
            "prev_segment": prev_seg,
            "seq": seq_idx,
        }
        label = f"chronicle/{day_key}/{stream_name}/{seg_key}/stream.json"
        registry.validate_bundle_json("stream-json", marker, label)
        marker_path = journal_root / "chronicle" / day_key / stream_name / seg_key / "stream.json"
        _write_json_compact(marker_path, marker)
        prev_day = day_key
        prev_seg = seg_key

    record: dict[str, Any] = {
        "name": stream_name,
        "kind": kind,
        "host": None,
        "platform": platform,
        "created_at": SETUP_COMPLETED_AT_MS,
        "last_day": prev_day,
        "last_segment": prev_seg,
        "seq": max(1, len(sorted_segments)),
        "cid": _deterministic_cid(stream_name),
    }
    if source is not None:
        record["source"] = source

    validate_stream_record(record, f"streams/{stream_name}.json")
    _write_json_pretty(journal_root / "streams" / f"{stream_name}.json", record)


def write_calendar_backdrop(
    journal_root: Path,
    calendar_json_path: Path,
    registry: ContractRegistry,
) -> dict[str, int]:
    """Write all calendar notes into `chronicle/<day>/calendar/<seg>/calendar_<sha256>.jsonl`."""
    chronicle_root = journal_root / "chronicle"
    if chronicle_root.is_dir():
        for day_dir in sorted(chronicle_root.iterdir()):
            if not day_dir.is_dir():
                continue
            cal_dir = day_dir / "calendar"
            if cal_dir.is_dir():
                shutil.rmtree(cal_dir)
            if not any(day_dir.iterdir()):
                day_dir.rmdir()

    payload = json.loads(calendar_json_path.read_text(encoding="utf-8"))
    events = payload["events"] if isinstance(payload, dict) else payload

    segments_written: set[tuple[str, str]] = set()
    files_written = 0

    def note_moment(naive_raw: str) -> tuple[str, str, str]:
        """The day, five-minute segment and `changed_at` a note recorded at `naive_raw` is stored under."""
        naive = datetime.fromisoformat(naive_raw)
        if naive.year < 2025:
            return "20250101", "070000_300", "2025-01-01T07:00:00+00:00"
        local_dt = naive.replace(tzinfo=LONDON_TZ)
        minute_bucket = (local_dt.minute // 5) * 5
        return local_dt.strftime("%Y%m%d"), f"{local_dt.hour:02d}{minute_bucket:02d}00_300", local_dt.isoformat()

    def write_note(note_obj: dict[str, Any], day_key: str, seg_key: str) -> None:
        nonlocal files_written
        raw_line = (json.dumps(note_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode(
            "utf-8"
        )
        sha_hex = hashlib.sha256(raw_line).hexdigest()
        filename = f"calendar_{sha_hex}.jsonl"
        validate_calendar_file_bytes(filename, raw_line, day_key, seg_key)
        out_path = journal_root / "chronicle" / day_key / "calendar" / seg_key / filename
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw_line)
        segments_written.add((day_key, seg_key))
        files_written += 1

    for ev in events:
        status = ev.get("status", "confirmed")
        if status not in ("confirmed", "cancelled"):
            raise ValueError(f"{ev['id']}: unknown calendar status {status!r}")
        if status == "cancelled" and not ev.get("modified"):
            raise ValueError(f"{ev['id']}: a cancelled event needs the 'modified' time it was struck")
        day_key, seg_key, changed_at = note_moment(ev["created"])

        all_day = bool(ev.get("all_day", False))
        ev_date = date.fromisoformat(ev["date"])
        if all_day:
            start_str = ev["date"]
            end_date_raw = ev.get("end_date") or ev["date"]
            end_inclusive = date.fromisoformat(end_date_raw)
            # `calendar.rs:675-680` treats `When::Date` `end` as exclusive when > start
            end_str: str | None = (end_inclusive + timedelta(days=1)).isoformat()
            time_zone_val: str | None = None
        else:
            sh, sm = (int(p) for p in ev["start"].split(":"))
            eh, em = (int(p) for p in ev["end"].split(":"))
            start_dt = datetime(ev_date.year, ev_date.month, ev_date.day, sh, sm, 0, tzinfo=LONDON_TZ)
            end_day = ev_date + timedelta(days=1) if (eh, em) < (sh, sm) else ev_date
            end_dt = datetime(end_day.year, end_day.month, end_day.day, eh, em, 0, tzinfo=LONDON_TZ)
            start_str = start_dt.isoformat()
            end_str = end_dt.isoformat()
            time_zone_val = "Europe/London"

        attendees_list = []
        for slug in ev.get("attendees") or []:
            if slug in CAST_BY_SLUG:
                attendees_list.append({"name": CAST_BY_SLUG[slug].name, "email": None})
            else:
                attendees_list.append({"name": slug.replace("_", " ").title(), "email": None})

        location_label: str | None = ev.get("location")
        if not location_label:
            pslug = ev.get("place_slug")
            if pslug and pslug in CANON_PLACES:
                location_label = CANON_PLACES[pslug].name

        note_obj = {
            "all_day": all_day,
            "attendees": attendees_list,
            "calendar": ev.get("calendar") or "The year's book",
            "change": "added",
            "changed_at": changed_at,
            "end": end_str,
            "event": ev["id"],
            "location": location_label,
            "notes": ev.get("description") or ev.get("notes") or None,
            "occurrence": None,
            "organizer": None,
            "repeats": ev.get("rrule") or None,
            "start": start_str,
            "time_zone": time_zone_val,
            "title": ev.get("title") or ev["summary"],
            "url": None,
            "v": 1,
        }
        write_note(note_obj, day_key, seg_key)

        if status == "cancelled":
            # A struck event: the calendar removed it at `modified`. A removal carries no
            # schedule (`calendar.rs` reads none), so the journal stops listing the event
            # and keeps the note as "Calendar event removed" at that moment.
            removed_day, removed_seg, removed_at = note_moment(ev["modified"])
            removed_obj = {
                **{key: None for key in note_obj},
                "attendees": [],
                "calendar": note_obj["calendar"],
                "change": "removed",
                "changed_at": removed_at,
                "event": ev["id"],
                "title": note_obj["title"],
                "v": 1,
            }
            write_note(removed_obj, removed_day, removed_seg)

    write_stream_chain(
        journal_root=journal_root,
        stream_name="calendar",
        segments=sorted(segments_written),
        source="calendar",
        registry=registry,
        kind="observer",
    )

    return {
        "events": files_written,
        "segments": len(segments_written),
    }


_MONTH_MAP = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}


def _parse_hhmm(text: str) -> time:
    hh, mm = text.strip().split(":")
    return time(int(hh), int(mm))


def parse_places_column(places_str: str) -> list[PlaceStop]:
    """Parse a `dayplan.md` 'Places, in order' string into ordered `PlaceStop` items."""
    if places_str.strip().lower() in ("", "gap", "unplaced", "none"):
        return []
    parts = [p.strip() for p in places_str.split("·") if p.strip()]
    stops: list[PlaceStop] = []
    pending_mode = "walk"

    for part in parts:
        slug_match = re.search(r"`([a-z0-9_]+)`", part)
        if not slug_match:
            if "wherry" in part.lower() or "boat" in part.lower():
                pending_mode = "wherry"
            else:
                pending_mode = "walk"
            if "past midnight" in part.lower() and "ludgate" in part.lower():
                stops.append(
                    PlaceStop(
                        place_slug="pauls_churchyard",
                        start_time=time(23, 55),
                        end_time=time(23, 59),
                        is_waypoint=True,
                        transit_mode_before=pending_mode,
                    )
                )
                pending_mode = "walk"
            continue

        place_slug = slug_match.group(1)
        if place_slug not in CANON_PLACES:
            raise ValueError(f"Unknown place slug {place_slug!r} in dayplan clause {part!r}")
        is_route_track = CANON_PLACES[place_slug].lat is None or CANON_PLACES[place_slug].lon is None

        mode_for_this = "wherry" if "wherry" in part.lower() else pending_mode
        pending_mode = "walk"

        after_slug = part[slug_match.end() :].strip()
        after_slug_clean = re.sub(r"\([^)]*\)", "", after_slug)
        if is_route_track:
            span_match = re.search(r"(\d{2}:\d{2})\s*[–-]\s*(\d{2}:\d{2})", after_slug_clean)
            if span_match:
                stops.append(
                    PlaceStop(
                        place_slug=place_slug,
                        start_time=_parse_hhmm(span_match.group(1)),
                        end_time=_parse_hhmm(span_match.group(2)),
                        is_waypoint=True,
                        transit_mode_before=mode_for_this,
                    )
                )
            continue
        if "all day" in after_slug_clean:
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=time(0, 0),
                    end_time=time(23, 55),
                    is_waypoint=False,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        to_match = re.search(r"\bto\s+(\d{2}:\d{2})\b", after_slug_clean)
        from_match = re.search(r"\bfrom\s+(\d{2}:\d{2})\b", after_slug_clean)
        span_match = re.search(r"(\d{2}:\d{2})\s*[–-]\s*(\d{2}:\d{2})", after_slug_clean)

        if from_match and to_match and not span_match:
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=_parse_hhmm(from_match.group(1)),
                    end_time=_parse_hhmm(to_match.group(1)),
                    is_waypoint=False,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        if to_match and not span_match:
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=time(0, 0),
                    end_time=_parse_hhmm(to_match.group(1)),
                    is_waypoint=False,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        if from_match:
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=_parse_hhmm(from_match.group(1)),
                    end_time=time(23, 55),
                    is_waypoint=False,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        if span_match:
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=_parse_hhmm(span_match.group(1)),
                    end_time=_parse_hhmm(span_match.group(2)),
                    is_waypoint=False,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        point_match = re.search(r"\b(\d{2}:\d{2})\b", after_slug_clean)
        if point_match:
            pt = _parse_hhmm(point_match.group(1))
            dt_end = (datetime.combine(date(2025, 1, 1), pt) + timedelta(minutes=5)).time()
            stops.append(
                PlaceStop(
                    place_slug=place_slug,
                    start_time=pt,
                    end_time=dt_end,
                    is_waypoint=True,
                    transit_mode_before=mode_for_this,
                )
            )
            continue

        raise ValueError(f"Could not parse time span for {place_slug!r} in clause {part!r}")

    return stops


def parse_dayplan_markdown(dayplan_path: Path, year: int = 2025) -> list[DayPlanRow]:
    """Parse `content/weeks/<week>/dayplan.md`."""
    rows: list[DayPlanRow] = []
    text = dayplan_path.read_text(encoding="utf-8")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        date_cell, day_type_cell, steps_cell, places_cell, sources_cell = cells[:5]
        if date_cell.lower() == "date" or set(date_cell) <= {"-", " "}:
            continue
        m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})", date_cell)
        if not m:
            raise ValueError(f"Cannot parse date cell {date_cell!r} in {dayplan_path}")
        day_num = int(m.group(1))
        month_num = _MONTH_MAP[m.group(2).title()]
        date_iso = date(year, month_num, day_num).isoformat()

        steps_clean = steps_cell.strip()
        if steps_clean.lower().startswith("band"):
            explicit_steps = None
        else:
            num_m = re.search(r"([\d,]+)", steps_clean)
            if not num_m:
                raise ValueError(f"Cannot parse steps cell {steps_cell!r} on {date_iso}")
            explicit_steps = int(num_m.group(1).replace(",", ""))

        stops = parse_places_column(places_cell)
        rows.append(
            DayPlanRow(
                date_iso=date_iso,
                day_type_label=day_type_cell,
                explicit_steps=explicit_steps,
                stops=stops,
                raw_places=places_cell,
                sources=sources_cell,
            )
        )
    return rows


def load_year_dayplan_rows(
    dayplans_weeks_dir: Path = DEFAULT_DAYPLANS_WEEKS_DIR,
    march_hand_dayplan_md: Path = DEFAULT_DAYPLAN_MD,
) -> list[DayPlanRow]:
    """Load all 365 day plan rows from `content/dayplans/weeks/*.md`, governed on 9–15 Mar by the hand plan."""
    rows_by_date: dict[str, DayPlanRow] = {}
    for wk_file in sorted(dayplans_weeks_dir.glob("*.md")):
        for row in parse_dayplan_markdown(wk_file):
            rows_by_date[row.date_iso] = row
    if march_hand_dayplan_md.is_file():
        for row in parse_dayplan_markdown(march_hand_dayplan_md):
            rows_by_date[row.date_iso] = row
    return [rows_by_date[d] for d in sorted(rows_by_date)]


def _packed_segments(date_iso: str):
    week = PACKED_DAYS.get(date_iso)
    if week is None:
        return []
    # Use the same segment parser as conversion, after backdrop has loaded.
    if __package__ in (None, ""):
        from converter import parse_day_markdown
    else:
        from .converter import parse_day_markdown
    path = PROJECT_ROOT / "content" / "weeks" / week / "merged" / f"{date_iso}.md"
    return parse_day_markdown(path).segments


# A wake within this of a morning segment is pulled back to the segment.
# An evening segment that ends within this of bedtime pushes bedtime out.
# Interior wakings closer than this are one waking, not two sleeps.
_WAKE_PULL = timedelta(minutes=45)
_BED_PUSH = timedelta(minutes=60)
_HOLE_MERGE = timedelta(minutes=30)

_DAY_FILE_INDEX: dict[str, Path] | None = None
_OBSTACLE_CACHE: dict[str, list[tuple[datetime, datetime, str]]] = {}
_IMPORT_OBSTACLES: dict[str, list[tuple[datetime, datetime, str]]] | None = None
_LIVED_IN_OBSTACLES: dict[str, list[tuple[datetime, datetime, str]]] | None = None


def _wake_jitter_minutes(day: date) -> int:
    """±10 to ±15 minutes, or 0 when the day names its own wake.

    Seeded apart from the body-metrics draw, so steps, resting heart rate,
    HRV and the stage minutes do not move.
    """
    iso = day.isoformat()
    if "wake_time" in SPECIAL_DAY_BODY_OVERRIDES.get(iso, {}):
        return 0
    seed = int(hashlib.sha256(f"william-journal:wake-jitter:{iso}".encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    magnitude = rng.randint(10, 15)
    sign = -1 if rng.randrange(2) == 0 else 1
    return sign * magnitude


def _day_file_index() -> dict[str, Path]:
    global _DAY_FILE_INDEX
    if _DAY_FILE_INDEX is None:
        found: dict[str, Path] = {}
        for path in (PROJECT_ROOT / "content" / "weeks").glob("*/merged/*.md"):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem):
                continue
            if path.stem in found:
                raise RuntimeError(f"two merged day files for {path.stem}")
            found[path.stem] = path
        _DAY_FILE_INDEX = found
    return _DAY_FILE_INDEX


def _import_obstacles() -> dict[str, list[tuple[datetime, datetime, str]]]:
    """Manifest items, keyed by the day they are stored on. Photos are instants."""
    global _IMPORT_OBSTACLES
    if _IMPORT_OBSTACLES is not None:
        return _IMPORT_OBSTACLES
    path = PROJECT_ROOT / "content" / "imports" / "manifest.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    by_day: dict[str, list[tuple[datetime, datetime, str]]] = {}
    for item in payload["items"]:
        stream = item["stream"]
        if stream in ("phone", "import.apple_health", "calendar"):
            continue
        day_iso = item["day_iso"]
        start = datetime.combine(date.fromisoformat(day_iso), _parse_hhmm(item["start_hhmm"]), tzinfo=LONDON_TZ)
        duration = int(item["duration_sec"])
        if duration == 0 and stream == "import.image":
            kind, end = "instant", start
        elif duration == 0:
            kind, end = "point", start
        else:
            kind, end = "span", start + timedelta(seconds=duration)
        by_day.setdefault(day_iso, []).append((start, end, kind))
    _IMPORT_OBSTACLES = by_day
    return by_day


def _assigned_obstacles(day_iso: str) -> list[tuple[datetime, datetime, str]]:
    """Chronicle segments whose assigned day is `day_iso`, plus that day's imports.

    Photos use the journal's instant predicate (`HHMMSS_0`), not the markdown minute.
    """
    if day_iso in _OBSTACLE_CACHE:
        return _OBSTACLE_CACHE[day_iso]
    if __package__ in (None, ""):
        from converter import parse_day_markdown
    else:
        from .converter import parse_day_markdown

    obstacles: list[tuple[datetime, datetime, str]] = []
    files = []
    own = _day_file_index().get(day_iso)
    if own is not None:
        files.append(own)
    previous = (date.fromisoformat(day_iso) - timedelta(days=1)).isoformat()
    prev_path = _day_file_index().get(previous)
    if prev_path is not None:
        files.append(prev_path)
    for path in files:
        for seg in parse_day_markdown(path).segments:
            if seg.day_iso != day_iso:
                continue
            start = datetime.combine(date.fromisoformat(seg.day_iso), _parse_hhmm(seg.start_hhmm), tzinfo=LONDON_TZ)
            if seg.kind == "photo":
                obstacles.append((start, start, "instant"))
            else:
                obstacles.append((start, start + timedelta(seconds=seg.duration_sec), "span"))
    obstacles.extend(_import_obstacles().get(day_iso, []))
    obstacles.extend(_lived_in_obstacles().get(day_iso, []))
    _OBSTACLE_CACHE[day_iso] = obstacles
    return obstacles


def _lived_in_obstacles() -> dict[str, list[tuple[datetime, datetime, str]]]:
    """Agent notes and searches `lived_in.py` writes after the day files are converted.

    They are chronicle segments. A bedtime that moves earlier can cover the 21:15
    search and the 21:16 note, so the clamp has to see them.
    """
    global _LIVED_IN_OBSTACLES
    if _LIVED_IN_OBSTACLES is not None:
        return _LIVED_IN_OBSTACLES
    if __package__ in (None, ""):
        from lived_in import MEMORY_SEGMENT, NOTES, SEARCH_SEGMENT, VISITS
    else:
        from .lived_in import MEMORY_SEGMENT, NOTES, SEARCH_SEGMENT, VISITS

    def _span(day_compact: str, segment: str) -> tuple[str, datetime, datetime]:
        iso = f"{day_compact[:4]}-{day_compact[4:6]}-{day_compact[6:]}"
        hour, minute, second = int(segment[0:2]), int(segment[2:4]), int(segment[4:6])
        duration = int(segment.split("_", 1)[1])
        start = datetime.combine(date.fromisoformat(iso), time(hour, minute, second), tzinfo=LONDON_TZ)
        return iso, start, start + timedelta(seconds=duration)

    by_day: dict[str, list[tuple[datetime, datetime, str]]] = {}
    for day_compact, _note in NOTES:
        iso, start, end = _span(day_compact, MEMORY_SEGMENT)
        by_day.setdefault(iso, []).append((start, end, "span"))
    for day_compact, _facet, _activity, _query in VISITS:
        iso, start, end = _span(day_compact, SEARCH_SEGMENT)
        by_day.setdefault(iso, []).append((start, end, "span"))
    _LIVED_IN_OBSTACLES = by_day
    return by_day


def _obstacles_for_sleep(day: date) -> list[tuple[datetime, datetime, str]]:
    """Segments that can meet the sleep ending on `day`: that morning and the evening before."""
    previous = (day - timedelta(days=1)).isoformat()
    return [*_assigned_obstacles(previous), *_assigned_obstacles(day.isoformat())]


def _obstacle_overlaps(
    bed: datetime,
    wake: datetime,
    start: datetime,
    end: datetime,
    kind: str,
) -> bool:
    """The journal predicate. Instants include the start; a point must be strictly inside."""
    if kind == "instant":
        return bed <= start < wake
    if kind == "point":
        return bed < start < wake
    return start < wake and end > bed


def _merge_removals(
    bed: datetime,
    wake: datetime,
    removals: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """Drop interior wakings from `[bed, wake)`. A zero-width removal only splits."""
    clipped: list[tuple[datetime, datetime]] = []
    for start, end in removals:
        start = max(start, bed)
        end = min(end, wake)
        if end < start:
            continue
        clipped.append((start, end))
    clipped.sort()
    merged: list[list[datetime]] = []
    for start, end in clipped:
        if not merged:
            merged.append([start, end])
            continue
        prev_start, prev_end = merged[-1]
        gap = start - prev_end
        both_real = end > start and prev_end > prev_start
        if both_real and timedelta(0) <= gap < _HOLE_MERGE:
            merged[-1][1] = max(prev_end, end)
        elif start <= prev_end:
            merged[-1][1] = max(prev_end, end)
        else:
            merged.append([start, end])
    intervals: list[tuple[datetime, datetime]] = []
    cursor = bed
    for start, end in merged:
        if start > cursor:
            intervals.append((cursor, start))
        cursor = max(cursor, end if end > start else start)
    if cursor < wake:
        intervals.append((cursor, wake))
    return [(start, end) for start, end in intervals if end > start]


def _clamp_sleep_window(
    day: date,
    bed: datetime,
    wake: datetime,
    obstacles: list[tuple[datetime, datetime, str]],
) -> list[tuple[datetime, datetime]]:
    """Pull a near wake, push a near bedtime, and split what is left in the middle.

    Wake only moves earlier. Bed only moves later. A window that closes is an
    error, not a silent empty night.
    """
    anchor_bed, anchor_wake = bed, wake
    overlapping = [
        item for item in obstacles if _obstacle_overlaps(bed, wake, item[0], item[1], item[2])
    ]
    wake_side = [item for item in overlapping if item[0] >= anchor_wake - _WAKE_PULL]
    if wake_side:
        wake = min(item[0] for item in wake_side)
    bed_side = []
    for item in overlapping:
        if item in wake_side:
            continue
        start, end, kind = item
        if kind == "instant":
            finished = start
        elif kind == "point":
            finished = start
        else:
            finished = end
        if finished <= anchor_bed + _BED_PUSH:
            bed_side.append(item)
    for start, end, kind in bed_side:
        if kind == "instant":
            bed = max(bed, start + timedelta(seconds=1))
        elif kind == "point":
            bed = max(bed, start)
        else:
            bed = max(bed, end)
    if wake <= bed:
        raise RuntimeError(
            f"{day.isoformat()}: sleep window collapsed to {bed.isoformat()} .. {wake.isoformat()}"
        )
    removals: list[tuple[datetime, datetime]] = []
    for start, end, kind in obstacles:
        if not _obstacle_overlaps(bed, wake, start, end, kind):
            continue
        if kind == "instant":
            removals.append((start, start + timedelta(seconds=1)))
        elif kind == "point":
            removals.append((start, start))
        else:
            removals.append((start, end))
    intervals = _merge_removals(bed, wake, removals)
    if not intervals:
        raise RuntimeError(f"{day.isoformat()}: sleep window {bed.isoformat()} .. {wake.isoformat()} left nothing")
    for left, right in intervals:
        for start, end, kind in obstacles:
            if _obstacle_overlaps(left, right, start, end, kind):
                raise RuntimeError(
                    f"{day.isoformat()}: sleep {left.isoformat()} .. {right.isoformat()} "
                    f"still meets {start.isoformat()} ({kind})"
                )
    return intervals


def _sleep_intervals(day: date, metrics: dict[str, Any]) -> list[tuple[datetime, datetime]]:
    """The night that ends on `day`, after jitter and after the chronicle is kept clear of it."""
    nominal = datetime.combine(day, _parse_hhmm(metrics["wake_time"]), tzinfo=LONDON_TZ)
    wake = nominal + timedelta(minutes=_wake_jitter_minutes(day))
    bed = wake - timedelta(minutes=int(metrics["sleep_min"]))
    return _clamp_sleep_window(day, bed, wake, _obstacles_for_sleep(day))


def _heart_rate_rows(
    day: date,
    metrics: dict[str, Any],
    day_type: str,
    stops: list[PlaceStop],
    intervals: list[tuple[datetime, datetime]],
    next_intervals: list[tuple[datetime, datetime]],
) -> list[dict[str, Any]]:
    """Five-minute waking samples and half-hour sleep samples, on a UTC clock."""
    def local_clock(at: time) -> datetime:
        return datetime.combine(day, at, tzinfo=LONDON_TZ)

    cutoff = local_clock(time.min) + timedelta(days=1)
    rest, typical, peak = (metrics[key] for key in ("rhr_bpm", "hr_avg_bpm", "hr_max_bpm"))
    spans: list[tuple[datetime, datetime, int]] = []
    for previous, following in zip(stops, stops[1:]):
        p = CANON_PLACES[previous.place_slug]
        q = CANON_PLACES[following.place_slug]
        start = local_clock(previous.start_time if previous.is_waypoint else previous.end_time)
        end = local_clock(following.start_time)
        if previous.place_slug == following.place_slug or end <= start:
            continue
        if day_type == "Foot road day":
            target = peak - 16
        elif day_type in ("Riding day", "Boat day") or following.transit_mode_before == "wherry":
            target = typical + 10
        else:
            target = max(typical + 13, peak - 25)
            if p.lat is not None and p.lon is not None and q.lat is not None and q.lon is not None:
                mins = max(5, round(distance_m(p.lat, p.lon, q.lat, q.lon) / 72))
                start = max(start, end - timedelta(minutes=mins))
        spans.append((start, end, target))

    for stop in stops:
        start, end = local_clock(stop.start_time), local_clock(stop.end_time)
        if day_type in ("Playing day", "Court day") and start.hour >= 13 and stop.place_slug in (
            "the_theatre", "cross_keys_inn", "richmond_palace", "whitehall_palace",
        ):
            spans.append((start, end, peak - 6))
        elif day_type == "Rehearsal-heavy day" and stop.place_slug in ("the_theatre", "cross_keys_inn"):
            spans.append((start, end, peak - 17))
        elif day_type == "Rose day" and stop.place_slug == "the_rose":
            spans.append((start, end, typical + 3))

    for seg in _packed_segments(day.isoformat()):
        start = local_clock(_parse_hhmm(seg.start_hhmm))
        end = start + timedelta(seconds=seg.duration_sec)
        motion = (seg.heading_title + " " + seg.sense_summary).lower()
        if re.search(r"(?:walk(?:s|ed|ing)?|on foot|up the (?:path|lane|lime walk)|along the hedge)", motion):
            target = max(typical + 13, peak - 25)
        elif seg.kind in ("frame", "note"):
            target = rest + 6 if seg.surface != "stage" else typical + 3
        elif seg.kind == "meeting":
            target = typical
        else:
            continue
        spans.append((start, end, target))
    # One calm sedentary evening in the world is explicitly a high-rate interval.
    if day.isoformat() == "2025-06-29":
        spans.append((local_clock(time(21, 30)), local_clock(time(23, 15)), peak - 6))

    rng = random.Random(f"william-journal:heart-rate:{day.isoformat()}")
    output = []

    def _utc_spans(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
        return [(start.astimezone(timezone.utc), end.astimezone(timezone.utc)) for start, end in spans]

    today_utc = _utc_spans(intervals)
    next_utc = _utc_spans(next_intervals)
    edges = [edge for span in (*today_utc, *next_utc) for edge in span]
    end_utc = cutoff.astimezone(timezone.utc)
    at = local_clock(time.min).astimezone(timezone.utc)
    while at < end_utc:
        local = at.astimezone(LONDON_TZ)
        asleep = any(start <= at < end for start, end in (*today_utc, *next_utc))
        if asleep:
            target = metrics["hr_min_bpm"] + 2
        else:
            active = [rate for start, end, rate in spans if start <= local < end]
            target = max(active, default=rest + 8)
        rate = min(peak, max(metrics["hr_min_bpm"], target + rng.randint(-4, 4)))
        output.append({
            "at": local.isoformat(timespec="seconds"),
            "id": f"hr-{day:%Y%m%d}-{len(output):03d}",
            "kind": "reading",
            "label": "heart rate",
            "source": "apple_health",
            "type": "HKQuantityTypeIdentifierHeartRate",
            "unit": "count/min",
            "v": 1,
            "value": str(rate),
        })
        # Land on every sleep edge, including a waking in the middle of the night,
        # even when that edge is off the five-minute grid.
        interval = timedelta(minutes=30 if asleep else 5)
        next_boundary = min((edge for edge in edges if edge > at), default=end_utc)
        at = min(at + interval, next_boundary)
    return output


def _sleep_body_rows(
    day_compact: str,
    intervals: list[tuple[datetime, datetime]],
    metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    """One sleep experience per interval, with stages laid across the asleep minutes.

    A stage that crosses a waking is split. The first piece keeps the unsuffixed
    id; further pieces are numbered. Proportions stay the drawn 18% deep and
    22% REM of the minutes that remain.
    """
    experience_ids = [
        f"experience-sleep-{day_compact}" if index == 0 else f"experience-sleep-{day_compact}-{index + 1}"
        for index in range(len(intervals))
    ]
    rows: list[dict[str, Any]] = []
    assembled = (
        "assembled from this source's adjacent sleep stage intervals 30 minutes "
        "or less apart, not a session Apple Health reported"
    )
    for experience_id, (start, end) in zip(experience_ids, intervals):
        rows.append(
            {
                "assembled": assembled,
                "end": end.isoformat(),
                "experience": "sleep",
                "id": experience_id,
                "kind": "experience",
                "label": "night",
                "source": "apple_health",
                "start": start.isoformat(),
                "type": "HKCategoryTypeIdentifierSleepAnalysis",
                "v": 1,
            }
        )

    weights = [
        ("deep", int(metrics["deep_min"]), "HKCategoryValueSleepAnalysisAsleepDeep", "asleep deep"),
        ("core", int(metrics["core_min"]), "HKCategoryValueSleepAnalysisAsleepCore", "asleep core"),
        ("rem", int(metrics["rem_min"]), "HKCategoryValueSleepAnalysisAsleepREM", "asleep rem"),
        ("awake", int(metrics["awake_min"]), "HKCategoryValueSleepAnalysisAwake", "awake"),
    ]
    total = sum(int((end - start).total_seconds()) for start, end in intervals)
    planned = sum(mins for _, mins, _, _ in weights)
    if total <= 0 or planned <= 0:
        raise RuntimeError(f"{day_compact}: cannot lay sleep stages across {total}s")
    assigned: list[int] = []
    used = 0
    for index, (_, mins, _, _) in enumerate(weights):
        if index == len(weights) - 1:
            assigned.append(total - used)
        else:
            secs = int(round(mins * total / planned))
            secs = max(0, min(secs, total - used))
            assigned.append(secs)
            used += secs

    cursor_index = 0
    cursor = intervals[0][0]
    seen: dict[str, int] = {}
    covered = 0
    for (slug, _mins, hk_type, label), secs in zip(weights, assigned):
        left = secs
        while left > 0 and cursor_index < len(intervals):
            interval_end = intervals[cursor_index][1]
            room = int((interval_end - cursor).total_seconds())
            if room <= 0:
                cursor_index += 1
                if cursor_index < len(intervals):
                    cursor = intervals[cursor_index][0]
                continue
            take = min(room, left)
            piece_end = cursor + timedelta(seconds=take)
            seen[slug] = seen.get(slug, 0) + 1
            stage_id = f"stage-{slug}-{day_compact}" if seen[slug] == 1 else f"stage-{slug}-{day_compact}-{seen[slug]}"
            rows.append(
                {
                    "end": piece_end.isoformat(),
                    "id": stage_id,
                    "kind": "stage",
                    "label": label,
                    "of": experience_ids[cursor_index],
                    "source": "apple_health",
                    "start": cursor.isoformat(),
                    "type": hk_type,
                    "v": 1,
                }
            )
            covered += take
            cursor = piece_end
            left -= take
            if cursor >= interval_end:
                cursor_index += 1
                if cursor_index < len(intervals):
                    cursor = intervals[cursor_index][0]
    if covered != total:
        raise RuntimeError(f"{day_compact}: sleep stages cover {covered}s of {total}s")
    return rows


def build_body_rows_for_day(
    date_iso: str,
    day_type_key: str,
    explicit_steps: int | None = None,
    *,
    stops: list[PlaceStop] | None = None,
    next_day_type: str | None = None,
) -> list[dict[str, Any]]:
    """Build a day's Apple Health fixture rows without attributing them to a recorder."""
    metrics = generate_body_metrics_for_day(
        date_str=date_iso,
        day_type_key=day_type_key,
        explicit_steps=explicit_steps,
    )
    day_date = date.fromisoformat(date_iso)
    day_compact = day_date.strftime("%Y%m%d")
    next_date = day_date + timedelta(days=1)

    intervals = _sleep_intervals(day_date, metrics)
    next_metrics = generate_body_metrics_for_day(next_date.isoformat(), next_day_type or day_type_key)
    next_intervals = _sleep_intervals(next_date, next_metrics)
    wake_local = intervals[-1][1]
    day_start_local = datetime.combine(day_date, time.min, tzinfo=LONDON_TZ)
    day_end_local = datetime.combine(next_date, time.min, tzinfo=LONDON_TZ)

    rows = _sleep_body_rows(day_compact, intervals, metrics)

    rows.extend(
        [
            {
                "end": day_end_local.isoformat(),
                "id": f"count-steps-{day_compact}",
                "kind": "count",
                "label": "step count",
                "source": "apple_health",
                "start": day_start_local.isoformat(),
                "type": "HKQuantityTypeIdentifierStepCount",
                "unit": "count",
                "v": 1,
                "value": str(metrics["steps"]),
            },
            {
                "end": day_end_local.isoformat(),
                "id": f"count-distance-{day_compact}",
                "kind": "count",
                "label": "distance walking running",
                "source": "apple_health",
                "start": day_start_local.isoformat(),
                "type": "HKQuantityTypeIdentifierDistanceWalkingRunning",
                "unit": "km",
                "v": 1,
                "value": f"{metrics['distance_km']:.2f}",
            },
            {
                "end": day_end_local.isoformat(),
                "id": f"count-energy-{day_compact}",
                "kind": "count",
                "label": "active energy burned",
                "source": "apple_health",
                "start": day_start_local.isoformat(),
                "type": "HKQuantityTypeIdentifierActiveEnergyBurned",
                "unit": "kcal",
                "v": 1,
                "value": str(metrics["active_energy_kcal"]),
            },
            {
                "at": wake_local.isoformat(),
                "id": f"reading-rhr-{day_compact}",
                "kind": "reading",
                "label": "resting heart rate",
                "source": "apple_health",
                "type": "HKQuantityTypeIdentifierRestingHeartRate",
                "unit": "count/min",
                "v": 1,
                "value": str(metrics["rhr_bpm"]),
            },
            {
                "at": wake_local.isoformat(),
                "id": f"reading-hrv-{day_compact}",
                "kind": "reading",
                "label": "heart rate variability sdnn",
                "source": "apple_health",
                "type": "HKQuantityTypeIdentifierHeartRateVariabilitySDNN",
                "unit": "ms",
                "v": 1,
                "value": str(metrics["hrv_ms"]),
            },
        ]
    )
    rows.extend(_heart_rate_rows(day_date, metrics, day_type_key, stops or [], intervals, next_intervals))

    def _row_sort_key(r: dict[str, Any]) -> tuple[int, str]:
        begins = r.get("at") or r.get("start")
        assert isinstance(begins, str)
        dt = datetime.fromisoformat(begins)
        return (int(dt.timestamp() * 1000), r["id"])

    rows.sort(key=_row_sort_key)
    return rows


def _bearing_degrees(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    brng = math.degrees(math.atan2(y, x))
    return round((brng + 360.0) % 360.0, 1)


def build_location_segments_for_day(
    date_iso: str,
    stops: list[PlaceStop],
    prev_last_stop: PlaceStop | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Build `<seg_key> -> [header, fixes..., visits...]` for a day's `phone` stream."""
    day_date = date.fromisoformat(date_iso)
    fixes_by_seg: dict[str, list[dict[str, Any]]] = {}
    visits_by_seg: dict[str, list[dict[str, Any]]] = {}

    def _seg_for_local(dt_local: datetime) -> str:
        bucket_min = (dt_local.minute // 5) * 5
        return f"{dt_local.hour:02d}{bucket_min:02d}00_300"

    def _utc_z(dt_local: datetime) -> str:
        return dt_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _add_fix(
        dt_local: datetime,
        lat: float,
        lon: float,
        stationary: bool,
        h_acc: float = 10.0,
        speed: float | None = None,
        course: float | None = None,
    ) -> None:
        seg = _seg_for_local(dt_local)
        fixes_by_seg.setdefault(seg, []).append(
            {
                "alt": None,
                "course": course,
                "h_acc": h_acc,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "schema": "solstone.location.fix/1",
                "speed": speed,
                "stationary": stationary,
                "t": _utc_z(dt_local),
                "v_acc": None,
            }
        )

    def _add_visit(dt_start_local: datetime, dt_end_local: datetime, lat: float, lon: float) -> None:
        seg = _seg_for_local(dt_start_local)
        visits_by_seg.setdefault(seg, []).append(
            {
                "arrival": _utc_z(dt_start_local),
                "departure": _utc_z(dt_end_local),
                "h_acc": 12,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "schema": "solstone.location.visit/1",
            }
        )

    for idx, stop in enumerate(stops):
        place = CANON_PLACES[stop.place_slug]
        start_local = datetime.combine(day_date, stop.start_time, tzinfo=LONDON_TZ)
        end_local = datetime.combine(day_date, stop.end_time, tzinfo=LONDON_TZ)

        if place.lat is None or place.lon is None:
            prev_concrete = next(
                (s for s in reversed(stops[:idx]) if CANON_PLACES[s.place_slug].lat is not None),
                prev_last_stop,
            )
            next_concrete = next(
                (s for s in stops[idx + 1 :] if CANON_PLACES[s.place_slug].lat is not None),
                None,
            )
            if (
                prev_concrete is not None
                and next_concrete is not None
                and CANON_PLACES[prev_concrete.place_slug].lat is not None
                and CANON_PLACES[next_concrete.place_slug].lat is not None
            ):
                p_place = CANON_PLACES[prev_concrete.place_slug]
                n_place = CANON_PLACES[next_concrete.place_slug]
                assert p_place.lat is not None and p_place.lon is not None
                assert n_place.lat is not None and n_place.lon is not None
                prev_lat, prev_lon = float(p_place.lat), float(p_place.lon)
                next_lat, next_lon = float(n_place.lat), float(n_place.lon)
                t0 = (
                    datetime.combine(day_date, prev_concrete.end_time, tzinfo=LONDON_TZ)
                    if prev_concrete in stops[:idx]
                    else datetime.combine(day_date, time(0, 0), tzinfo=LONDON_TZ)
                )
                t1 = datetime.combine(day_date, next_concrete.start_time, tzinfo=LONDON_TZ)
                total_secs = max(1.0, (t1 - t0).total_seconds())
                span_secs = max(0.0, (end_local - start_local).total_seconds())
                if date_iso == "2025-08-21" and stop.place_slug == "oxford_road":
                    sample_dts = [
                        start_local,
                        datetime.combine(day_date, time(12, 30), tzinfo=LONDON_TZ),
                        datetime.combine(day_date, time(15, 20), tzinfo=LONDON_TZ),
                        datetime.combine(day_date, time(16, 40), tzinfo=LONDON_TZ),
                        end_local,
                    ]
                elif span_secs > 600:
                    sample_dts = [
                        start_local,
                        start_local + timedelta(seconds=int(span_secs / 3)),
                        start_local + timedelta(seconds=int(2 * span_secs / 3)),
                        end_local,
                    ]
                else:
                    sample_dts = [start_local, end_local]
                speed_mps = 2.2 if stop.transit_mode_before == "wherry" else 1.35
                course_deg = _bearing_degrees(prev_lat, prev_lon, next_lat, next_lon)
                for sample_dt in sample_dts:
                    frac = min(1.0, max(0.0, (sample_dt - t0).total_seconds() / total_secs))
                    interp_lat = prev_lat + (next_lat - prev_lat) * frac
                    interp_lon = prev_lon + (next_lon - prev_lon) * frac
                    _add_fix(
                        sample_dt,
                        interp_lat,
                        interp_lon,
                        stationary=False,
                        h_acc=12.0,
                        speed=speed_mps,
                        course=course_deg,
                    )
            continue

        assert place.lat is not None and place.lon is not None
        lat, lon = float(place.lat), float(place.lon)

        if idx == 0 and stop.start_time > time(0, 0) and prev_last_stop is not None:
            prev_place = CANON_PLACES[prev_last_stop.place_slug]
            if prev_place.lat is not None and prev_place.lon is not None:
                prev_lat, prev_lon = float(prev_place.lat), float(prev_place.lon)
                prev_end_local = datetime.combine(day_date, time(0, 0), tzinfo=LONDON_TZ)
                gap_secs = (start_local - prev_end_local).total_seconds()
                if gap_secs > (0 if date_iso in PACKED_DAYS else 120) and (prev_lat != lat or prev_lon != lon):
                    steps_count = min(4, max(2, int(gap_secs // 300)))
                    speed_mps = 2.2 if stop.transit_mode_before == "wherry" else 1.35
                    course_deg = _bearing_degrees(prev_lat, prev_lon, lat, lon)
                    for step_i in range(1, steps_count):
                        frac = step_i / steps_count
                        interp_dt = prev_end_local + timedelta(seconds=int(gap_secs * frac))
                        interp_lat = prev_lat + (lat - prev_lat) * frac
                        interp_lon = prev_lon + (lon - prev_lon) * frac
                        _add_fix(
                            interp_dt,
                            interp_lat,
                            interp_lon,
                            stationary=False,
                            h_acc=12.0,
                            speed=speed_mps,
                            course=course_deg,
                        )
        elif idx > 0 and CANON_PLACES[stops[idx - 1].place_slug].lat is not None:
            prev_stop = stops[idx - 1]
            prev_place = CANON_PLACES[prev_stop.place_slug]
            assert prev_place.lat is not None and prev_place.lon is not None
            prev_lat, prev_lon = float(prev_place.lat), float(prev_place.lon)
            prev_end_local = datetime.combine(day_date, prev_stop.end_time, tzinfo=LONDON_TZ)
            gap_secs = (start_local - prev_end_local).total_seconds()
            if gap_secs > (0 if date_iso in PACKED_DAYS else 120) and (prev_lat != lat or prev_lon != lon):
                steps_count = min(4, max(2, int(gap_secs // 300)))
                speed_mps = 2.2 if stop.transit_mode_before == "wherry" else 1.35
                course_deg = _bearing_degrees(prev_lat, prev_lon, lat, lon)
                for step_i in range(1, steps_count):
                    frac = step_i / steps_count
                    interp_dt = prev_end_local + timedelta(seconds=int(gap_secs * frac))
                    interp_lat = prev_lat + (lat - prev_lat) * frac
                    interp_lon = prev_lon + (lon - prev_lon) * frac
                    _add_fix(
                        interp_dt,
                        interp_lat,
                        interp_lon,
                        stationary=False,
                        h_acc=12.0,
                        speed=speed_mps,
                        course=course_deg,
                    )

        if stop.is_waypoint:
            _add_fix(start_local, lat, lon, stationary=False, h_acc=10.0, speed=0.5, course=None)
        else:
            _add_visit(start_local, end_local, lat, lon)
            if date_iso in PACKED_DAYS:
                # The reported visit carries this dwell. Redundant fix clusters
                # appear as separate area-only reading runs beside it.
                continue
            # Emit 4 stationary fixes across 300s at arrival (satisfying stay.rs:
            # STAY_MIN_READINGS = 3, STAY_MIN_SECONDS = 300, STAY_MAX_GAP_SECONDS = 300)
            # plus a departure fix at `end_local`.
            for offset_sec in (0, 120, 240, 300):
                fix_dt = start_local + timedelta(seconds=offset_sec)
                if fix_dt <= end_local:
                    _add_fix(fix_dt, lat, lon, stationary=True, h_acc=10.0)
            if end_local > start_local + timedelta(seconds=300):
                _add_fix(end_local, lat, lon, stationary=True, h_acc=10.0)

    all_segs = sorted(set(fixes_by_seg.keys()) | set(visits_by_seg.keys()))
    result: dict[str, list[dict[str, Any]]] = {}
    for seg in all_segs:
        seg_fixes = sorted(fixes_by_seg.get(seg, []), key=lambda x: x["t"])
        seg_visits = visits_by_seg.get(seg, [])
        header = {
            "accuracy": "full",
            "fix_count": len(seg_fixes),
            "gap": False,
            "kind": "location",
            "platform": "ios",
            "schema": "solstone.location.segment/1",
            "source": "location",
            "tier": "balanced",
        }
        result[seg] = [header, *seg_fixes, *seg_visits]

    return result


def write_body_and_location_from_dayplan(
    journal_root: Path,
    dayplan_rows: list[DayPlanRow],
    registry: ContractRegistry,
) -> dict[str, int]:
    """Write `body.jsonl` and `location.jsonl` for every day in `dayplan_rows`."""
    body_segments: list[tuple[str, str]] = []
    phone_segments: list[tuple[str, str]] = []
    body_rows_total = 0
    location_fixes_total = 0
    placed_days = 0
    gap_days = 0
    prev_last_stop: PlaceStop | None = None

    day_types = {
        p.date_iso: resolve_day_type_key(p.day_type_label, p.date_iso) for p in dayplan_rows
    }
    for plan in dayplan_rows:
        day_key = plan.date_iso.replace("-", "")
        day_type_key = day_types[plan.date_iso]
        next_day = date.fromisoformat(plan.date_iso) + timedelta(days=1)
        day_dir = journal_root / "chronicle" / day_key

        ah_dir = day_dir / "import.apple_health"
        if ah_dir.is_dir():
            shutil.rmtree(ah_dir)
        ph_dir = day_dir / "phone"
        if ph_dir.is_dir():
            shutil.rmtree(ph_dir)

        body_seg = "060000_300"
        rows = build_body_rows_for_day(
            date_iso=plan.date_iso,
            day_type_key=day_type_key,
            explicit_steps=plan.explicit_steps,
            stops=plan.stops,
            next_day_type=day_types.get(next_day.isoformat()),
        )
        body_label = f"chronicle/{day_key}/import.apple_health/{body_seg}/body.jsonl"
        validate_body_rows(rows, body_label, registry=registry)
        body_path = day_dir / "import.apple_health" / body_seg / "body.jsonl"
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_text = "".join(
            json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for r in rows
        )
        body_path.write_text(body_text, encoding="utf-8")
        body_segments.append((day_key, body_seg))
        body_rows_total += len(rows)

        if not plan.stops:
            gap_days += 1
            prev_last_stop = None
            continue

        placed_days += 1
        loc_by_seg = build_location_segments_for_day(
            plan.date_iso, plan.stops, prev_last_stop=prev_last_stop
        )
        prev_last_stop = plan.stops[-1]
        for loc_seg, lines in sorted(loc_by_seg.items()):
            loc_label = f"chronicle/{day_key}/phone/{loc_seg}/location.jsonl"
            validate_location_lines(lines, loc_label)
            loc_path = day_dir / "phone" / loc_seg / "location.jsonl"
            loc_path.parent.mkdir(parents=True, exist_ok=True)
            loc_text = "".join(
                json.dumps(line, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
                for line in lines
            )
            loc_path.write_text(loc_text, encoding="utf-8")
            phone_segments.append((day_key, loc_seg))
            location_fixes_total += lines[0]["fix_count"]

    write_stream_chain(
        journal_root=journal_root,
        stream_name="import.apple_health",
        segments=body_segments,
        source="import.apple_health",
        registry=registry,
        kind="observer",
    )
    write_stream_chain(
        journal_root=journal_root,
        stream_name="phone",
        segments=phone_segments,
        source=None,
        registry=registry,
        kind="observer",
        platform="ios",
    )

    for stream_name, source_name in (("obsidian", "obsidian"), ("screenshots", "screenshots")):
        existing_segs: list[tuple[str, str]] = []
        chron_root = journal_root / "chronicle"
        if chron_root.is_dir():
            for d_dir in sorted(chron_root.iterdir()):
                s_dir = d_dir / stream_name
                if s_dir.is_dir():
                    for seg_d in sorted(s_dir.iterdir()):
                        if seg_d.is_dir():
                            existing_segs.append((d_dir.name, seg_d.name))
        if existing_segs:
            write_stream_chain(
                journal_root=journal_root,
                stream_name=stream_name,
                segments=existing_segs,
                source=source_name,
                registry=registry,
                kind="observer",
            )
        elif stream_name == "obsidian":
            record = {
                "name": stream_name,
                "kind": "observer",
                "host": None,
                "platform": None,
                "created_at": SETUP_COMPLETED_AT_MS,
                "last_day": None,
                "last_segment": None,
                "seq": 1,
                "cid": _deterministic_cid(stream_name),
                "source": source_name,
            }
            validate_stream_record(record, f"streams/{stream_name}.json")
            _write_json_pretty(journal_root / "streams" / f"{stream_name}.json", record)
        else:
            # An empty screenshots record would advertise a source the photos left.
            stale = journal_root / "streams" / f"{stream_name}.json"
            if stale.is_file():
                stale.unlink()

    return {
        "days": len(dayplan_rows),
        "placed_days": placed_days,
        "gap_days": gap_days,
        "body_segments": len(body_segments),
        "body_rows": body_rows_total,
        "phone_segments": len(phone_segments),
        "location_fixes": location_fixes_total,
    }


PLACE_RADIUS_M = 50.0
PLACE_SPACING_M = 100.0
NEAREST_CANON_PLACE_MAX_M = 100.0


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres matching `solstone-core-location/src/places.rs:439-456`."""
    earth_radius_m = 6_371_000.0
    lat1_r = math.radians(lat1)
    lat2_r = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1_r) * math.cos(lat2_r) * (math.sin(dlon / 2.0) ** 2)
    )
    return 2.0 * earth_radius_m * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _seed_place_id(day: str, device: str, start: str | None, lat: float, lon: float) -> str:
    """Compute the 12-hex-char place id matching `solstone-core-location/src/places.rs:458-466`."""
    start_str = f"Some({int(datetime.fromisoformat(start).timestamp())})" if start else "None"
    payload = f"{day}|{device}|{start_str}|{lat:.6f}|{lon:.6f}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def derive_and_name_places(journal_root: Path) -> dict[str, Any]:
    """Derive 50 m stay clusters across `chronicle/*/phone/*/location.jsonl` matching
    `solstone-core-location/src/places.rs` (`recompute_holding`) and assign each derived
    place the display name of the nearest `world/world.md` § 4 place within 100 m
    (with `alias: "home"` on the cluster holding `ansell_house`).
    """
    stays: list[dict[str, Any]] = []
    chronicle_dir = journal_root / "chronicle"
    if chronicle_dir.is_dir():
        for day_dir in sorted(chronicle_dir.iterdir()):
            if not day_dir.is_dir():
                continue
            day = day_dir.name
            phone_dir = day_dir / "phone"
            if not phone_dir.is_dir():
                continue
            day_visits: list[dict[str, Any]] = []
            for seg_dir in sorted(phone_dir.iterdir()):
                loc_file = seg_dir / "location.jsonl"
                if not loc_file.is_file():
                    continue
                for line in loc_file.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    if rec.get("schema") == "solstone.location.visit/1":
                        day_visits.append(
                            {
                                "day": day,
                                "device": "stream:phone",
                                "start": rec.get("arrival"),
                                "end": rec.get("departure"),
                                "latitude": float(rec["lat"]),
                                "longitude": float(rec["lon"]),
                                "margin_m": float(rec["h_acc"]),
                            }
                        )
            day_visits.sort(key=lambda v: v["start"] or "")
            stays.extend(day_visits)

    eligible = [s for s in stays if s["margin_m"] <= PLACE_RADIUS_M]
    used: set[int] = set()
    candidates: list[dict[str, Any]] = []

    def distance(a: dict[str, Any], b: dict[str, Any]) -> float:
        return distance_m(a["latitude"], a["longitude"], b["latitude"], b["longitude"])

    for seed_index, seed in enumerate(eligible):
        if seed_index in used:
            continue
        group = [seed_index]
        for index in range(seed_index + 1, len(eligible)):
            if index not in used and all(
                distance(eligible[index], eligible[member]) <= PLACE_RADIUS_M for member in group
            ):
                group.append(index)
        days = sorted({eligible[index]["day"] for index in group})
        if len(days) < 2:
            continue
        lat = sum(eligible[index]["latitude"] for index in group) / len(group)
        lon = sum(eligible[index]["longitude"] for index in group) / len(group)
        if any(distance_m(c["latitude"], c["longitude"], lat, lon) <= PLACE_SPACING_M for c in candidates):
            continue
        used.update(group)
        pid = _seed_place_id(
            seed["day"], seed["device"], seed["start"], seed["latitude"], seed["longitude"]
        )
        candidates.append({"id": pid, "latitude": lat, "longitude": lon, "days": days})

    ansell = CANON_PLACES["ansell_house"]
    assert ansell.lat is not None and ansell.lon is not None

    places_rows: list[dict[str, Any]] = []
    matched_details: list[dict[str, Any]] = []
    unmatched_places: list[dict[str, Any]] = []

    for cand in candidates:
        clat = cand["latitude"]
        clon = cand["longitude"]
        holds_ansell = (
            distance_m(clat, clon, float(ansell.lat), float(ansell.lon)) <= PLACE_RADIUS_M
        )

        best_slug: str | None = None
        best_name: str | None = None
        best_dist = float("inf")
        within_50m: list[str] = []
        for slug, cp in CANON_PLACES.items():
            if cp.lat is None or cp.lon is None:
                continue
            d_m = distance_m(clat, clon, float(cp.lat), float(cp.lon))
            if d_m <= PLACE_RADIUS_M:
                within_50m.append(slug)
            if d_m < best_dist:
                best_dist = d_m
                best_slug = slug
                best_name = cp.name

        if holds_ansell:
            chosen_slug = "ansell_house"
            chosen_name: str | None = ansell.name
            chosen_alias: str | None = "home"
        elif best_dist <= NEAREST_CANON_PLACE_MAX_M and best_name is not None:
            chosen_slug = best_slug
            chosen_name = best_name
            chosen_alias = None
        else:
            chosen_slug = None
            chosen_name = None
            chosen_alias = None
            unmatched_places.append(
                {
                    "id": cand["id"],
                    "latitude": clat,
                    "longitude": clon,
                    "days_count": len(cand["days"]),
                    "nearest_slug": best_slug,
                    "nearest_distance_m": round(best_dist, 2),
                }
            )

        places_rows.append(
            {
                "id": cand["id"],
                "latitude": clat,
                "longitude": clon,
                "name": chosen_name,
                "alias": chosen_alias,
                "hidden": False,
                "days": cand["days"],
            }
        )
        matched_details.append(
            {
                "id": cand["id"],
                "slug": chosen_slug,
                "name": chosen_name,
                "alias": chosen_alias,
                "distance_m": round(best_dist, 2),
                "days_count": len(cand["days"]),
                "canon_places_within_50m": within_50m,
            }
        )

    # Sort identically to `solstone-core-location/src/places.rs:429-435`:
    # `right.days.len().cmp(&left.days.len()).then_with(|| left.id.cmp(&right.id))`
    places_rows.sort(key=lambda p: (-len(p["days"]), p["id"]))
    matched_details.sort(key=lambda p: (-p["days_count"], p["id"]))

    return {
        "store": {
            "version": 1,
            "places": places_rows,
        },
        "derived_count": len(places_rows),
        "named_count": sum(1 for p in places_rows if p["name"] is not None),
        "unmatched_places": unmatched_places,
        "matched_details": matched_details,
    }


def write_places_store(journal_root: Path) -> dict[str, Any]:
    """Write `solstone/apps/map/places.json` for `journal_root`."""
    res = derive_and_name_places(journal_root)
    places_path = journal_root / "solstone" / "apps" / "map" / "places.json"
    _write_json_pretty(places_path, res["store"])
    return {
        "places_path": str(places_path),
        "derived_count": res["derived_count"],
        "named_count": res["named_count"],
        "unmatched_count": len(res["unmatched_places"]),
        "unmatched_places": res["unmatched_places"],
    }


def refresh_body_and_places(
    journal_root: Path = DEFAULT_OUTPUT_JOURNAL,
    solstone_repo: Path = DEFAULT_SOLSTONE_REPO,
    only_days: set[str] | None = None,
) -> dict[str, Any]:
    """Refresh all 365 days' `body.jsonl` (`import.apple_health`), `phone/*/location.jsonl`,
    and `solstone/apps/map/places.json` in `journal_root` without modifying converted week segments.
    """
    registry = ContractRegistry(solstone_repo=solstone_repo)
    dayplan_rows = load_year_dayplan_rows()
    body_segments: list[tuple[str, str]] = []
    phone_segments: list[tuple[str, str]] = []
    body_rows_total = 0
    location_fixes_total = 0
    prev_last_stop: PlaceStop | None = None

    day_types = {
        p.date_iso: resolve_day_type_key(p.day_type_label, p.date_iso) for p in dayplan_rows
    }
    for plan in dayplan_rows:
        day_key = plan.date_iso.replace("-", "")
        day_type_key = day_types[plan.date_iso]
        next_day = date.fromisoformat(plan.date_iso) + timedelta(days=1)
        day_dir = journal_root / "chronicle" / day_key
        ah_dir = day_dir / "import.apple_health"
        ph_dir = day_dir / "phone"

        if only_days is not None and plan.date_iso not in only_days:
            if ah_dir.is_dir():
                for seg_dir in sorted(ah_dir.iterdir()):
                    if seg_dir.is_dir() and (seg_dir / "body.jsonl").is_file():
                        body_segments.append((day_key, seg_dir.name))
            if ph_dir.is_dir():
                for seg_dir in sorted(ph_dir.iterdir()):
                    if seg_dir.is_dir() and (seg_dir / "location.jsonl").is_file():
                        phone_segments.append((day_key, seg_dir.name))
            prev_last_stop = plan.stops[-1] if plan.stops else None
            continue

        if ah_dir.is_dir():
            shutil.rmtree(ah_dir)
        if ph_dir.is_dir():
            shutil.rmtree(ph_dir)

        body_seg = "060000_300"
        rows = build_body_rows_for_day(
            date_iso=plan.date_iso,
            day_type_key=day_type_key,
            explicit_steps=plan.explicit_steps,
            stops=plan.stops,
            next_day_type=day_types.get(next_day.isoformat()),
        )
        body_label = f"chronicle/{day_key}/import.apple_health/{body_seg}/body.jsonl"
        validate_body_rows(rows, body_label, registry=registry)
        body_path = day_dir / "import.apple_health" / body_seg / "body.jsonl"
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_text = "".join(
            json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
            for r in rows
        )
        body_path.write_text(body_text, encoding="utf-8")
        body_segments.append((day_key, body_seg))
        body_rows_total += len(rows)

        if not plan.stops:
            prev_last_stop = None
            continue

        loc_by_seg = build_location_segments_for_day(
            plan.date_iso, plan.stops, prev_last_stop=prev_last_stop
        )
        prev_last_stop = plan.stops[-1]
        for loc_seg, lines in sorted(loc_by_seg.items()):
            loc_label = f"chronicle/{day_key}/phone/{loc_seg}/location.jsonl"
            validate_location_lines(lines, loc_label)
            loc_path = day_dir / "phone" / loc_seg / "location.jsonl"
            loc_path.parent.mkdir(parents=True, exist_ok=True)
            loc_text = "".join(
                json.dumps(line, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
                for line in lines
            )
            loc_path.write_text(loc_text, encoding="utf-8")
            phone_segments.append((day_key, loc_seg))
            location_fixes_total += lines[0]["fix_count"]

    write_stream_chain(
        journal_root=journal_root,
        stream_name="import.apple_health",
        segments=body_segments,
        source="import.apple_health",
        registry=registry,
        kind="observer",
    )
    write_stream_chain(
        journal_root=journal_root,
        stream_name="phone",
        segments=phone_segments,
        source=None,
        registry=registry,
        kind="observer",
        platform="ios",
    )
    write_device_descriptions(journal_root)
    places_summary = write_places_store(journal_root)
    return {
        "days": len(dayplan_rows),
        "body_segments": len(body_segments),
        "body_rows": body_rows_total,
        "phone_segments": len(phone_segments),
        "location_fixes": location_fixes_total,
        "places": places_summary,
    }


def generate_backdrop(
    output_journal: Path = DEFAULT_OUTPUT_JOURNAL,
    calendar_json: Path = DEFAULT_CALENDAR_JSON,
    dayplan_md: Path | None = None,
    solstone_repo: Path = DEFAULT_SOLSTONE_REPO,
) -> dict[str, Any]:
    """Run the full backdrop generator into `output_journal`."""
    registry = ContractRegistry(solstone_repo=solstone_repo)
    output_journal.mkdir(parents=True, exist_ok=True)

    write_journal_config(output_journal)
    ent_stats = write_entities_and_facets(output_journal)
    cal_stats = write_calendar_backdrop(output_journal, calendar_json, registry)
    if dayplan_md is None:
        dayplan_rows = load_year_dayplan_rows()
    elif dayplan_md.is_dir():
        dayplan_rows = load_year_dayplan_rows(dayplans_weeks_dir=dayplan_md)
    else:
        dayplan_rows = parse_dayplan_markdown(dayplan_md)
    body_loc_stats = write_body_and_location_from_dayplan(output_journal, dayplan_rows, registry)
    write_device_descriptions(output_journal)
    places_stats = write_places_store(output_journal)

    return {
        "output_journal": str(output_journal),
        "entities_and_facets": ent_stats,
        "calendar": cal_stats,
        "body_and_location": body_loc_stats,
        "places": places_stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the William journal backdrop tree.")
    parser.add_argument(
        "--week",
        type=str,
        default="2025-03-09",
        help="Optional week folder name (retained for CLI compatibility).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_JOURNAL,
        help="Destination journal root directory (defaults to build/journal).",
    )
    parser.add_argument(
        "--calendar",
        type=Path,
        default=DEFAULT_CALENDAR_JSON,
        help="Path to merged calendar.json.",
    )
    parser.add_argument(
        "--dayplan",
        type=Path,
        default=None,
        help="Optional single dayplan.md or weeks directory (defaults to full 365-day year plan).",
    )
    parser.add_argument(
        "--solstone-repo",
        type=Path,
        default=DEFAULT_SOLSTONE_REPO,
        help="Path to pinned solstone-journal checkout.",
    )
    parser.add_argument(
        "--refresh-body-and-places",
        action="store_true",
        help="Refresh all 365 days' body.jsonl and solstone/apps/map/places.json in --output without touching converted weeks.",
    )
    parser.add_argument(
        "--refresh-seed-observations",
        action="store_true",
        help=(
            "Rewrite source_day 20250101 seed rows in existing observations.jsonl files "
            "from world data. Weekly rows and entity.json are left as they are."
        ),
    )
    parser.add_argument(
        "--refresh-entity-metadata",
        action="store_true",
        help=(
            "Update root and facet descriptions, facet last_seen, and seed rows that "
            "already exist. Does not insert a seed into a weekly-only file, and does "
            "not create a missing observations.jsonl."
        ),
    )
    parser.add_argument(
        "--apply-dated-entity-notes",
        action="store_true",
        help=(
            "Append disk-grounded 2025 observations for the seed-only entities on "
            "this tree, then refresh descriptions, seed rows, and last_seen for "
            "those entities and william_shakespeare. A note whose evidence is absent "
            "is skipped. Does not copy one journal onto another."
        ),
    )
    parser.add_argument(
        "--deduplicate-observations",
        action="store_true",
        help=(
            "Place each entity observation on a single facet (primary facet for "
            "non-principal seeds, day-attributed facet for weekly rows), remove "
            "empty observations.jsonl files, and refresh facet metadata."
        ),
    )
    parser.add_argument(
        "--slugs",
        type=str,
        default=None,
        help=(
            "Comma-separated entity slugs for --refresh-seed-observations or "
            "--refresh-entity-metadata. Default: every entity."
        ),
    )
    parser.add_argument(
        "--days",
        type=str,
        default=None,
        help="Comma-separated YYYY-MM-DD dates to refresh with --refresh-body-and-places.",
    )
    args = parser.parse_args(argv)
    refresh_modes = (
        args.refresh_seed_observations,
        args.refresh_entity_metadata,
        args.refresh_body_and_places,
        args.apply_dated_entity_notes,
        args.deduplicate_observations,
    )
    if args.slugs and not (args.refresh_seed_observations or args.refresh_entity_metadata):
        parser.error("--slugs requires --refresh-seed-observations or --refresh-entity-metadata")
    if sum(bool(mode) for mode in refresh_modes) > 1:
        parser.error("pass only one refresh mode")
    only_slugs = None
    if args.slugs:
        only_slugs = {part.strip() for part in args.slugs.split(",") if part.strip()}
    if (
        args.refresh_seed_observations
        or args.refresh_entity_metadata
        or args.apply_dated_entity_notes
        or args.deduplicate_observations
    ):
        try:
            if args.refresh_seed_observations:
                summary = refresh_seed_observations(args.output, only_slugs=only_slugs)
            elif args.refresh_entity_metadata:
                summary = refresh_entity_metadata(args.output, only_slugs=only_slugs)
            elif args.apply_dated_entity_notes:
                summary = apply_dated_entity_notes(args.output)
            else:
                summary = deduplicate_observations(args.output)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    elif args.refresh_body_and_places:
        only_days = {d.strip() for d in args.days.split(",") if d.strip()} if args.days else None
        summary = refresh_body_and_places(
            journal_root=args.output,
            solstone_repo=args.solstone_repo,
            only_days=only_days,
        )
    else:
        summary = generate_backdrop(
            output_journal=args.output,
            calendar_json=args.calendar,
            dayplan_md=args.dayplan,
            solstone_repo=args.solstone_repo,
        )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
