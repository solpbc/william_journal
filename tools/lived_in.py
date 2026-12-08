#!/usr/bin/env python3
"""Install the William-only stored layers after conversion, before indexing."""
from __future__ import annotations

import argparse
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import re
import shutil
import struct
import uuid
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parents[1]
JOURNAL = PROJECT / "build" / "journal"
MARK_FILES = ("cert.pem", "private.pem", "state.json")
GRANT_ID = "Ui6UEpHGQomNbwmlyfxlsQ"
CONNECTION = f"oauth:{GRANT_ID}"
SOURCE = hashlib.sha256(f"solstone-agent-memory-source-v1\n{CONNECTION}".encode()).hexdigest()
# Every kind an owner can allow (journal kinds list): this journal exists to show agent access.
CATEGORIES = [
    "transcripts", "entities", "profile_pics", "facets", "screen_text", "body",
    "notes", "documents", "calendar", "places", "photos",
]
CONNECTED_AT = "2025-01-03T19:45:00Z"
# One-second calls written after conversion. Sleep clearance reads these keys.
SEARCH_SEGMENT = "211500_1"
MEMORY_SEGMENT = "211600_1"

# The authored summaries already reflect these facts. The edits retain the owner's account.
CORRECTIONS = (
    ("20250315", "company", "meeting_091000_600", "I heard the twenty pound counted in the passage. Kemp carried the bag away, still shut."),
    ("20250810", "stratford", "meeting_142000_120", "It was the twins who raced the boats. Susanna kept the book off the grass."),
    ("20251022", "company", "meeting_162000_360", "George Bryan brought word in the yard. Sunday was when the Earl died; Wednesday was when I heard it."),
)
POSSIBLE_NAMES = (
    ("20251206", "170500_720", 6, "Humphrey", "humphrey_larkham"),
    ("20251206", "170500_720", 10, "A church hat", "dorcas_ansell"),
)
# One plausible search per visit. The activity id makes the subject checkable.
VISITS = (
    ("20250103", "company", "meeting_120500_480", "twenty pounds"),
    ("20250315", "company", "meeting_091000_600", "twenty pound warrant"),
    ("20250615", "household", "meeting_092000_720", "glass St Helen's"),
    ("20250810", "stratford", "meeting_142000_120", "boats grass"),
    ("20251022", "company", "meeting_162000_360", "Arundel Tower"),
    ("20251206", "company", "meeting_170500_720", "forty shillings share"),
)
NOTES = (
    ("20250315", "The warrant's twenty pound and the thirty-seven shillings and sixpence William took that day are separate entries. Keep both figures with their source."),
    ("20250810", "Susanna asked why the lovers do not use the door after the twins raced their bark boats. William's answer was that the book does not say."),
    ("20251022", "George Bryan told William in the yard on 22 October that Philip Howard died on Sunday in the Tower. Keep the day William heard the news with the source."),
    ("20251206", "For the 6 December account, keep the twelve pound thirteen box and the forty-shilling share as two figures. Heminges expressly refused to derive the share from the box."),
)


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows_at(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def iso_at(day: str, hours: str) -> str:
    local = datetime.fromisoformat(f"{day[:4]}-{day[4:6]}-{day[6:]}T{hours}")
    return local.replace(tzinfo=ZoneInfo("Europe/London")).astimezone(UTC).isoformat().replace("+00:00", "Z")


def install_agent(journal: Path) -> None:
    client = {
        "id": "VAsWlhHBRw2fmGiSbnPQdg",
        "client_id": "solstone_william_claude_demo",
        "redirect_uris": ["http://127.0.0.1:9/callback"],
        "client_name": "Claude",
        "source": "william-demo",
        "created_at": CONNECTED_AT,
        "last_used_at": "2025-12-06T21:16:00Z",
        "revocation_generation": 0,
    }
    grant = {
        "id": GRANT_ID,
        "client_record_id": client["id"],
        "client_id": client["client_id"],
        # Independently sampled verifier-shaped bytes. No underlying token was issued.
        "access_verifier": "-hmu_D3rErHzaH6W4-uBOVX6jIWjcHRm9hxj6MNmmUk",
        "refresh_verifier": "jTje_yCJG1h4AtqrgtiApmU4OgKC_IKGyOB_FCx2zrQ",
        "refresh_generation": 0,
        "revocation_generation": 0,
        "access_expires_at": "2025-01-03T20:00:00Z",
        # The owner page treats an expired refresh as a paused connection.
        "refresh_expires_at": "2099-12-31T00:00:00Z",
        "created_at": CONNECTED_AT,
        "resource": "http://127.0.0.1:7659/mcp",
        "generation": 1,
    }
    endpoint = journal / "mcp-endpoint"
    write_json(endpoint / "oauth.json", {
        "schema": 2, "pairing_generation": 1, "clients": [client], "grants": [grant],
        "pending": [], "pairing": None,
    })
    write_json(endpoint / "permissions.json", {"schema": 1, "permissions": [{
        "connection": CONNECTION, "schema": 1, "generation": 1, "evaluation": "enforce",
        "read": {"categories": CATEGORIES, "scope": {"kind": "whole_journal"}},
    }]})
    write_json(endpoint / "agent-state.json", {"schema": 1, "entries": [{
        "kind": "memory_source", "connection": CONNECTION, "source": SOURCE,
    }]})

    stream = f"agent-memory-{SOURCE}"
    source_key = f"sha256:{SOURCE}"
    previous_day = previous_segment = None
    for seq, (day, note) in enumerate(NOTES, start=1):
        segment = MEMORY_SEGMENT
        created_at = iso_at(day, "21:16:00")
        coordinate = {"day": day, "stream": stream, "segment": segment}
        origin = {
            "kind": "agent_memory", "source_key": source_key, "creation_label": "Claude",
            "created_at": created_at, "stream": stream, "segment": segment,
        }
        chain = {"prev_day": previous_day, "prev_segment": previous_segment, "seq": seq}
        note_bytes = note.encode("utf-8")
        facts = {"coordinate": coordinate, "created_at": created_at, "chain": chain,
                 "digest": hashlib.sha256(note_bytes).hexdigest(), "byte_count": len(note_bytes)}
        target = journal / "chronicle" / day / stream / segment
        target.mkdir(parents=True, exist_ok=True)
        (target / "note.txt").write_bytes(note_bytes)
        write_json(target / "origin.json", origin)
        write_json(target / "stream.json", {"stream": stream, **chain})
        write_json(target / "ready.json", {"source_key": source_key, "origin": origin, **facts})
        operation = f"william-note-{day}"
        operation_hash = hashlib.sha256(operation.encode()).hexdigest()
        write_json(journal / "config" / "agent-memory" / SOURCE / f"{operation_hash}.json", {
            "operation_id": operation, "creation_label": "Claude", "origin_kind": "agent_memory",
            "phase": "ready", **facts,
        })
        write_call(journal, day, segment, "save_memory", {
            "operation_id": operation, "digest": facts["digest"],
            "byte_count": facts["byte_count"], "authority": "own_memory",
        }, {
            "count": 1, "targets": [], "digest": facts["digest"], "origin": origin,
            "created_at": created_at, "byte_count": facts["byte_count"],
            "memory": {"complete": True, "own_recall_ready": True, "ordinary_readable": False},
        })
        previous_day, previous_segment = day, segment

    write_json(journal / "streams" / f"{stream}.json", {
        "name": stream, "kind": "agent_memory", "host": None, "platform": None,
        "created_at": int(datetime.fromisoformat(CONNECTED_AT).timestamp()),
        "last_day": previous_day, "last_segment": previous_segment, "seq": len(NOTES),
        "cid": source_key, "source": SOURCE, "last_marker": chain,
    })
    for day, facet, activity, query in VISITS:
        path = journal / "facets" / facet / "activities" / f"{day}.jsonl"
        record = next(row for row in rows_at(path) if row["id"] == activity)
        result = {"title": record["title"], "day": day, "facet": facet, "id": activity}
        digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        write_call(journal, day, SEARCH_SEGMENT, "search", {"query": query}, {
            "count": 1, "targets": [f"{path.relative_to(journal)}#{activity}"], "digest": digest,
        })


def write_call(journal: Path, day: str, segment: str, tool: str, arguments: dict, result: dict) -> None:
    target = journal / "chronicle" / day / "mcp.agent" / segment
    time = f"{segment[:2]}:{segment[2:4]}:{segment[4:6]}"
    timestamp = iso_at(day, time)
    is_save = tool == "save_memory"
    request = {"arguments": arguments}
    if not is_save:
        request["permission"] = {
            "generation": 1, "categories": CATEGORIES, "scope": "whole_journal",
        }
    write_json(target / "interaction.json", {
        "schema": 3, "agent_identity": f"sha256:{SOURCE}" if is_save else "Claude",
        "timestamp": timestamp, "tool_name": tool, "connection": CONNECTION, "request": request,
    })
    write_json(target / "outcome.json", {
        "schema": 1, "timestamp": timestamp, "outcome": "stored" if is_save else "served",
        "reason": None, "result": result,
    })


def install_corrections(journal: Path) -> None:
    for day, facet, activity, details in CORRECTIONS:
        path = journal / "facets" / facet / "activities" / f"{day}.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        rows = [json.loads(line) for line in lines]
        position, record = next((i, row) for i, row in enumerate(rows) if row["id"] == activity)
        timestamp = iso_at(day, "20:30:00")
        patch = {"details": details}
        edit_id = f"{facet}/{activity}/{timestamp}/0"
        edits = record.setdefault("edits", [])
        if any(edit.get("stretch", {}).get("id") == edit_id for edit in edits):
            continue
        edits.append({
            "timestamp": timestamp, "actor": "owner:update", "fields": ["details"], "note": "",
            "set": patch, "before": {"details": record.get("details", "")}, "stretch": {"id": edit_id},
        })
        record.update(patch)
        lines[position] = json.dumps(record, sort_keys=True) + "\n"
        path.write_text("".join(lines), encoding="utf-8")


def install_possible_names(journal: Path) -> None:
    sidecars: dict[Path, dict] = {}
    for day, segment, sentence, heard, slug in POSSIBLE_NAMES:
        target = journal / "chronicle" / day / "talk" / segment
        audio = target / "audio.jsonl"
        identity = read_json(journal / "entities" / slug / "entity.json")
        if target not in sidecars:
            source_digest = hashlib.sha256(audio.read_bytes()).hexdigest()
            sidecars[target] = {
                "schema": "solstone-possible-names-v1", "talent_version": "possible-names-v1-william-demo",
                "source": {"file": audio.name, "sha256": source_digest},
                "registry_revision": hashlib.sha256(b"william-demo").hexdigest(),
                "generated_at_ms": int(datetime.fromisoformat(iso_at(day, "20:45:00")).timestamp() * 1000),
                "entries": [],
            }
        row = next(row for row in rows_at(audio) if row.get("sentence_id") == sentence)
        words = row.get("corrected") or row["text"]
        start = words.encode().index(heard.encode())
        sidecars[target]["entries"].append({
            "sentence": sentence, "start_byte": start, "end_byte": start + len(heard.encode()),
            "heard": heard, "entity_id": identity["id"], "name": identity["name"],
        })
    for target, sidecar in sidecars.items():
        write_json(target / "talents" / "possible_names.json", sidecar)


def install_mark(journal: Path, mark_bundle: Path) -> None:
    target = journal / "link" / "ca"
    if not all((mark_bundle / name).is_file() for name in MARK_FILES):
        raise ValueError(f"Missing William's fixed demo mark bundle at {mark_bundle}")
    if target.resolve() == mark_bundle.resolve():
        return
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in MARK_FILES:
        shutil.copyfile(mark_bundle / name, target / name)
        (target / name).chmod(0o600 if name != "cert.pem" else 0o644)


_FACETS = ("company", "writing", "household", "stratford")


def activity_coordinates(journal: Path) -> dict[str, list[str]]:
    """Person slug to the activity coordinates a confirmed face may cite.

    Each coordinate is a JSON array ``["<facet>", "<day>", "<activity_id>"]``,
    the shape ``in_facet`` reads. Every activity with two or more people is
    included. A facet where the person appears only alone still gets that
    facet's earliest activity, so a connected agent there can see the face.
    """
    people = {
        path.parent.name
        for path in journal.glob("entities/*/entity.json")
        if read_json(path).get("type") == "Person"
    }
    by_person: dict[str, dict[str, list[tuple[str, str, bool]]]] = {}
    for path in sorted(journal.glob("facets/*/activities/*.jsonl")):
        if not (len(path.stem) == 8 and path.stem.isdigit()):
            continue
        facet = path.parent.parent.name
        if facet not in _FACETS:
            raise ValueError(f"Unexpected facet directory {facet}")
        for rec in rows_at(path):
            if rec.get("facet", facet) != facet:
                raise ValueError(f"{path}: activity {rec.get('id')} names facet {rec.get('facet')!r}")
            day = rec.get("day") or path.stem
            if day != path.stem:
                raise ValueError(f"{path}: activity {rec.get('id')} day {day} is not the file day")
            activity_id = rec.get("id")
            if not isinstance(activity_id, str) or not activity_id:
                raise ValueError(f"{path}: an activity is missing its id")
            participants = [
                item.get("entity_id")
                for item in rec.get("participation") or []
                if item.get("entity_id") in people
            ]
            multi = len(participants) >= 2
            for slug in participants:
                by_person.setdefault(slug, {}).setdefault(facet, []).append((day, activity_id, multi))

    coordinates: dict[str, list[str]] = {}
    for slug, facets in by_person.items():
        chosen: list[str] = []
        for facet in _FACETS:
            rows = facets.get(facet)
            if not rows:
                continue
            multi_rows = [row for row in rows if row[2]]
            for day, activity_id, _multi in (multi_rows or [min(rows)]):
                chosen.append(json.dumps([facet, day, activity_id], separators=(",", ":")))
        coordinates[slug] = sorted(set(chosen))
    return coordinates


def install_faces(journal: Path, project: Path = PROJECT) -> int:
    manifest = project / "photos" / "faces" / "install.json"
    if not manifest.exists():
        return 0
    from PIL import Image

    by_entity = read_json(manifest)["by_entity"]
    person_slugs = [path.parent.name for path in sorted(journal.glob("entities/*/entity.json"))
                    if read_json(path)["type"] == "Person"]
    if len(person_slugs) > 128:
        raise ValueError("Too many people for William's synthetic face fixtures")
    portraits = []
    for slug, relative in sorted(by_entity.items()):
        if not re.fullmatch(r"[a-z0-9_]+", slug) or Path(relative).is_absolute():
            raise ValueError(f"Unsafe portrait manifest entry for {slug!r}")
        directory = journal / "entities" / slug
        if slug not in person_slugs:
            raise ValueError(f"Cannot install a person portrait for {slug}")
        source = (project / relative).resolve(strict=True)
        if not source.is_relative_to(project.resolve()):
            raise ValueError(f"Portrait for {slug} is outside the William project")
        with Image.open(source) as image:
            if image.format != "JPEG" or image.width != 256:
                raise ValueError(f"Portrait for {slug} must be a 256-pixel-wide JPEG")
            image.verify()
        portraits.append((slug, directory, source.read_bytes()))

    anchors = activity_coordinates(journal)
    for slug, directory, jpeg in portraits:
        stamp = "2025-12-31T21:00:00Z"
        embedding = [0.0] * 128
        embedding[person_slugs.index(slug)] = 1.0
        face = {
            # Synthetic unit vector required by the confirmed-state reader. No model produced it.
            "embedding": embedding,
            "metadata": {
                "schema_version": 1, "day": "20251231", "stream": "william-demo",
                "stream_layout": "named", "segment_key": "210000_1", "source_name": slug,
                "frame_id": 0, "face_idx": 0, "activities": anchors.get(slug, []),
                "source": "anchored",
                "label_text": None, "quality": 1, "det_score": 1, "face_w": 256,
                "category": "portrait", "crop": None, "added_at": stamp, "rejected": False,
            },
        }
        write_json(directory / "faces_state.json", {
            "schema_version": 1, "last": None, "dismissed_at": None,
            "dismissed_looks": [], "rejections": [], "photo": {
                "face": face, "encoder": {"id": "william-demo-portrait", "sha256": "0" * 64, "width": 128},
                "chosen_at": stamp, "jpeg": list(jpeg),
            },
        })
        (directory / "photo.jpg").write_bytes(jpeg)
    return len(portraits)


READER_CLOCK = "2025-12-31T22:00:00Z"
SEEN_AT = "2025-12-31T21:59:50Z"
# The Thinking page reduces evidence at the wall clock. The product ready TTL
# is 93600 seconds, which is already past on a 2026 wall clock, so this frozen
# journal stays ready through the year after the demo. observed_at stays at
# SEEN_AT so the convey clock does not call the record future-dated.
EVIDENCE_EXPIRES_AT = "2027-12-31T22:00:00Z"
# Catalog sha256 of Qwen3.5-4B-Q4_K_M.gguf at journal v2.0.102. The reader
# does not re-hash the file. It checks that the brain fingerprint is the
# canonical digest of this desired string.
LOCAL_MODEL_SHA256 = "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4"
LOCAL_MODEL_ID = "local/qwen3.5-4b"
LOCAL_MODEL_PATH = (
    "/journal/cache/providers/local/models/local__qwen3.5-4b/Qwen3.5-4B-Q4_K_M.gguf"
)
LOCAL_PROJECTOR_PATH = (
    "/journal/cache/providers/local/models/local__qwen3.5-4b/mmproj-F16.gguf"
)
PAIRED_AT = "2025-01-02T12:00:00Z"
DEVICES = (("phone", "ios"), ("computer", "macos"))
PLACEHOLDER_NAMES = {"unknown", "unknown speaker", "speaker", "participant", "colleague"}


def _device_fingerprint(label: str) -> str:
    return hashlib.sha256(f"william-journal:device:{label}".encode()).hexdigest()


def _device_instance(label: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"william-journal:device:{label}"))


