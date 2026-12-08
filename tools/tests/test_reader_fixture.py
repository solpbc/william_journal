# SPDX-License-Identifier: CC-BY-NC-4.0
# Copyright (c) 2026 sol pbc

"""Records the public reader fixture has to carry for journal 2.0.102."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import struct
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
PROJECT = TOOLS.parent
JOURNAL = PROJECT / "build" / "journal"
READER_MS = 1767218400000
SEEN_AT = "2025-12-31T21:59:50Z"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lived_in = _load("william_lived_in_fixture", TOOLS / "lived_in.py")
converter = _load("william_converter_fixture", TOOLS / "converter.py")
prepare = _load("william_prepare_fixture", PROJECT / "site" / "reader" / "prepare.py")
integrity = _load("william_integrity_fixture", TOOLS / "integrity_receipt.py")


def test_reader_day_pulse_window_is_saved_with_the_summary() -> None:
    day = "20251231"
    pulse_path = JOURNAL / "chronicle" / day / "talents" / "pulse.jsonl"
    row = json.loads(pulse_path.read_text(encoding="utf-8"))
    assert row["full_details"].strip()
    assert "narrative_window" not in row
    window = row["window"]
    for key in ("segments", "activities", "input_segments", "input_activities"):
        assert isinstance(window[key], int) and window[key] >= 0
    assert window["since_ms"] is None
    assert window["segments"] == window["input_segments"]
    assert window["activities"] == window["input_activities"]
    assert all(isinstance(gap, str) for gap in window["gaps"])
    assert (window["segments"], window["activities"]) == converter._day_pulse_counts(JOURNAL, day)


def test_paired_devices_are_current_at_the_reader_clock_and_offline_later() -> None:
    from datetime import datetime, timezone

    clients = json.loads((JOURNAL / "link" / "authorized_clients.json").read_text(encoding="utf-8"))
    devices = json.loads((JOURNAL / "link" / "devices.json").read_text(encoding="utf-8"))
    assert [client["device_label"] for client in clients] == ["phone", "computer"]
    assert [client["platform"] for client in clients] == ["ios", "macos"]
    for client in clients:
        assert client["kind"] == "cert"
        assert client["role"] == ""
        assert len(client["fingerprint"]) == 64
        assert client["fingerprint"] == client["fingerprint"].lower()
        assert client["paired_at"] <= "2025-12-31T22:00:00Z"
        activity = devices[client["fingerprint"]]
        assert set(activity) == {"last_seen_at", "last_accepted_ingest_at"}
        assert activity["last_seen_at"] == SEEN_AT
        assert activity["last_accepted_ingest_at"] == SEEN_AT
    seen_ms = int(datetime.fromisoformat(SEEN_AT.replace("Z", "+00:00")).timestamp() * 1000)
    wall = int(datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert 0 <= READER_MS - seen_ms < 30_000
    assert 0 <= READER_MS - seen_ms < 360_000
    assert wall - seen_ms > 360_000


def _npy_blob(blob: bytes) -> tuple[dict, bytes]:
    """Parse one NPY the way journal 2.0.102 does: v1 header, exact payload."""
    assert blob[:8] == b"\x93NUMPY\x01\x00"
    header_len = int.from_bytes(blob[8:10], "little")
    header = blob[10:10 + header_len].decode("utf-8")
    payload = blob[10 + header_len:]
    meta = ast.literal_eval(header.strip())
    assert meta["fortran_order"] is False
    descr = meta["descr"]
    shape = meta["shape"]
    assert isinstance(shape, tuple)
    elements = 1
    for dimension in shape:
        elements *= dimension
    if descr.startswith("<U"):
        item = int(descr[2:]) * 4
    else:
        assert descr in {"<f4", "<i4"}
        item = int(descr[2:])
    assert len(payload) == elements * item
    return meta, payload


def _stored_npz(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        members = {}
        for info in archive.infolist():
            assert info.compress_type == zipfile.ZIP_STORED
            assert "/" not in info.filename
            members[info.filename] = archive.read(info)
    return members


def _f32_values(payload: bytes) -> list[float]:
    count = len(payload) // 4
    return list(struct.unpack("<" + "f" * count, payload))


def _round_trip_f32(values: list[float]) -> list[float]:
    return _f32_values(struct.pack("<" + "f" * len(values), *values))


def _unicode_row(payload: bytes) -> str:
    chars = []
    for offset in range(0, len(payload), 4):
        code = int.from_bytes(payload[offset:offset + 4], "little")
        if code:
            chars.append(chr(code))
    return "".join(chars)


def test_stored_npy_matches_the_reader_shapes() -> None:
    packed = lived_in._f32_bytes([0.5] * 256)
    meta, payload = _npy_blob(lived_in._npy("<f4", (1, 256), packed))
    assert meta["descr"] == "<f4" and meta["shape"] == (1, 256) and payload == packed
    meta, payload = _npy_blob(lived_in._npy("<f4", (256,), packed))
    assert meta["shape"] == (256,) and payload == packed
    scalar = lived_in._f32_bytes([0.43])
    meta, payload = _npy_blob(lived_in._npy("<f4", (), scalar))
    assert meta["shape"] == () and payload == scalar
    count = struct.pack("<i", 303)
    meta, payload = _npy_blob(lived_in._npy("<i4", (), count))
    assert meta["descr"] == "<i4" and meta["shape"] == () and payload == count
    text = '{"day":"20251231"}'
    encoded = b"".join(ord(char).to_bytes(4, "little") for char in text)
    meta, payload = _npy_blob(lived_in._npy(f"<U{len(text)}", (1,), encoded))
    assert meta["descr"] == f"<U{len(text)}" and meta["shape"] == (1,)
    assert _unicode_row(payload) == text


def test_known_voices_use_the_journal_entity_directories() -> None:
    voiceprints = json.loads((PROJECT / "audio" / "voiceprints.json").read_text(encoding="utf-8"))
    install = json.loads((PROJECT / "audio" / "install.json").read_text(encoding="utf-8"))
    by_id = {}
    principals = []
    for path in sorted((JOURNAL / "entities").glob("*/entity.json")):
        entity = json.loads(path.read_text(encoding="utf-8"))
        by_id[entity["id"]] = (path.parent, entity)
        if lived_in._admissible_person(entity) and entity.get("is_principal") is True:
            principals.append(entity["id"])
    assert principals == ["william_shakespeare"]
    slugs = [slug for slug in voiceprints["slugs"] if slug != "william_shakespeare"]
    assert len(slugs) == 18
    archives = list((JOURNAL / "entities").glob("*/voiceprints.npz"))
    assert len(archives) == 18
    for slug in slugs:
        directory, entity = by_id[slug]
        assert lived_in._admissible_person(entity)
        members = _stored_npz(directory / "voiceprints.npz")
        assert set(members) == {"embeddings.npy", "metadata.npy"}
        embeddings, embedding_bytes = _npy_blob(members["embeddings.npy"])
        assert embeddings["descr"] == "<f4" and embeddings["shape"] == (1, 256)
        expected = _round_trip_f32([float(value) for value in voiceprints["speakers"][slug]["centroid_256"]])
        assert _f32_values(embedding_bytes) == expected
        assert sum(value * value for value in expected) != 0.0
        metadata, metadata_bytes = _npy_blob(members["metadata.npy"])
        assert metadata["descr"].startswith("<U") and metadata["shape"] == (1,)
        row = json.loads(_unicode_row(metadata_bytes))
        key = f"{row['day']}/{row['stream']}/{row['segment_key']}"
        assert slug in install["by_segment"][key]["speakers"]
        assert (JOURNAL / "chronicle" / row["day"] / row["stream"] / row["segment_key"]).is_dir()
    owner_dir, _owner = by_id["william_shakespeare"]
    assert not (owner_dir / "voiceprints.npz").exists()
    members = _stored_npz(owner_dir / "owner_centroid.npz")
    centroid, centroid_bytes = _npy_blob(members["centroid.npy"])
    assert centroid["descr"] == "<f4" and centroid["shape"] == (256,)
    expected = _round_trip_f32(
        [float(value) for value in voiceprints["speakers"]["william_shakespeare"]["centroid_256"]]
    )
    assert _f32_values(centroid_bytes) == expected
    assert sum(value * value for value in expected) != 0.0
    threshold, threshold_bytes = _npy_blob(members["threshold.npy"])
    assert threshold["descr"] == "<f4" and threshold["shape"] == ()
    assert threshold_bytes == struct.pack("<f", float(voiceprints["thresholds"]["OWNER_THRESHOLD"]))
    cluster, cluster_bytes = _npy_blob(members["cluster_size.npy"])
    assert cluster["descr"] == "<i4" and cluster["shape"] == ()
    assert cluster_bytes == struct.pack("<i", int(voiceprints["speakers"]["william_shakespeare"]["segments_count"]))
    assert not (JOURNAL / "entities" / "not_a_person" / "voiceprints.npz").exists()
    awareness = json.loads((JOURNAL / "awareness" / "current.json").read_text(encoding="utf-8"))
    assert awareness["voiceprint"]["status"] == "confirmed"


def test_local_thinking_is_ready_at_the_reader_clock() -> None:
    config = json.loads((JOURNAL / "config" / "journal.json").read_text(encoding="utf-8"))
    assert config["identity"]["name"] == "William Shakespeare"
    assert config["timezone"] == "Europe/London"
    active = config["providers"]["active"]
    assert active["provider"] == "local"
    assert active["model"] == "local/qwen3.5-4b"
    assert "endpoint_url" not in json.dumps(config["providers"])
    assert "served_model_id" not in json.dumps(config["providers"])
    assert "confidential" not in config.get("services", {})
    key = (JOURNAL / "health" / "brain-fingerprint.key").read_bytes()
    assert len(key) == 32
    runtime = json.loads((JOURNAL / "health" / "providers" / "runtime" / "local.json").read_text(encoding="utf-8"))
    assert runtime["schema_version"] == 1
    assert runtime["provider"] == "local"
    assert runtime["phase"] == "ready"
    assert runtime["reason_code"] is None
    desired = lived_in._desired_runtime_fingerprint()
    assert runtime["desired_fingerprint_sha256"] == desired
    assert len(desired) == 64
    brain = json.loads((JOURNAL / "health" / "brain.json").read_text(encoding="utf-8"))
    assert brain["schema_version"] == 1
    assert brain["aggregate_state"] == "ready"
    assert brain["reason_code"] is None
    assert brain["active_lane"] == "bundled"
    assert brain["checking"] is None
    assert brain["runtime_failure_marker"] is None
    assert brain["revision"] == 1
    assert brain["active_provider"] == "local"
    assert brain["active_model"] == "local/qwen3.5-4b"
    assert brain["updated_at"] == SEEN_AT
    assert brain["fingerprint_sha256"] == lived_in._brain_fingerprint(desired)
    expires = datetime.fromisoformat(lived_in.EVIDENCE_EXPIRES_AT.replace("Z", "+00:00"))
    clock = datetime.fromisoformat(lived_in.READER_CLOCK.replace("Z", "+00:00"))
    wall = datetime.fromisoformat("2026-12-08T18:00:00+00:00")
    assert expires > clock and expires > wall
    for name in ("configuration", "lane_prerequisites", "generate"):
        component = brain["evidence"][name]
        assert component["status"] == "ok"
        assert component.get("reason_code") is None
        assert component["observed_at"] == SEEN_AT
        assert component["expires_at"] == lived_in.EVIDENCE_EXPIRES_AT
    golden = "c" * 64
    assert lived_in._brain_fingerprint(golden) == "e12b68048bd4c1bcced9a5f4a9bb48c66b7d36cdc4a94399e936e9c42495cc50"


def test_health_observation_is_caught_up_just_before_the_reader_clock() -> None:
    observation = json.loads((JOURNAL / "stats-health.json").read_text(encoding="utf-8"))
    assert observation["version"] == 1
    assert observation["generated_at"] == SEEN_AT
    backlog = observation["backlog"]
    assert backlog["days"] == []
    assert backlog["pending_days"] == 0
    assert backlog["stuck_days"] == 0
    assert backlog["degraded"] is False


def test_each_chronicle_day_has_one_daily_run_and_no_failure() -> None:
    days = [path for path in (JOURNAL / "chronicle").iterdir() if path.is_dir() and len(path.name) == 8]
    assert len(days) == 365
    for day_dir in days:
        logs = list((day_dir / "health").glob("oplog--think~*--daily~*.jsonl"))
        assert len(logs) == 1, day_dir.name
        text = logs[0].read_text(encoding="utf-8")
        header, _, body = text.partition("\n")
        admission = json.loads(header)
        assert admission["_solstone_oplog_v"] == 1
        assert len(admission["candidates"]) == 8
        assert logs[0].name in admission["candidates"]
        events = [json.loads(line) for line in body.splitlines() if line.strip()]
        assert all(event["day"] == day_dir.name and event["mode"] == "daily" for event in events)
        assert all(isinstance(event["ts"], int) and event["ts"] <= READER_MS for event in events)
        assert not any(event["event"] == "talent.fail" for event in events)
        assert not any(event["event"] == "activity.detected" for event in events)
        assert any(event["event"] == "run.complete" for event in events)


def test_public_prepare_refuses_a_key_and_a_symlink(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    (journal / "link" / "ca").mkdir(parents=True)
    os.environ.pop("WILLIAM_READER_PRIVATE", None)
    prepare.refuse_unkeyed_fixture(journal)
    key = journal / "link" / "ca" / "private.pem"
    key.write_text("secret", encoding="utf-8")
    with pytest.raises(SystemExit):
        prepare.refuse_unkeyed_fixture(journal)
    key.unlink()
    link = journal / "link" / "elsewhere"
    link.symlink_to(journal)
    with pytest.raises(SystemExit):
        prepare.refuse_unkeyed_fixture(journal)
    link.unlink()
    os.environ["WILLIAM_READER_PRIVATE"] = "1"
    try:
        prepare.refuse_unkeyed_fixture(journal)
        key.write_text("secret", encoding="utf-8")
        prepare.refuse_unkeyed_fixture(journal)
        other = journal / "notes" / "private.pem"
        other.parent.mkdir()
        other.write_text("secret", encoding="utf-8")
        with pytest.raises(SystemExit):
            prepare.refuse_unkeyed_fixture(journal)
        other.unlink()
        key.unlink()
        key.symlink_to(other)
        with pytest.raises(SystemExit):
            prepare.refuse_unkeyed_fixture(journal)
    finally:
        os.environ.pop("WILLIAM_READER_PRIVATE", None)


def test_start_script_freezes_the_process_clock_without_an_advancing_offset() -> None:
    text = (PROJECT / "site" / "reader" / "start.sh").read_text(encoding="utf-8")
    assert "FAKETIME='2025-12-31 22:00:00'" in text
    assert "FAKETIME_DONT_FAKE_MONOTONIC=1" in text
    assert "ldd" in text
    assert "@" not in text.split("FAKETIME=", 1)[1].split("\n", 1)[0]


def test_dockerfile_does_not_set_the_private_flag() -> None:
    text = (PROJECT / "site" / "reader" / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV WILLIAM_READER_PRIVATE" not in text
    assert "WILLIAM_READER_PRIVATE=1" not in text


def test_integrity_recompute_keeps_a_non_ok_receipt_non_ok() -> None:
    receipt = {
        "unavailable": False,
        "checked_at_ms": READER_MS,
        "incomplete": False,
        "days_unreadable": 0,
        "findings": [{"tier": 1, "kind": "damaged_record"}],
    }
    assert integrity.recompute(receipt) == "needs_attention"
    clean = {
        "unavailable": False,
        "checked_at_ms": READER_MS,
        "incomplete": False,
        "days_unreadable": 0,
        "findings": [],
    }
    assert integrity.recompute(clean) == "ok"


def test_reader_clock_millisecond_is_the_locked_instant() -> None:
    from datetime import datetime, timezone
    instant = datetime(2025, 12, 31, 22, 0, tzinfo=timezone.utc)
    assert int(instant.timestamp() * 1000) == READER_MS