def install_devices(journal: Path) -> None:
    """Two paired devices, last seen ten seconds before the reader clock."""
    state_path = journal / "link" / "ca" / "state.json"
    journal_instance = ""
    if state_path.is_file():
        journal_instance = json.loads(state_path.read_text(encoding="utf-8")).get("instance_id", "")
    clients = []
    devices = {}
    for label, platform in DEVICES:
        fingerprint = _device_fingerprint(label)
        instance_id = _device_instance(label)
        if instance_id == journal_instance:
            raise SystemExit(f"{label}: device id collides with the journal")
        clients.append({
            "fingerprint": fingerprint,
            "device_label": label,
            "paired_at": PAIRED_AT,
            "instance_id": instance_id,
            "role": "",
            "kind": "cert",
            "platform": platform,
        })
        devices[fingerprint] = {
            "last_seen_at": SEEN_AT,
            "last_accepted_ingest_at": SEEN_AT,
        }
    write_json(journal / "link" / "authorized_clients.json", clients)
    write_json(journal / "link" / "devices.json", devices)


def _placeholder_name(name: str) -> bool:
    query = " ".join(name.casefold().split())
    if query in PLACEHOLDER_NAMES:
        return True
    for prefix in ("speaker ", "participant ", "colleague "):
        rest = query.removeprefix(prefix)
        if rest == query:
            continue
        if prefix != "colleague " and rest.isascii() and rest.isdigit() and rest:
            return True
        if prefix == "speaker " and len(rest) == 1 and rest.isascii() and rest.isalpha():
            return True
        if prefix == "colleague " and len(rest) == 1 and rest.isascii() and rest.isalpha():
            return True
    return False


def _admissible_person(entity: dict) -> bool:
    return (
        entity.get("type") == "Person"
        and not entity.get("blocked")
        and isinstance(entity.get("name"), str)
        and not _placeholder_name(entity["name"])
    )


def _segment_for_slug(journal: Path, install: dict, slug: str) -> tuple[str, str, str]:
    found = None
    for key, row in install["by_segment"].items():
        if slug not in (row.get("speakers") or []):
            continue
        day, stream, segment = key.split("/")
        if (journal / "chronicle" / day / stream / segment).is_dir():
            return day, stream, segment
        found = (day, stream, segment)
    if found is None:
        raise SystemExit(f"{slug}: no segment in the audio install")
    raise SystemExit(f"{slug}: segment {found[0]}/{found[1]}/{found[2]} is not in the journal")


def _npy(descr: str, shape: tuple[int, ...], payload: bytes) -> bytes:
    if len(shape) == 0:
        shape_text = "()"
    elif len(shape) == 1:
        shape_text = f"({shape[0]},)"
    else:
        shape_text = "(" + ", ".join(str(item) for item in shape) + ")"
    body = f"{{'descr': '{descr}', 'fortran_order': False, 'shape': {shape_text}, }}".encode("ascii")
    pad = (64 - ((10 + len(body) + 1) % 64)) % 64
    header = body + b" " * pad + b"\n"
    return b"\x93NUMPY\x01\x00" + len(header).to_bytes(2, "little") + header + payload


def _f32_bytes(values: list[float]) -> bytes:
    return struct.pack("<" + "f" * len(values), *values)


def install_voices(journal: Path, project: Path = PROJECT) -> dict:
    """Install the extracted centroids in the archives the reader loads."""
    voiceprints = json.loads((project / "audio" / "voiceprints.json").read_text(encoding="utf-8"))
    install = json.loads((project / "audio" / "install.json").read_text(encoding="utf-8"))
    entities = journal / "entities"
    people = []
    for path in sorted(entities.glob("*/entity.json")):
        entity = json.loads(path.read_text(encoding="utf-8"))
        if _admissible_person(entity):
            people.append((path.parent, entity))
    principals = [entity["id"] for _directory, entity in people if entity.get("is_principal") is True]
    if principals != ["william_shakespeare"]:
        raise SystemExit(f"expected William as the only principal, found {principals}")
    threshold = _f32_bytes([float(voiceprints["thresholds"]["OWNER_THRESHOLD"])])
    written = []
    for directory, entity in people:
        slug = entity["id"]
        speaker = voiceprints["speakers"].get(slug)
        if speaker is None:
            continue
        vector = list(struct.unpack("<256f", _f32_bytes([float(value) for value in speaker["centroid_256"]])))
        if len(vector) != 256 or sum(value * value for value in vector) == 0.0:
            raise SystemExit(f"{slug}: centroid is not a nonzero 256-vector")
        packed = _f32_bytes(vector)
        if slug == "william_shakespeare":
            _save_npz(directory / "owner_centroid.npz", {
                "centroid.npy": _npy("<f4", (256,), packed),
                "threshold.npy": _npy("<f4", (), threshold),
                "cluster_size.npy": _npy("<i4", (), struct.pack("<i", int(speaker["segments_count"]))),
            })
            stale = directory / "voiceprints.npz"
            if stale.exists():
                stale.unlink()
            continue
        day, stream, segment = _segment_for_slug(journal, install, slug)
        started = datetime.strptime(segment.split("_", 1)[0], "%H%M%S").replace(
            year=int(day[:4]), month=int(day[4:6]), day=int(day[6:]),
            tzinfo=ZoneInfo("Europe/London"),
        )
        metadata = json.dumps({
            "day": day,
            "last_seen_ts": int(started.timestamp() * 1000),
            "segment_key": segment,
            "stream": stream,
        }, separators=(",", ":"))
        encoded = b"".join(ord(char).to_bytes(4, "little") for char in metadata)
        _save_npz(directory / "voiceprints.npz", {
            "embeddings.npy": _npy("<f4", (1, 256), packed),
            "metadata.npy": _npy(f"<U{len(metadata)}", (1,), encoded),
        })
        written.append(slug)
    current_path = journal / "awareness" / "current.json"
    current = {}
    if current_path.is_file():
        current = json.loads(current_path.read_text(encoding="utf-8"))
    voiceprint = current.get("voiceprint")
    if not isinstance(voiceprint, dict):
        voiceprint = {}
    voiceprint["status"] = "confirmed"
    current["voiceprint"] = voiceprint
    write_json(current_path, current)
    if len(written) != 18:
        raise SystemExit(f"expected 18 known voices, wrote {len(written)}")
    return {"known_voices": len(written), "owner": "william_shakespeare"}


def _save_npz(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    temporary.replace(path)


def _oplog_leaf(file_id: str, opened: str) -> str:
    source_tag = hashlib.sha256(b"think").hexdigest()[:32]
    run_tag = hashlib.sha256(b"daily").hexdigest()[:32]
    return f"oplog--think~{source_tag}--{opened}--{file_id}--daily~{run_tag}.jsonl"


def _opened_for(day: str) -> str:
    if day == "20251231":
        return "20251231T215000.000000Z"
    following = date(int(day[:4]), int(day[4:6]), int(day[6:])) + timedelta(days=1)
    return following.strftime("%Y%m%d") + "T060000.000000Z"


def install_nightly_runs(journal: Path) -> int:
    """One finished daily run in each chronicle day, naming the talents that day wrote."""
    chronicle = journal / "chronicle"
    written = 0
    for day_dir in sorted(path for path in chronicle.iterdir() if path.is_dir() and len(path.name) == 8):
        day = day_dir.name
        talents = []
        if (day_dir / "talents" / "pulse.jsonl").is_file():
            talents.append("pulse")
        if (day_dir / "talents" / "morning_briefing.json").is_file():
            talents.append("morning_briefing")
        opened = _opened_for(day)
        file_ids = [
            hashlib.sha256(f"william-journal:daily:{day}:{index}".encode()).hexdigest()[:32]
            for index in range(8)
        ]
        if len(set(file_ids)) != 8:
            raise SystemExit(f"{day}: daily file ids are not distinct")
        leaves = [_oplog_leaf(file_id, opened) for file_id in file_ids]
        if any(len(leaf) > 220 for leaf in leaves):
            raise SystemExit(f"{day}: oplog name is too long")
        header = json.dumps(
            {"_solstone_oplog_v": 1, "candidates": leaves},
            separators=(",", ":"),
        ) + "\n"
        if len(header.encode()) > 2048:
            raise SystemExit(f"{day}: admission header is too long")
        opened_at = datetime.strptime(opened, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=UTC)
        opened_ms = int(opened_at.timestamp() * 1000)
        events = []
        for talent in talents:
            events.append({"day": day, "event": "talent.dispatch", "mode": "daily", "name": talent})
            events.append({"day": day, "event": "talent.complete", "mode": "daily", "name": talent})
        events.append({"day": day, "duration_ms": 1000, "event": "run.complete", "mode": "daily"})
        for index, event in enumerate(events):
            event["ts"] = opened_ms + index
        body = header + "".join(json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n" for event in events)
        health = day_dir / "health"
        health.mkdir(parents=True, exist_ok=True)
        for previous in health.glob("oplog--think~*--daily~*.jsonl"):
            previous.unlink()
        (health / leaves[0]).write_text(body, encoding="utf-8")
        written += 1
    return written


def _canonical_sha256(document: dict) -> str:
    """SHA-256 of compact key-sorted JSON. Matches the bundled-lane fingerprint at v2.0.102 for these documents."""
    encoded = json.dumps(document, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def _desired_runtime_fingerprint() -> str:
    """The 7-field desired fingerprint `bundled_runtime_desired_fingerprint` publishes."""
    return _canonical_sha256({
        "artifact_target_fingerprint_sha256": LOCAL_MODEL_SHA256,
        "backend": "vulkan",
        "binary_path": None,
        "model_id": LOCAL_MODEL_ID,
        "model_path": LOCAL_MODEL_PATH,
        "projector_path": LOCAL_PROJECTOR_PATH,
        "provider": "local",
    })


def _brain_fingerprint(desired: str) -> str:
    """`build_active_brain_fingerprint` for lane bundled. The HMAC key is not an input."""
    return _canonical_sha256({
        "active": {"model": LOCAL_MODEL_ID, "provider": "local"},
        "bundled_runtime": desired,
        "lane": "bundled",
        "schema_version": 1,
    })


def install_thinking(journal: Path) -> dict:
    """Local on-computer thinking, observed ready just before the reader clock.

    Provider `local` with no endpoint is lane `bundled`. A missing runtime file
    is phase `stopped`, which the reader shows as the local model not running,
    so the runtime record is written. Evidence is observed at the locked clock
    and expires at EVIDENCE_EXPIRES_AT, after the wall clock the Thinking page uses.
    """
    config_path = journal / "config" / "journal.json"
    config = read_json(config_path)
    providers = config.setdefault("providers", {})
    active = providers.setdefault("active", {})
    active["provider"] = "local"
    active["model"] = LOCAL_MODEL_ID
    local = providers.get("local")
    if isinstance(local, dict):
        for key in ("endpoint_url", "served_model_id", "credential"):
            local.pop(key, None)
        if not local:
            providers.pop("local", None)
    write_json(config_path, config)

    desired = _desired_runtime_fingerprint()
    fingerprint = _brain_fingerprint(desired)
    evidence = {"expires_at": EVIDENCE_EXPIRES_AT, "observed_at": SEEN_AT, "status": "ok"}
    write_json(journal / "health" / "brain.json", {
        "active_lane": "bundled",
        "active_model": LOCAL_MODEL_ID,
        "active_provider": "local",
        "aggregate_state": "ready",
        "checking": None,
        "diagnostic": {},
        "evidence": {
            "configuration": evidence,
            "generate": evidence,
            "lane_prerequisites": evidence,
        },
        "fingerprint_sha256": fingerprint,
        "reason_code": None,
        "revision": 1,
        "runtime_failure_marker": None,
        "schema_version": 1,
        "updated_at": SEEN_AT,
    })
    write_json(journal / "health" / "providers" / "runtime" / "local.json", {
        "attempt": 0,
        "desired_fingerprint_sha256": desired,
        "detail": {},
        "display_deadline_at": None,
        "generation": 1,
        "incarnation": "william-local",
        "owner": None,
        "phase": "ready",
        "process": None,
        "provider": "local",
        "reason_code": None,
        "revision": 1,
        "schema_version": 1,
        "updated_at": SEEN_AT,
    })
    # Inspection returns fingerprint_key_unavailable unless this file is exactly 32 bytes.
    # The bundled fingerprint does not fold the key in. It only has to be present and that length.
    key = hashlib.sha256(b"william-journal:brain-fingerprint-key").digest()
    key_path = journal / "health" / "brain-fingerprint.key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key)
    return {"lane": "bundled", "fingerprint_sha256": fingerprint}


def install_health_observation(journal: Path) -> None:
    """A caught-up health observation ten seconds before the reader clock."""
    write_json(journal / "stats-health.json", {
        "version": 1,
        "generated_at": SEEN_AT,
        "backlog": {
            "days": [],
            "pending_days": 0,
            "stuck_days": 0,
            "degraded": False,
        },
    })


def _ensure_facet_links(journal: Path) -> int:
    try:
        from backdrop import ensure_facet_entity_links
    except ImportError:
        from .backdrop import ensure_facet_entity_links
    return ensure_facet_entity_links(journal)


def install(journal: Path, mark_bundle: Path) -> dict:
    try:
        from converter import refresh_pulse_windows
    except ImportError:
        from .converter import refresh_pulse_windows
    install_mark(journal, mark_bundle)
    install_agent(journal)
    install_corrections(journal)
    install_possible_names(journal)
    return {"corrections": len(CORRECTIONS), "possible_names": len(POSSIBLE_NAMES),
            "agent_notes": len(NOTES), "agent_interactions": len(NOTES) + len(VISITS),
            "facet_links_added": _ensure_facet_links(journal),
            "faces": install_faces(journal),
            "pulse_windows": refresh_pulse_windows(journal),
            "devices": len(DEVICES),
            "voices": install_voices(journal),
            "nightly_runs": install_nightly_runs(journal),
            "health_observed_at": SEEN_AT,
            "thinking": install_thinking(journal),
            **install_devices_result(journal)}


def install_devices_result(journal: Path) -> dict:
    install_devices(journal)
    install_health_observation(journal)
    return {"reader_clock": READER_CLOCK}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, default=JOURNAL)
    parser.add_argument("--mark-bundle", type=Path, default=JOURNAL / "link" / "ca")
    args = parser.parse_args()
    journal = args.journal.resolve()
    if "agent-reveals-william" in journal.parts or (
        journal != JOURNAL.resolve() and not journal.is_relative_to("/var/tmp")
    ):
        parser.error("Use the William build tree or a disposable /var/tmp copy")
    if not (journal / "entities" / "william_shakespeare" / "entity.json").is_file():
        parser.error("Expected a converted William journal")
    print(json.dumps(install(journal, args.mark_bundle.resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
