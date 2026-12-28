# SPDX-License-Identifier: CC-BY-NC-4.0
# Copyright (c) 2026 sol pbc

"""Tests for the William journal backdrop generator, converter, and schema contracts."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, time, timedelta

import pytest


def _load_tools():
    tools_dir = Path(__file__).resolve().parents[1]
    pkg_name = "william_journal_tools"
    if pkg_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            tools_dir / "__init__.py",
            submodule_search_locations=[str(tools_dir)],
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = mod
        spec.loader.exec_module(mod)

    backdrop = importlib.import_module(f"{pkg_name}.backdrop")
    contracts = importlib.import_module(f"{pkg_name}.contracts")
    converter = importlib.import_module(f"{pkg_name}.converter")
    dayplan = importlib.import_module(f"{pkg_name}.dayplan")
    stamp = importlib.import_module(f"{pkg_name}.stamp")
    world_data = importlib.import_module(f"{pkg_name}.world_data")
    return backdrop, contracts, converter, dayplan, stamp, world_data


backdrop, contracts, converter, dayplan, stamp, world_data = _load_tools()

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
PROJECT_DIR = Path(__file__).resolve().parents[2]
BACKDROP_BUILD_DIR = PROJECT_DIR / "build" / "journal"
SOLSTONE_REPO = Path(os.environ.get("WILLIAM_SOLSTONE_REPO") or Path.home() / "projects" / "solstone-journal")
_RUNTIME_SOLSTONE_BIN = Path("/var/tmp/william-journal-runtime/prefix/current/bin/solstone")
SOLSTONE_BIN = (
    Path(os.environ["WILLIAM_SOLSTONE_BIN"])
    if "WILLIAM_SOLSTONE_BIN" in os.environ
    else _RUNTIME_SOLSTONE_BIN
    if _RUNTIME_SOLSTONE_BIN.is_file()
    else SOLSTONE_REPO / "core" / "target" / "debug" / "solstone"
)


def test_world_data_counts() -> None:
    assert len(world_data.CANON_CAST) == 71
    assert any(c.slug == "william_shakespeare" and c.is_principal for c in world_data.CANON_CAST)
    assert sum(1 for c in world_data.CANON_CAST if c.is_principal) == 1
    assert len(world_data.FACET_EXTRA_ENTITIES) == 16
    assert len(world_data.FACET_DEFINITIONS) == 4
    assert set(world_data.FACET_DEFINITIONS.keys()) == {"company", "writing", "household", "stratford"}


_UUID_V4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def test_facet_ids_are_fixed_and_well_formed(tmp_path: Path) -> None:
    """Each facet keeps one UUIDv4, in the generator and in the committed tree."""
    seen = set()
    for slug, fdef in world_data.FACET_DEFINITIONS.items():
        facet_id = fdef["id"]
        assert _UUID_V4.fullmatch(facet_id), slug
        assert facet_id not in seen
        seen.add(facet_id)
        stored = json.loads((BACKDROP_BUILD_DIR / "facets" / slug / "facet.json").read_text())
        assert stored["id"] == facet_id

    journal = tmp_path / "journal"
    backdrop.write_entities_and_facets(journal)
    for slug, fdef in world_data.FACET_DEFINITIONS.items():
        written = json.loads((journal / "facets" / slug / "facet.json").read_text())
        assert written["id"] == fdef["id"]


def test_face_manifest_writes_the_confirmed_state_and_its_jpeg(tmp_path: Path) -> None:
    from PIL import Image
    from william_journal_tools.lived_in import install_faces

    journal = tmp_path / "journal"
    entity = journal / "entities" / "anne_shakespeare"
    entity.mkdir(parents=True)
    (entity / "entity.json").write_text('{"id":"anne_shakespeare","type":"Person"}')
    assert install_faces(journal, tmp_path) == 0

    photos = tmp_path / "photos" / "faces"
    photos.mkdir(parents=True)
    image = photos / "fixture.jpg"
    Image.new("RGB", (256, 256), "gray").save(image, format="JPEG")
    (photos / "install.json").write_text(
        '{"by_entity":{"anne_shakespeare":"photos/faces/fixture.jpg"}}'
    )
    assert install_faces(journal, tmp_path) == 1
    photo = json.loads((entity / "faces_state.json").read_text())["photo"]
    assert bytes(photo["jpeg"]) == (entity / "photo.jpg").read_bytes() == image.read_bytes()
    assert photo["face"]["metadata"]["source_name"] == "anne_shakespeare"
    assert photo["face"]["metadata"]["activities"] == []
    assert len(photo["face"]["embedding"]) == photo["encoder"]["width"] == 128


def test_face_anchors_cite_real_activities_in_every_facet(tmp_path: Path) -> None:
    """A portrait cites each multi-person activity, and a solo facet still gets one."""
    from PIL import Image
    from william_journal_tools.lived_in import activity_coordinates, install_faces

    journal = tmp_path / "journal"
    for slug in ("anne_shakespeare", "richard_burbage", "william_shakespeare"):
        entity = journal / "entities" / slug
        entity.mkdir(parents=True)
        (entity / "entity.json").write_text(
            json.dumps({"id": slug, "type": "Person", "name": slug}),
            encoding="utf-8",
        )

    def write_activity(facet: str, day: str, activity_id: str, people: list[str]) -> None:
        directory = journal / "facets" / facet / "activities"
        directory.mkdir(parents=True, exist_ok=True)
        row = {
            "id": activity_id,
            "day": day,
            "facet": facet,
            "participation": [{"entity_id": slug, "role": "attendee"} for slug in people],
        }
        (directory / f"{day}.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    write_activity(
        "company", "20250103", "meeting_120000_60",
        ["anne_shakespeare", "richard_burbage", "william_shakespeare"],
    )
    write_activity("writing", "20250104", "note_090000_60", ["anne_shakespeare"])

    photos = tmp_path / "photos" / "faces"
    photos.mkdir(parents=True)
    image = photos / "anne.jpg"
    Image.new("RGB", (256, 320), "gray").save(image, format="JPEG")
    (photos / "install.json").write_text(
        '{"by_entity":{"anne_shakespeare":"photos/faces/anne.jpg"}}',
        encoding="utf-8",
    )
    assert install_faces(journal, tmp_path) == 1
    stored = json.loads(
        (journal / "entities" / "anne_shakespeare" / "faces_state.json").read_text()
    )["photo"]["face"]["metadata"]["activities"]
    assert stored == [
        '["company","20250103","meeting_120000_60"]',
        '["writing","20250104","note_090000_60"]',
    ]
    assert activity_coordinates(journal)["anne_shakespeare"] == stored
    for raw in stored:
        facet, day, activity_id = json.loads(raw)
        text = (journal / "facets" / facet / "activities" / f"{day}.jsonl").read_text()
        assert activity_id in text


def test_ensure_facet_entity_links_fills_only_gaps(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    backdrop.write_entities_and_facets(journal)
    kept = journal / "facets" / "stratford" / "entities" / "anne_shakespeare" / "entity.json"
    original = kept.read_bytes()
    missing_secondary = journal / "facets" / "company" / "entities" / "anne_shakespeare"
    if missing_secondary.exists():
        shutil.rmtree(missing_secondary)
    missing_primary = journal / "facets" / "company" / "entities" / "richard_burbage"
    if missing_primary.exists():
        shutil.rmtree(missing_primary)
    created = backdrop.ensure_facet_entity_links(journal)
    assert created >= 2
    assert (missing_secondary / "entity.json").is_file()
    assert not (missing_secondary / "observations.jsonl").exists()
    assert (missing_primary / "entity.json").is_file()
    assert (missing_primary / "observations.jsonl").is_file()
    assert kept.read_bytes() == original
    assert backdrop.ensure_facet_entity_links(journal) == 0


def test_committed_faces_cite_real_activities_and_facet_links() -> None:
    """The shipped journal anchors each portrait to activities an agent can open."""
    from PIL import Image
    from william_journal_tools.lived_in import activity_coordinates

    journal = BACKDROP_BUILD_DIR
    install = json.loads((PROJECT_DIR / "photos" / "faces" / "install.json").read_text())
    portraits = install["by_entity"]
    assert len(portraits) == 65
    for slug in ("giles_allen", "john_florio", "william_shakespeare"):
        assert slug in portraits
    faceless = (
        "the_lady_unnamed",
        "hired_men",
        "francis_langley",
        "robert_southwell",
        "thomas_heneage",
    )
    for slug in faceless:
        assert slug not in portraits
        assert not (journal / "entities" / slug / "photo.jpg").is_file()

    coordinates = activity_coordinates(journal)
    texts: dict[Path, str] = {}
    for slug in portraits:
        state_path = journal / "entities" / slug / "faces_state.json"
        photo = json.loads(state_path.read_text())["photo"]
        stored = photo["face"]["metadata"]["activities"]
        assert stored, slug
        assert stored == coordinates[slug]
        with Image.open(journal / "entities" / slug / "photo.jpg") as image:
            assert image.format == "JPEG" and image.width == 256
        seen_facets = set()
        for raw in stored:
            facet, day, activity_id = json.loads(raw)
            assert isinstance(facet, str) and isinstance(day, str) and isinstance(activity_id, str)
            seen_facets.add(facet)
            path = journal / "facets" / facet / "activities" / f"{day}.jsonl"
            if path not in texts:
                texts[path] = path.read_text(encoding="utf-8")
            assert f'"{activity_id}"' in texts[path]
            assert slug in texts[path]
        for facet in seen_facets:
            assert (journal / "facets" / facet / "entities" / slug / "entity.json").is_file()

    for ent in world_data.CANON_CAST:
        if ent.entity_type != "Person":
            continue
        for facet in ent.facets:
            link = journal / "facets" / facet / "entities" / ent.slug / "entity.json"
            assert link.is_file(), f"{ent.slug} missing {facet}"
    for slug in ("francis_langley", "robert_southwell", "thomas_heneage"):
        assert coordinates.get(slug, []) == []


def test_parse_fixture_day_and_week() -> None:
    day_spec = converter.parse_day_markdown(FIXTURES_DIR / "2025-03-15.md")
    assert day_spec.day_iso == "2025-03-15"
    assert day_spec.wakes == "ansell_house"
    assert day_spec.sleeps == "ansell_house"
    assert day_spec.day_type == "Boat day"
    assert len(day_spec.segments) == 4

    s027_meeting = day_spec.segments[0]
    assert s027_meeting.kind == "meeting"
    assert s027_meeting.segment_key == "114000_420"
    assert len(s027_meeting.transcript_lines) == 53
    assert s027_meeting.transcript_lines[0].speaker == "john_heminges"
    assert "A warrant has no weight" in s027_meeting.transcript_lines[0].text

    s027_photo = day_spec.segments[1]
    assert s027_photo.kind == "photo"
    assert "Twenty pounds in gold and silver" in s027_photo.photo_text

    week_spec = converter.parse_week_markdown(FIXTURES_DIR / "week.md")
    assert week_spec.sunday_iso == "2025-03-09"
    assert len(week_spec.memories) == 1
    assert len(week_spec.said) == 3
    assert len(week_spec.observations) == 2


def test_converter_fails_loudly_on_missing_creative_fields(tmp_path: Path) -> None:
    src = (FIXTURES_DIR / "2025-03-15.md").read_text(encoding="utf-8")

    # 1. Missing Pulse one sentence
    bad_pulse = src.replace("- one sentence:", "- omitted:")
    p1 = tmp_path / "2025-03-15.md"
    p1.write_text(bad_pulse, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="Pulse"):
        converter.parse_day_markdown(p1)

    # 2. Missing Sense summary
    bad_sense = src.replace("- summary:", "- missing_summary:", 1)
    p1.write_text(bad_sense, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="summary"):
        converter.parse_day_markdown(p1)

    # 3. Missing Activity story
    bad_story = src.replace("- story:", "- missing_story:", 1)
    p1.write_text(bad_story, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="story"):
        converter.parse_day_markdown(p1)

    # 4. Unknown speaker slug
    bad_speaker = src.replace("[00:00] john_heminges:", "[00:00] sir_francis_drake:", 1)
    p1.write_text(bad_speaker, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="unknown speaker slug"):
        converter.parse_day_markdown(p1)


def _stage_march_week_backdrop(dest: Path) -> None:
    backdrop.generate_backdrop(
        output_journal=dest,
        dayplan_md=PROJECT_DIR / "content" / "weeks" / "2025-03-09" / "dayplan.md",
        solstone_repo=SOLSTONE_REPO,
    )


def test_convert_fixture_and_contract_check(tmp_path: Path) -> None:
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)

    summary = converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    assert summary["days_converted"] == 1
    assert summary["segments_converted"] == 4
    assert summary["week_converted"] == "2025-03-09"

    # Verify config has no thinking provider or lane
    cfg = json.loads((scratch_journal / "config" / "journal.json").read_text(encoding="utf-8"))
    assert "thinking" not in cfg
    assert "providers" not in cfg
    assert "lanes" not in cfg

    # Verify S027 meeting files and sense projections
    seg_dir = scratch_journal / "chronicle" / "20250315" / "talk" / "114000_420"
    assert (seg_dir / "audio.jsonl").is_file()
    assert (seg_dir / "stream.json").is_file()
    talents_dir = seg_dir / "talents"
    for expected_talent_file in (
        "speaker_labels.json",
        "sense.json",
        "activity.md",
        "facets.json",
        "density.json",
        "sense.md",
        "speakers.json",
        "change.json",
        "topics.md",
        "documents.json",
    ):
        assert (talents_dir / expected_talent_file).is_file(), f"Missing {expected_talent_file}"

    # Verify photo segment files (a phone share, not a screen segment)
    photo_dir = scratch_journal / "chronicle" / "20250315" / "import.image" / "114800_0"
    assert (photo_dir / "original.jpg").is_file()
    assert (photo_dir / "image_meta.json").is_file()
    assert (photo_dir / "image_transcript.md").is_file()
    assert (photo_dir / "import_kind.json").is_file()
    assert not (photo_dir / "talents" / "screen.json").exists()
    assert not (scratch_journal / "chronicle" / "20250315" / "screenshots").exists()
    meta = json.loads((photo_dir / "image_meta.json").read_text(encoding="utf-8"))
    assert meta == {"schema": 1, "time_source": "capture", "utc_offset_seconds": 0}
    kind = json.loads((photo_dir / "import_kind.json").read_text(encoding="utf-8"))
    assert kind["kind"] == "photos"
    transcript = (photo_dir / "image_transcript.md").read_text(encoding="utf-8")
    assert "> [image description — model-derived]" in transcript
    assert "Twenty pounds in gold and silver" in transcript
    imported = json.loads(
        (scratch_journal / "imports" / "20250315_114800" / "imported.json").read_text(encoding="utf-8")
    )
    assert imported["schema"] == "solstone.import.publication.v2"
    assert imported["segments"][0]["segment"] == "114800_0"
    assert imported["segments"][0]["stream"] == "import.image"

    # Verify weekly reflection
    assert (scratch_journal / "reflections" / "weekly" / "20250309.json").is_file()
    assert (scratch_journal / "reflections" / "weekly" / "20250309.md").is_file()

    # Run `solstone journal contract check` against the converted scratch tree
    if SOLSTONE_BIN.is_file():
        res = subprocess.run(
            [
                str(SOLSTONE_BIN),
                "journal",
                "contract",
                "check",
                "--journal",
                str(scratch_journal),
                "--root",
                str(SOLSTONE_REPO),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"contract check failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
        assert "validated" in res.stdout


def test_said_refuses_a_speaker_other_than_william(tmp_path: Path) -> None:
    """The journal shows Said as "said by you", so a Said line in anyone else's voice is refused."""
    src = (FIXTURES_DIR / "week.md").read_text(encoding="utf-8")
    bad = src.replace(
        '- 2025-03-15 · 11:40 meeting · william_shakespeare: "Whitehall, the fifteenth of March, fifteen ninety-four."',
        '- 2025-03-15 · 11:40 meeting · james_burbage: "What\'s the date on it?"',
        1,
    )
    assert bad != src
    p = tmp_path / "week.md"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="'james_burbage' is not william_shakespeare"):
        converter.parse_week_markdown(p)


def test_superseded_march_merger_variants_are_refused_for_other_speakers_said() -> None:
    """The March week's two pre-acceptance merger drafts carry other people's lines in Said; the converter refuses both."""
    for variant in ("merged-grok", "merged-gemini"):
        week_md = PROJECT_DIR / "content" / "weeks" / "2025-03-09" / variant / "week.md"
        if not week_md.is_file():
            pytest.skip("the pre-acceptance merger drafts are workshop material and are not in this tree")
        with pytest.raises(converter.ContentFormatError, match="is not william_shakespeare"):
            converter.parse_week_markdown(week_md)


def _fat_jpeg(tag: bytes) -> bytes:
    """A valid JPEG larger than the 1x1 placeholder, so the converter treats it as real."""
    base = converter._make_minimal_jpeg("fat-jpeg-seed")
    payload = (tag + b"\x00" * 2400)[:2400]
    comment = b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload
    assert base.endswith(b"\xff\xd9")
    return base[:-2] + comment + b"\xff\xd9"


def test_reconvert_leaves_a_real_photo_intact(tmp_path: Path) -> None:
    """A second convert must not blank a photo that is already a real JPEG."""
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    photo = scratch_journal / "chronicle" / "20250315" / "import.image" / "114800_0" / "original.jpg"
    assert photo.is_file()
    real = _fat_jpeg(b"keep-this-photo")
    assert len(real) >= converter._REAL_PHOTO_MIN_BYTES
    photo.write_bytes(real)

    converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    assert photo.read_bytes() == real


def test_reconvert_leaves_real_audio_and_timings_intact(tmp_path: Path) -> None:
    """A second convert must preserve real audio.flac bytes and aligned audio.jsonl timings."""
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    talk_segs = sorted((scratch_journal / "chronicle" / "20250315" / "talk").glob("*"))
    assert talk_segs, "expected at least one talk segment in 2025-03-15 fixture"
    seg_dir = talk_segs[0]
    flac_path = seg_dir / "audio.flac"
    jsonl_path = seg_dir / "audio.jsonl"

    real_flac = b"fLaC" + b"\x00" * 2048
    flac_path.write_bytes(real_flac)

    lines = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert "raw" not in lines[0]
    lines[0]["duration"] = 42.5
    for idx, rec in enumerate(lines[1:]):
        rec["timing"] = {"start": round(idx * 2.5, 2), "end": round((idx + 1) * 2.5, 2)}
        rec["start"] = f"12:00:{idx * 2:02d}"
    jsonl_path.write_text(
        "".join(json.dumps(ln, sort_keys=True) + "\n" for ln in lines),
        encoding="utf-8",
    )

    converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    assert flac_path.is_file()
    assert flac_path.read_bytes() == real_flac
    after = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert after[0]["raw"] == "audio.flac"
    assert after[0]["duration"] == 42.5
    assert after[1]["timing"] == {"start": 0.0, "end": 2.5}
    assert after[1]["start"] == "12:00:00"


def test_reconvert_adopts_a_legacy_screenshot_jpeg(tmp_path: Path) -> None:
    """Bytes installed as a screen segment become the imported photo, unchanged."""
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    legacy = (
        scratch_journal
        / "chronicle"
        / "20250315"
        / "screenshots"
        / "114800_60"
        / "screenshot_screen.jpg"
    )
    legacy.parent.mkdir(parents=True)
    real = _fat_jpeg(b"legacy-screenshot")
    legacy.write_bytes(real)

    converter.convert_content_to_journal(
        content_dir=FIXTURES_DIR,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    photo = scratch_journal / "chronicle" / "20250315" / "import.image" / "114800_0" / "original.jpg"
    assert photo.read_bytes() == real
    assert not legacy.exists()
    assert not (scratch_journal / "streams" / "screenshots.json").exists()
    stream = json.loads((scratch_journal / "streams" / "import.image.json").read_text(encoding="utf-8"))
    assert stream["name"] == "import.image"
    assert "source" not in stream


def test_placeholder_photo_is_replaced_from_the_install_manifest(tmp_path: Path) -> None:
    """A placeholder is replaced from the year manifest; a real file is not."""
    day = converter.parse_day_markdown(FIXTURES_DIR / "2025-03-15.md")
    photo_seg = next(seg for seg in day.segments if seg.kind == "photo")
    real = _fat_jpeg(b"from-manifest")
    source = tmp_path / "shot.jpg"
    source.write_bytes(real)
    manifest = tmp_path / "install.json"
    manifest.write_text(
        json.dumps({"by_segment": {f"{photo_seg.day_iso}/{photo_seg.segment_key}": str(source)}}),
        encoding="utf-8",
    )
    dest = tmp_path / "original.jpg"
    seed = f"{photo_seg.day_iso}:{photo_seg.segment_key}:{photo_seg.heading_title}"
    dest.write_bytes(converter._make_minimal_jpeg(seed))

    assert converter.photo_jpeg_bytes(photo_seg, dest, manifest_path=manifest) == real

    dest.write_bytes(real)
    other = tmp_path / "other.jpg"
    other.write_bytes(_fat_jpeg(b"should-not-replace"))
    manifest.write_text(
        json.dumps({"by_segment": {f"{photo_seg.day_iso}/{photo_seg.segment_key}": str(other)}}),
        encoding="utf-8",
    )
    assert converter.photo_jpeg_bytes(photo_seg, dest, manifest_path=manifest) == real


def test_desk_page_is_installed_and_preserved_on_reconvert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = converter.parse_day_markdown(FIXTURES_DIR / "2025-03-15.md")
    frame = next(seg for seg in day.segments if seg.kind == "frame")
    manifest = tmp_path / "install.json"
    image = tmp_path / "page.jpg"
    jpeg = _fat_jpeg(b"page from manifest")
    image.write_bytes(jpeg)
    monkeypatch.setattr(converter, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(converter, "PAGE_INSTALL_MANIFEST", manifest)

    journal = tmp_path / "journal"
    segment = journal / "chronicle" / day.day_key / frame.stream_name / frame.segment_key
    jpeg_path = segment / converter.PAGE_JPEG

    def convert() -> list[str]:
        converter.convert_content_to_journal(FIXTURES_DIR, journal, SOLSTONE_REPO)
        extract = jpeg_path.with_suffix(".jsonl") if jpeg_path.exists() else segment / "screen.jsonl"
        assert len(list(segment.glob("*screen.jsonl"))) == 1
        rows = [json.loads(line) for line in extract.read_text().splitlines()]
        return [row["raw"] for row in rows if "raw" in row]

    assert convert() == ["screen.mp4"]
    assert not jpeg_path.exists()
    manifest.write_text(json.dumps({"by_segment": {f"{frame.day_iso}/{frame.segment_key}": image.name}}))
    assert convert() == [jpeg_path.name, jpeg_path.name]
    assert jpeg_path.read_bytes() == jpeg
    manifest.unlink()
    assert convert() == [jpeg_path.name, jpeg_path.name]
    assert jpeg_path.read_bytes() == jpeg


def test_heart_rate_follows_sleep_travel_and_performance() -> None:
    rows = {row.date_iso: row for row in backdrop.load_year_dayplan_rows()}
    for day, night, seated, active in (
        ("2025-08-10", (3, 4), (10, 11), (16, 17)),
        ("2025-10-22", (2, 3), (12, 13), (14, 16)),
    ):
        plan = rows[day]
        result = backdrop.build_body_rows_for_day(
            day, world_data.resolve_day_type_key(plan.day_type_label, day),
            plan.explicit_steps, stops=plan.stops,
        )
        samples = [
            (datetime.fromisoformat(row["at"]).astimezone(backdrop.LONDON_TZ), int(row["value"]))
            for row in result if row["label"] == "heart rate"
        ]
        assert len(samples) >= 170
        assert len({at.timestamp() for at, _ in samples}) == len(samples)
        stored_first = next(row["at"] for row in result if row["label"] == "heart rate")
        assert stored_first == f"{day}T00:00:00+01:00"
        means = []
        for start, end in (night, seated, active):
            rates = [rate for at, rate in samples if start <= at.hour < end]
            means.append(sum(rates) / len(rates))
        assert means[0] < means[1] < means[2]


def test_convey_read_back_fixture(tmp_path: Path) -> None:
    """Serve the converted fixture in Convey with no thinking provider and read back all 7 surfaces."""
    from william_journal_tools.read_back import run_read_back

    fixture_backdrop = tmp_path / "fixture_backdrop"
    _stage_march_week_backdrop(fixture_backdrop)

    report = run_read_back(
        content_dir=FIXTURES_DIR,
        backdrop_dir=fixture_backdrop,
        solstone_root=SOLSTONE_REPO,
        solstone_bin=SOLSTONE_BIN if SOLSTONE_BIN.exists() else None,
    )
    assert report["status"] == "ok"
    # Measured 2026-11-19 on this fixture: 38. The one photo no longer writes
    # talents/screen.json and talents/screen_text.md. The prior floor was 40.
    assert report["talents_files_verified_unchanged"] >= 38
    assert report["william_speaker_labels_verified"] >= 1
    assert report["search_hits_twenty_pound"] >= 1
    assert report["search_hits_whitehall"] >= 1

def test_year_backdrop_invariants(tmp_path: Path) -> None:
    """Verify the year's backdrop: 365 body days, every placed day has a location track, no location where the day plan has a gap, and no fix crosses the river between 12 Jun and 18 Jul (§ 9.3)."""
    from william_journal_tools.read_back import verify_year_backdrop_invariants

    check = verify_year_backdrop_invariants(BACKDROP_BUILD_DIR)
    assert check["body_days_verified"] == 365
    assert check["placed_location_days_verified"] == 365
    assert check["gap_days_verified_empty"] == 0
    assert check["river_ban_fixes_checked"] > 0
    assert check["river_ban_violations"] == 0

    # Also verify that if a day plan has a gap (`stops == []`), write_body_and_location_from_dayplan emits body rows but no location files
    gap_row = backdrop.DayPlanRow(
        date_iso="2025-01-01",
        day_type_label="Writing day at the lodging",
        explicit_steps=3000,
        stops=backdrop.parse_places_column("gap"),
        raw_places="gap",
        sources="synthetic gap test",
    )
    assert gap_row.stops == []
    reg = contracts.ContractRegistry(solstone_repo=SOLSTONE_REPO)
    gap_journal = tmp_path / "gap_journal"
    stats = backdrop.write_body_and_location_from_dayplan(gap_journal, [gap_row], reg)
    assert stats["days"] == 1
    assert stats["placed_days"] == 0
    assert stats["gap_days"] == 1
    assert (gap_journal / "chronicle" / "20250101" / "import.apple_health" / "060000_300" / "body.jsonl").is_file()
    assert not (gap_journal / "chronicle" / "20250101" / "phone").exists()


def test_cross_midnight_carry() -> None:
    """Verify cross-midnight entry carry across 24:00 into the next day's dayplan and location track."""
    # 1. Unit checks on _extract_cross_midnight_carry and _apply_overnight_carry_to_next_day
    assert (
        dayplan._extract_cross_midnight_carry(
            {
                "id": "S001",
                "date": "2025-03-10",
                "time": "09:00–17:00",
                "place_slug": "the_theatre",
                "title": "Rehearsal",
                "body": "",
            }
        )
        is None
    )

    carry_s112b = dayplan._extract_cross_midnight_carry(
        {
            "id": "S112b",
            "date": "2025-12-09",
            "time": "23:00–01:10",
            "place_slug": "ansell_house",
            "title": "The cold walk home",
            "body": "Body: steps 16,900 for the day; heart 96 on the walk; bed 01:20; slept 5 h 05.",
        }
    )
    assert carry_s112b == {
        "id": "S112b",
        "date": "2025-12-09",
        "place_slug": "ansell_house",
        "start_hm": "23:00",
        "end_hm": "01:10",
        "bed_hm": "01:20",
        "is_walk_home": True,
    }
    applied_dec10 = dayplan._apply_overnight_carry_to_next_day(
        "`ansell_house` to 13:40 · `the_theatre` 14:00–16:30 (cal-0746) · `ansell_house` from 16:50",
        "ansell_house",
        carry_s112b,
    )
    assert applied_dec10.startswith("`ansell_house` from 01:10 (S112b, bed 01:20) to 13:40")

    carry_s115b = dayplan._extract_cross_midnight_carry(
        {
            "id": "S115b",
            "date": "2025-12-27",
            "time": "21:00–00:20",
            "place_slug": "richmond_palace",
            "title": "St John's night: the lovers; a button lost",
            "body": "",
        }
    )
    assert carry_s115b is not None and carry_s115b["end_hm"] == "00:20"
    applied_dec28 = dayplan._apply_overnight_carry_to_next_day(
        "`the_feathers_richmond` to 20:50 (cal-0786 at 09:00–11:00) · `richmond_palace` 21:00–23:45 (S115c, cal-0787)",
        "the_feathers_richmond",
        carry_s115b,
    )
    assert applied_dec28.startswith(
        "`richmond_palace` to 00:20 (S115b) · `the_feathers_richmond` from 00:25 (S115b, bed 00:30) to 20:50"
    )

    # 2. Full-year dayplans and parse_places_column on the 5 cross-midnight pairs
    data = json.loads((PROJECT_DIR / "content" / "dayplans" / "2025.json").read_text(encoding="utf-8"))
    plans = {row["date"]: row for row in data["days"]}
    assert "(W042 at 21:30–01:10)" in plans["2025-05-17"]["places_in_order"]
    assert "`ansell_house` to 08:58 (W042 to 01:10, bed 01:10)" in plans["2025-05-18"]["places_in_order"]
    assert "(W067 at 22:00–02:30)" in plans["2025-08-09"]["places_in_order"]
    assert "`henley_street` to 09:48 (W067 to 02:30, bed 02:30)" in plans["2025-08-10"]["places_in_order"]
    assert "(W092 at 20:00–00:10)" in plans["2025-11-08"]["places_in_order"]
    assert "`ansell_house` to 08:58 (W092 to 00:10, bed 00:30)" in plans["2025-11-09"]["places_in_order"]
    assert "past midnight (S112b" in plans["2025-12-09"]["places_in_order"]
    assert "`ansell_house` from 01:10 (S112b, bed 01:20) to 13:40" in plans["2025-12-10"]["places_in_order"]
    assert "`richmond_palace` from 21:00 past midnight (S115b, cal-0785)" in plans["2025-12-27"]["places_in_order"]
    assert (
        "`richmond_palace` to 00:20 (S115b) · `the_feathers_richmond` from 00:25 (S115b, bed 00:30) to 20:50"
        in plans["2025-12-28"]["places_in_order"]
    )

    stops_dec09 = backdrop.parse_places_column(plans["2025-12-09"]["places_in_order"])
    assert any(s.place_slug == "canon_row" and s.end_time.strftime("%H:%M") == "23:00" for s in stops_dec09)
    assert stops_dec09[-2].place_slug == "somerset_house" and stops_dec09[-2].start_time.strftime("%H:%M") == "23:45"

    stops_dec10 = backdrop.parse_places_column(plans["2025-12-10"]["places_in_order"])
    assert (
        stops_dec10[0].place_slug == "ansell_house"
        and stops_dec10[0].start_time.strftime("%H:%M") == "01:10"
        and stops_dec10[0].end_time.strftime("%H:%M") == "13:40"
    )

    stops_dec27 = backdrop.parse_places_column(plans["2025-12-27"]["places_in_order"])
    assert (
        stops_dec27[-1].place_slug == "richmond_palace"
        and stops_dec27[-1].start_time.strftime("%H:%M") == "21:00"
        and stops_dec27[-1].end_time.strftime("%H:%M") == "23:55"
    )

    stops_dec28 = backdrop.parse_places_column(plans["2025-12-28"]["places_in_order"])
    assert (
        stops_dec28[0].place_slug == "richmond_palace"
        and stops_dec28[0].start_time.strftime("%H:%M") == "00:00"
        and stops_dec28[0].end_time.strftime("%H:%M") == "00:20"
    )
    assert (
        stops_dec28[1].place_slug == "the_feathers_richmond"
        and stops_dec28[1].start_time.strftime("%H:%M") == "00:25"
        and stops_dec28[1].end_time.strftime("%H:%M") == "20:50"
    )


def test_sound_line_dropped_and_walk_on_kept(tmp_path: Path) -> None:
    """Verify pure sound lines (`[MM:SS] (...)`) are dropped from stored transcripts while walk-on speech (`[MM:SS] (the clerk): words`) is kept, and a sound-only segment keeps its lines."""
    src = (FIXTURES_DIR / "2025-03-15.md").read_text(encoding="utf-8")
    modified = src.replace(
        "[00:00] john_heminges: Set it down there.",
        "[00:00] (the seal breaks in the yard)\n"
        "[00:02] (the clerk): Count it twice, master.\n"
        "[00:04] john_heminges: Set it down there.",
        1,
    )
    assert modified != src
    content_dir = tmp_path / "content"
    content_dir.mkdir(parents=True, exist_ok=True)
    (content_dir / "2025-03-15.md").write_text(modified, encoding="utf-8")
    shutil.copy2(FIXTURES_DIR / "week.md", content_dir / "week.md")

    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    converter.convert_content_to_journal(
        content_dir=content_dir,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )

    seg_dir = scratch_journal / "chronicle" / "20250315" / "talk" / "114000_420"
    audio_rows = [
        json.loads(ln)
        for ln in (seg_dir / "audio.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    body_rows = audio_rows[1:]
    texts = [r["text"] for r in body_rows]
    speakers = [r.get("speaker") for r in body_rows]

    # Pure sound line is dropped from audio.jsonl
    assert "(the seal breaks in the yard)" not in texts
    assert all(not (t.startswith("(") and t.endswith(")")) for t in texts)

    # Walk-on speech line is stored in audio.jsonl with its parenthesized speaker
    assert body_rows[0]["speaker"] == "(the clerk)"
    assert body_rows[0]["text"] == "Count it twice, master."
    assert body_rows[0]["sentence_id"] == 1
    assert body_rows[1]["speaker"] == "john_heminges"
    assert body_rows[1]["sentence_id"] == 2

    # Walk-on is not added to speaker_labels.json
    label_rows = json.loads((seg_dir / "talents" / "speaker_labels.json").read_text(encoding="utf-8"))["labels"]
    label_speakers = {r["speaker"] for r in label_rows}
    assert "(the clerk)" not in label_speakers
    assert any(r["sentence_id"] == 2 and r["speaker"] == "john_heminges" for r in label_rows)


def _observation_lines(journal: Path, keep) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for obs_file in sorted((journal / "facets").glob("*/entities/*/observations.jsonl")):
        lines = [ln for ln in obs_file.read_text(encoding="utf-8").splitlines() if ln.strip() and keep(json.loads(ln))]
        if lines:
            out[str(obs_file.relative_to(journal))] = lines
    return out


def test_year_edge_week_keys_to_29_dec_and_keeps_5_jan_observations(tmp_path: Path) -> None:
    """The 1 Jan week (`# Week of Wed 1 Jan 2025`) is keyed to Sun 29 Dec 2024, creates no 2024 day, and leaves the 5 Jan week's observations and the backdrop baselines untouched."""
    scratch = tmp_path / "journal"
    for sub in ("facets", "entities"):
        shutil.copytree(BACKDROP_BUILD_DIR / sub, scratch / sub)
    jan5_days = {f"202501{d:02d}" for d in range(5, 12)}
    is_jan5 = lambda o: o.get("source_day") in jan5_days  # noqa: E731
    is_baseline = lambda o: o.get("source_day") == "20250101" and "id" in o  # noqa: E731
    jan5_before = _observation_lines(scratch, is_jan5)
    baseline_before = _observation_lines(scratch, is_baseline)
    assert jan5_before and baseline_before

    summary = converter.convert_content_to_journal(
        content_dir=PROJECT_DIR / "content" / "weeks" / "2025-01-01" / "merged",
        journal_dir=scratch,
        solstone_repo=SOLSTONE_REPO,
    )

    assert summary["week_converted"] == "2024-12-29"
    assert summary["days_converted"] == 4
    weekly = json.loads((scratch / "reflections" / "weekly" / "20241229.json").read_text(encoding="utf-8"))
    assert weekly["week"] == {"start": "20241229", "end": "20250104"}
    assert [d["state"] for d in weekly["days"][:3]] == ["nothing_shared"] * 3
    assert not (scratch / "reflections" / "weekly" / "20250101.json").exists()
    assert not list((scratch / "chronicle").glob("2024*"))
    assert _observation_lines(scratch, is_jan5) == jan5_before
    assert _observation_lines(scratch, is_baseline) == baseline_before
    own = _observation_lines(scratch, lambda o: o.get("source_day", "") in {"20250101", "20250102", "20250103", "20250104"} and "id" not in o)
    assert own, "the 1 Jan week's own observations were written"


def test_cancelled_calendar_events_are_stored_struck(tmp_path: Path) -> None:
    """Every cancelled event keeps its `added` note and gains a `removed` note at its `modified` time, so the journal no longer lists it; confirmed events get one `added` note."""
    from datetime import datetime

    scratch = tmp_path / "journal"
    scratch.mkdir()
    calendar_json = PROJECT_DIR / "calendar" / "merged" / "calendar.json"
    summary = backdrop.write_calendar_backdrop(
        journal_root=scratch,
        calendar_json_path=calendar_json,
        registry=contracts.ContractRegistry(solstone_repo=SOLSTONE_REPO),
    )
    events = json.loads(calendar_json.read_text(encoding="utf-8"))["events"]
    cancelled = {e["id"]: e for e in events if e.get("status") == "cancelled"}
    assert set(cancelled) == {"cal-0045", "cal-0224", "cal-0407", "cal-0779"}
    assert summary["events"] == len(events) + len(cancelled)

    notes: dict[str, list[tuple[Path, dict]]] = {}
    for f in (scratch / "chronicle").glob("*/calendar/*/calendar_*.jsonl"):
        rec = json.loads(f.read_text(encoding="utf-8"))
        notes.setdefault(rec["event"], []).append((f, rec))

    for ev in events:
        changes = sorted(rec["change"] for _, rec in notes[ev["id"]])
        if ev["id"] not in cancelled:
            assert changes == ["added"], ev["id"]
            continue
        assert changes == ["added", "removed"], ev["id"]
        (path, removed), = [(f, r) for f, r in notes[ev["id"]] if r["change"] == "removed"]
        modified = datetime.fromisoformat(ev["modified"]).replace(tzinfo=backdrop.LONDON_TZ)
        assert datetime.fromisoformat(removed["changed_at"]) == modified
        assert path.parts[-4] == modified.strftime("%Y%m%d")
        assert removed["title"] == ev["title"] and removed["start"] is None
        added = next(r for _, r in notes[ev["id"]] if r["change"] == "added")
        # The removal is the latest note, so the journal stops listing the event.
        assert datetime.fromisoformat(removed["changed_at"]) > datetime.fromisoformat(added["changed_at"])


def test_committed_tree_checkout_mtime_and_read_back() -> None:
    """Validate a fresh copy of the committed build/journal tree with simulated checkout mtimes and no re-conversion."""
    from william_journal_tools.read_back import run_read_back

    cal_files = list((BACKDROP_BUILD_DIR / "chronicle").rglob("calendar_*.jsonl"))
    assert len(cal_files) == 799

    receipt_files = sorted((BACKDROP_BUILD_DIR / "chronicle").glob("*/health/*_segment.jsonl"))
    assert len(receipt_files) == 365

    report = run_read_back(
        content_dir=None,
        committed_journal=BACKDROP_BUILD_DIR,
        solstone_root=SOLSTONE_REPO,
        solstone_bin=SOLSTONE_BIN if SOLSTONE_BIN.exists() else None,
    )
    assert report["status"] == "ok"
    assert report["conversion"]["mode"] == "committed_tree_no_reconversion"
    assert report["conversion"]["stamp"]["days_stamped"] == 365
    assert report["home_weeks_verified"] == [
        "20241229",
        "20250105",
        "20250112",
        "20250119",
        "20250126",
        "20250202",
        "20250209",
        "20250216",
        "20250223",
        "20250302",
        "20250309",
        "20250316",
        "20250323",
        "20250330",
        "20250406",
        "20250413",
        "20250420",
        "20250427",
        "20250504",
        "20250511",
        "20250518",
        "20250525",
        "20250601",
        "20250608",
        "20250615",
        "20250622",
        "20250629",
        "20250706",
        "20250713",
        "20250720",
        "20250727",
        "20250803",
        "20250810",
        "20250817",
        "20250824",
        "20250831",
        "20250907",
        "20250914",
        "20250921",
        "20250928",
        "20251005",
        "20251012",
        "20251019",
        "20251026",
        "20251102",
        "20251109",
        "20251116",
        "20251123",
        "20251130",
        "20251207",
        "20251214",
        "20251221",
        "20251228",
    ]
    assert report["named_places_verified"] == 31
    assert report["year_backdrop_check"]["body_days_verified"] == 365
    assert report["year_backdrop_check"]["placed_location_days_verified"] == 365
    assert report["year_backdrop_check"]["river_ban_violations"] == 0
    # Measured 2026-11-25 by read_back.py on the full-year tree after the
    # desk-frame pass, with imports.py and lived_in.py reinstalled.
    # talents files on disk: 20739, and the report's unchanged count matched.
    assert report["talents_files_verified_unchanged"] == 20739
    assert report["william_speaker_labels_verified"] == 796
    assert report["search_hits_twenty_pound"] >= 1
    assert report["search_hits_whitehall"] >= 1
    cov = report["index_coverage"]
    assert cov["import.text"] == {"stored": 10, "indexed": 10}
    assert cov["import.document"] == {"stored": 3, "indexed": 3}
    assert cov["import.evernote"] == {"stored": 2, "indexed": 2}
    # 183 year photos + 54 desk frames that are now photos + 3 import
    # screenshots = 240. Measured 2026-11-25, stored and indexed.
    assert cov["import.image"] == {"stored": 240, "indexed": 240}


# --- Continuing an activity (FORMAT.md, "continues:") -------------------------

_CONTINUATION_TEMPLATE = """## {hhmm} · {minutes} min · meeting · {title}

- place: burbage_house_holywell
- facet: company
- kind: meeting
- content type: social
- density: {density}
- people: {people}
- entries: none
- calendar: none
- continues: {continues}

### Transcript

[00:00] richard_burbage: The Bull, then, and the Queen's health.
[00:20] william_shakespeare: One cup.

### Sense

- summary: You stayed at the table while the coin went into purses.
- topics: the Bull, the share
- quotes: richard_burbage: The Bull, then, and the Queen's health.; william_shakespeare: One cup.
- also mentioned: {also}

"""


def _continuing_fixture(tmp_path: Path, continuations: list[dict[str, str]]) -> Path:
    """The fixture day with continuation segments inserted after the 11:40 meeting, in the order given."""
    src = (FIXTURES_DIR / "2025-03-15.md").read_text(encoding="utf-8")
    blocks = "".join(_CONTINUATION_TEMPLATE.format(**c) for c in continuations)
    anchor = "## 11:48 · 1 min · photo ·"
    assert anchor in src
    content_dir = tmp_path / "content"
    content_dir.mkdir(parents=True, exist_ok=True)
    (content_dir / "2025-03-15.md").write_text(src.replace(anchor, blocks + anchor, 1), encoding="utf-8")
    shutil.copy2(FIXTURES_DIR / "week.md", content_dir / "week.md")
    return content_dir


_TWO_CONTINUATIONS = [
    # Written out of time order on purpose: `segments` must still come out in time order.
    {
        "hhmm": "12:05",
        "minutes": "10",
        "title": "The share carried to the door",
        "density": "low_change",
        "people": "william_shakespeare (attendee), richard_burbage (attendee), will_sly (attendee), edith_kettlewood (mentioned)",
        "continues": "11:40",
        "also": "none",
    },
    {
        "hhmm": "11:52",
        "minutes": "8",
        "title": "The purses filled",
        "density": "active",
        "people": "william_shakespeare (attendee), richard_burbage (attendee), john_heminges (attendee)",
        "continues": "11:40",
        "also": "none",
    },
]


def _activity_time_range(segments: list[str]) -> str:
    """`activity_time_range` in solstone-core-format/src/content/activities.rs: first entry's start to last entry's end."""
    first, last = segments[0], segments[-1]
    start_h, start_m = int(first[0:2]), int(first[2:4])
    end_sec = int(last[0:2]) * 3600 + int(last[2:4]) * 60 + int(last[4:6]) + int(last.split("_")[1])
    end_sec = min(end_sec, 23 * 3600 + 59 * 60 + 59)
    return f"{start_h:02}:{start_m:02}-{end_sec // 3600:02}:{(end_sec % 3600) // 60:02}"


def _converted_company_activities(tmp_path: Path, continuations: list[dict[str, str]]) -> tuple[Path, list[dict]]:
    content_dir = _continuing_fixture(tmp_path, continuations)
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    converter.convert_content_to_journal(
        content_dir=content_dir,
        journal_dir=scratch_journal,
        solstone_repo=SOLSTONE_REPO,
    )
    act_file = scratch_journal / "facets" / "company" / "activities" / "20250315.jsonl"
    rows = [json.loads(ln) for ln in act_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return scratch_journal, rows


def test_continuation_joins_its_heads_activity_in_time_order(tmp_path: Path) -> None:
    journal, rows = _converted_company_activities(tmp_path, _TWO_CONTINUATIONS)
    meeting_rows = [r for r in rows if r["stream"] == "talk"]
    assert [r["id"] for r in meeting_rows] == ["meeting_114000_420"], "a continuation gets no activity of its own"
    act = meeting_rows[0]
    assert act["segments"] == ["114000_420", "115200_480", "120500_600"]
    assert act["title"] == "Divided the Queen's twenty pounds into eight parts at Holywell"
    assert act["activity"] == "meeting", "the head's content type governs, not the continuation's 'social'"
    assert act["level_avg"] == 0.5, "the last segment (low_change) sets the level, as the product's state machine does"
    # Each continuation is still its own segment in the stream, with its own sense.
    for key in act["segments"][1:]:
        seg_dir = journal / "chronicle" / "20250315" / "talk" / key
        assert (seg_dir / "stream.json").is_file()
        sense = json.loads((seg_dir / "talents" / "sense.json").read_text(encoding="utf-8"))
        assert sense["content_type"] == "social"
        assert sense["facets"][0]["activity"] == act["title"]
        assert [q["speaker"] for q in sense["quotes"]] == ["richard_burbage", "william_shakespeare"]


def test_continuation_span_runs_from_head_start_to_last_end(tmp_path: Path) -> None:
    _, rows = _converted_company_activities(tmp_path, _TWO_CONTINUATIONS)
    act = next(r for r in rows if r["id"] == "meeting_114000_420")
    assert _activity_time_range(act["segments"]) == "11:40-12:15"
    end_ms = converter.to_epoch_ms("2025-03-15T12:15:00+00:00")
    assert act["created_at"] == end_ms and act["updated_at"] == end_ms


def test_active_entities_union_sense_names_across_continuations(tmp_path: Path) -> None:
    """The stored field is every linked sense name, including a work no participation row names."""
    later = dict(_TWO_CONTINUATIONS[0], also="Romeo and Juliet (Project)")
    journal, rows = _converted_company_activities(tmp_path, [later, _TWO_CONTINUATIONS[1]])
    act = next(r for r in rows if r["id"] == "meeting_114000_420")
    expected: list[str] = []
    seen: set[str] = set()
    for index, key in enumerate(act["segments"]):
        sense = json.loads(
            (journal / "chronicle" / "20250315" / "talk" / key / "talents" / "sense.json").read_text(
                encoding="utf-8"
            )
        )
        names = [ent["name"] for ent in sense["entities"] if isinstance(ent.get("name"), str)]
        if index == 0:
            expected.extend(names)
            seen = {name.strip().lower() for name in names}
        else:
            for name in names:
                folded = name.strip().lower()
                if folded not in seen:
                    seen.add(folded)
                    expected.append(name)
    assert act["active_entities"] == expected
    assert "Romeo and Juliet" in act["active_entities"]
    participation_names = {item["name"] for item in act["participation"]}
    assert "Romeo and Juliet" not in participation_names
    assert act["active_entities"].count("John Heminges") == 1


def test_continuation_people_join_the_head_activity(tmp_path: Path) -> None:
    _, rows = _converted_company_activities(tmp_path, _TWO_CONTINUATIONS)
    act = next(r for r in rows if r["id"] == "meeting_114000_420")
    by_slug = {p["entity_id"]: p for p in act["participation"]}
    # The head's authored entries stay as written.
    assert by_slug["john_heminges"]["context"].startswith("Counted the twenty pounds")
    assert by_slug["richard_burbage"]["context"].startswith("Complained of the passage wait")
    # People only a continuation names join, with the converter's generic context.
    assert by_slug["will_sly"]["role"] == "attendee"
    assert by_slug["will_sly"]["context"] == "attendee in The share carried to the door"
    assert by_slug["edith_kettlewood"]["role"] == "mentioned"
    assert len(act["participation"]) == len(by_slug), "nobody is listed twice"


def test_continuation_with_no_matching_head_is_refused(tmp_path: Path) -> None:
    for continues in ("11:41", "11:48"):  # no segment at 11:41; 11:48 is a photo, not a meeting
        bad = [dict(_TWO_CONTINUATIONS[1], continues=continues)]
        content_dir = _continuing_fixture(tmp_path / continues.replace(":", ""), bad)
        with pytest.raises(converter.ContentFormatError, match=f"continues: {continues} names no earlier meeting"):
            converter.parse_day_markdown(content_dir / "2025-03-15.md")


def test_continuation_with_its_own_activity_is_refused(tmp_path: Path) -> None:
    content_dir = _continuing_fixture(tmp_path, [_TWO_CONTINUATIONS[1]])
    day = content_dir / "2025-03-15.md"
    text = day.read_text(encoding="utf-8").replace(
        "- also mentioned: none\n\n## 11:48",
        "- also mentioned: none\n\n### Activity\n\n- title: Filled the purses\n- story: You filled them.\n\n## 11:48",
        1,
    )
    day.write_text(text, encoding="utf-8")
    with pytest.raises(converter.ContentFormatError, match="a continuation segment has no '### Activity'"):
        converter.parse_day_markdown(day)


def test_said_line_with_no_matching_head_raises(tmp_path: Path) -> None:
    """A Said line that names no activity head fails loudly; it never falls back to the day's first activity."""
    content_dir = _continuing_fixture(tmp_path, [_TWO_CONTINUATIONS[1]])
    week = content_dir / "week.md"
    src = week.read_text(encoding="utf-8")
    # 11:52 is a real meeting segment, but a continuation: it opens no activity.
    bad = src.replace(
        '- 2025-03-15 · 11:40 meeting · william_shakespeare: "Whitehall, the fifteenth of March, fifteen ninety-four."',
        '- 2025-03-15 · 11:52 meeting · william_shakespeare: "One cup."',
        1,
    )
    assert bad != src
    week.write_text(bad, encoding="utf-8")
    scratch_journal = tmp_path / "journal"
    _stage_march_week_backdrop(scratch_journal)
    with pytest.raises(converter.ContentFormatError, match="2025-03-15 11:52 meeting, but no activity opens at that time"):
        converter.convert_content_to_journal(
            content_dir=content_dir,
            journal_dir=scratch_journal,
            solstone_repo=SOLSTONE_REPO,
        )


def test_inline_quotes_split_into_one_quote_per_speaker() -> None:
    assert converter._split_inline_quotes(
        "margery_pell: Two hundred, if I am to put one figure on it.; richard_cowley: Then go; see.; william_shakespeare: No."
    ) == [
        "margery_pell: Two hundred, if I am to put one figure on it.",
        "richard_cowley: Then go; see.",
        "william_shakespeare: No.",
    ]


def test_contextual_imports_manifest_and_install_idempotent(tmp_path: Path) -> None:
    """Installing content/imports/ validates all 18 items, keeps 2025 import records clean, and is idempotent."""
    import hashlib
    from PIL import Image
    from william_journal_tools.imports import DEFAULT_IMPORTS_DIR, install_imports

    manifest = json.loads((DEFAULT_IMPORTS_DIR / "manifest.json").read_text(encoding="utf-8"))
    items = manifest["items"]
    assert len(items) == 18

    # Verify all 3 screenshot PNGs carry gnome-screenshot Software tag so Solstone triages screen_text
    screenshots = [item for item in items if item["stream"] == "import.image"]
    assert len(screenshots) == 3
    for sc in screenshots:
        with Image.open(DEFAULT_IMPORTS_DIR / "files" / sc["source_file"]) as im:
            assert im.format == "PNG"
            assert im.size == (1200, 896)
            assert im.info.get("Software") == "gnome-screenshot"

    journal = tmp_path / "journal"
    (journal / "chronicle").mkdir(parents=True)
    summary1 = install_imports(journal, imports_dir=DEFAULT_IMPORTS_DIR, solstone_repo=SOLSTONE_REPO)
    assert summary1["installed"] == 18
    assert summary1["by_stream"] == {
        "import.document": 3,
        "import.evernote": 2,
        "import.image": 3,
        "import.text": 10,
    }

    # Check clean relative paths and 2025 timestamps in all imports/<id>/manifest.json
    for mf in sorted((journal / "imports").glob("*/manifest.json")):
        data = json.loads(mf.read_text(encoding="utf-8"))
        assert data["imported_at"].startswith("2025-"), mf
        for rel in data["files_created"]:
            assert not rel.startswith("/"), (mf, rel)
            assert (journal / rel).is_file(), (mf, rel)

    def _snap(root: Path) -> dict[str, str]:
        return {
            p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    before = _snap(journal)
    summary2 = install_imports(journal, imports_dir=DEFAULT_IMPORTS_DIR, solstone_repo=SOLSTONE_REPO)
    assert summary2["installed"] == 18
    assert _snap(journal) == before


_CARRIED_HEADINGS = {
    ("2025-02-07", "02:10", "memo", "2025-02-08"),
    ("2025-05-17", "01:00", "memo", "2025-05-18"),
    ("2025-08-09", "00:35", "note", "2025-08-10"),
    ("2025-08-09", "01:05", "meeting", "2025-08-10"),
    ("2025-08-09", "01:40", "frame", "2025-08-10"),
    ("2025-08-09", "02:10", "memo", "2025-08-10"),
    ("2025-08-09", "02:22", "frame", "2025-08-10"),
    ("2025-11-08", "00:00", "memo", "2025-11-09"),
}


def _year_plans() -> dict:
    return {row.date_iso: row for row in backdrop.load_year_dayplan_rows()}


def _metrics_for(plan) -> dict:
    return world_data.generate_body_metrics_for_day(
        plan.date_iso,
        world_data.resolve_day_type_key(plan.day_type_label, plan.date_iso),
        plan.explicit_steps,
    )


def test_post_midnight_headings_move_one_morning() -> None:
    """A backwards jump of more than six hours is the next morning, and nothing else is."""
    found = set()
    weeks = PROJECT_DIR / "content" / "weeks"
    for path in sorted(weeks.glob("*/merged/2025-*.md")):
        spec = converter.parse_day_markdown(path)
        for seg in spec.segments:
            if seg.day_iso != spec.day_iso:
                found.add((spec.day_iso, seg.start_hhmm, seg.kind, seg.day_iso))
    assert found == _CARRIED_HEADINGS
    may17 = converter.parse_day_markdown(weeks / "2025-05-11" / "merged" / "2025-05-17.md")
    assert any(seg.kind == "photo" and seg.start_hhmm == "23:45" and seg.day_iso == "2025-05-17" for seg in may17.segments)


def test_wake_jitter_keeps_ground_truth_and_clears_sleep() -> None:
    """Ordinary wakes move ±10–15 min. Canon wakes, HRV, stages and the illness marks stay."""
    plans = _year_plans()
    january: set[str] = set()
    june: set[str] = set()
    for iso, plan in sorted(plans.items()):
        metrics = _metrics_for(plan)
        assert 42 <= metrics["hrv_ms"] <= 64
        assert abs(metrics["deep_min"] / metrics["sleep_min"] - 0.18) < 0.03
        assert abs(metrics["rem_min"] / metrics["sleep_min"] - 0.22) < 0.03
        day = date.fromisoformat(iso)
        nominal = datetime.combine(day, backdrop._parse_hhmm(metrics["wake_time"]), tzinfo=backdrop.LONDON_TZ)
        intervals = backdrop._sleep_intervals(day, metrics)
        wake = intervals[-1][1]
        assert wake <= nominal + timedelta(minutes=15)
        offset = backdrop._wake_jitter_minutes(day)
        if "wake_time" in world_data.SPECIAL_DAY_BODY_OVERRIDES.get(iso, {}):
            assert offset == 0
        else:
            assert 10 <= abs(offset) <= 15
        slept = sum(int((end - start).total_seconds()) for start, end in intervals)
        if len(intervals) == 1 and slept == metrics["sleep_min"] * 60:
            assert wake == nominal + timedelta(minutes=offset)
        for bed, end in intervals:
            for start, stop, kind in backdrop._obstacles_for_sleep(day):
                assert not backdrop._obstacle_overlaps(bed, end, start, stop, kind), (
                    f"{iso} sleep {bed.isoformat()}..{end.isoformat()} meets {start.isoformat()} ({kind})"
                )
        if iso.startswith("2025-01"):
            january.add(wake.strftime("%H:%M"))
        if iso.startswith("2025-06"):
            june.add(wake.strftime("%H:%M"))
    assert len(january) > 1
    assert "06:45" not in january or len(january) > 1
    assert len(june) > 1

    def _wake(iso: str) -> datetime:
        plan = plans[iso]
        return backdrop._sleep_intervals(date.fromisoformat(iso), _metrics_for(plan))[-1][1]

    assert _wake("2025-05-18").strftime("%H:%M") == "05:00"
    assert _wake("2025-08-10").strftime("%H:%M") == "04:45"
    assert _wake("2025-11-09").strftime("%H:%M") == "05:50"
    assert _wake("2025-12-10").strftime("%H:%M") == "06:25"
    assert _wake("2025-12-30").strftime("%H:%M") == "05:40"

    marks = {
        "2025-01-17": {"steps": 9400, "rhr_bpm": 74},
        "2025-01-18": {"steps": 900, "rhr_bpm": 76},
        "2025-08-13": {"steps": 400, "rhr_bpm": 69},
        "2025-08-14": {"steps": 700, "rhr_bpm": 67},
        "2025-08-18": {"steps": 30000, "rhr_bpm": 64},
        "2025-08-19": {"steps": 43500},
        "2025-08-20": {"steps": 66500},
        "2025-10-14": {"steps": 1900, "hr_max_bpm": 148},
    }
    for iso, expect in marks.items():
        metrics = _metrics_for(plans[iso])
        for key, value in expect.items():
            assert metrics[key] == value, (iso, key, metrics[key])
    assert _metrics_for(plans["2025-01-18"])["sleep_min"] >= 500
    aug4 = _metrics_for(plans["2025-08-04"])
    assert 57 <= aug4["rhr_bpm"] <= 60
    oct10 = _metrics_for(plans["2025-10-10"])
    assert oct10["sleep_min"] <= 285


def test_committed_journal_sleep_does_not_overlap_chronicle() -> None:
    """The built tree uses the same predicate as the generator, including instant photos."""
    journal = BACKDROP_BUILD_DIR
    sleep_by_day: dict[date, list[tuple[datetime, datetime]]] = {}
    for day_dir in sorted((journal / "chronicle").iterdir()):
        if not re.fullmatch(r"\d{8}", day_dir.name):
            continue
        day = date(int(day_dir.name[:4]), int(day_dir.name[4:6]), int(day_dir.name[6:]))
        body = day_dir / "import.apple_health" / "060000_300" / "body.jsonl"
        intervals = []
        for line in body.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("kind") == "experience" and row.get("experience") == "sleep":
                intervals.append((datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"])))
        assert intervals, day
        sleep_by_day[day] = intervals

    excluded = {"phone", "import.apple_health", "calendar", "talents", "health"}
    overlaps = []
    for day_dir in sorted((journal / "chronicle").iterdir()):
        if not re.fullmatch(r"\d{8}", day_dir.name):
            continue
        day = date(int(day_dir.name[:4]), int(day_dir.name[4:6]), int(day_dir.name[6:]))
        windows = [*sleep_by_day.get(day, []), *sleep_by_day.get(day + timedelta(days=1), [])]
        for stream_dir in day_dir.iterdir():
            if not stream_dir.is_dir() or stream_dir.name in excluded:
                continue
            for seg_dir in stream_dir.iterdir():
                if not seg_dir.is_dir():
                    continue
                match = re.fullmatch(r"(\d{2})(\d{2})(\d{2})_(\d+)", seg_dir.name)
                if match is None:
                    continue
                hour, minute, second, duration_s = (int(part) for part in match.groups())
                start = datetime.combine(day, time(hour, minute, second), tzinfo=backdrop.LONDON_TZ)
                duration = int(duration_s)
                if duration == 0 and stream_dir.name == "import.image":
                    kind, end = "instant", start
                elif duration == 0:
                    kind, end = "point", start
                else:
                    kind, end = "span", start + timedelta(seconds=duration)
                for bed, wake in windows:
                    if backdrop._obstacle_overlaps(bed, wake, start, end, kind):
                        overlaps.append(f"{day_dir.name}/{stream_dir.name}/{seg_dir.name}")
    assert overlaps == []
    assert not (journal / "chronicle" / "20250517" / "memos" / "010000_60").exists()
    assert (journal / "chronicle" / "20250518" / "memos" / "010000_60").is_dir()
    assert not (journal / "chronicle" / "20250809" / "talk" / "010500_120").exists()
    assert (journal / "chronicle" / "20250810" / "talk" / "010500_120").is_dir()
    assert not (journal / "chronicle" / "20251108" / "memos" / "000000_60").exists()
    assert (journal / "chronicle" / "20251109" / "memos" / "000000_60").is_dir()
    assert not (journal / "chronicle" / "20250207" / "memos" / "021000_60").exists()
    assert (journal / "chronicle" / "20250208" / "memos" / "021000_60").is_dir()


# Titles in The year's book that name a birthday or the owner's christening day.
_BIRTHDAY_TITLE = re.compile(r"(birthday|christening|twins)|,\s*[xvij]+\.?$", re.IGNORECASE)

# event id, start date, title, slugs, seed sentence
_RECORDED_BIRTHDAYS = (
    ("cal-0084", "2025-02-02", "Twins' day", ("hamnet_shakespeare", "judith_shakespeare"), "Turns ten on 2 February 1595"),
    ("cal-0157", "2025-03-04", "My lord's birthday", ("henry_carey_hunsdon",), "Turns sixty-nine on 4 March 1595"),
    ("cal-0170", "2025-03-11", "Richard, xxi.", ("richard_shakespeare",), "Turns twenty-one on 11 March 1595"),
    ("cal-0218", "2025-04-15", "Joan, xxvj.", ("joan_shakespeare",), "Turns twenty-six on 15 April 1595"),
    ("cal-0264", "2025-05-03", "Edmund, xv.", ("edmund_shakespeare",), "Turns fifteen on 3 May 1595"),
    ("cal-0317", "2025-05-26", "Susanna, xij.", ("susanna_shakespeare",), "Turns twelve on 26 May 1595"),
    ("cal-0415", "2025-07-07", "Burbage, xxvij.", ("richard_burbage",), "Turns twenty-seven on 7 July 1595"),
    ("cal-0510", "2025-09-07", "The Queen's birthday. Church, St Helen's, morning prayer and sermon.", ("elizabeth_i",), "Turns sixty-two on 7 September 1595"),
    ("cal-0596", "2025-10-13", "Gilbert, xxix.", ("gilbert_shakespeare",), "Turns twenty-nine on 13 October 1595"),
    ("cal-0705", "2025-11-25", "Heminges, xxix.", ("john_heminges",), "Turns twenty-nine on 25 November 1595"),
)
_OWNER_CHRISTENING = ("cal-0244", "2025-04-26", "my christening day")


def _year_book_events(journal: Path) -> dict[str, dict]:
    found: dict[str, dict] = {}
    root = journal / "chronicle" / "20250101" / "calendar"
    for path in sorted(root.rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("calendar") != "The year's book":
                continue
            found[str(obj["event"])] = obj
    return found


def _baseline_contents(path: Path) -> list[str]:
    contents = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj.get("source_day") == "20250101" and "id" in obj:
            contents.append(obj["content"])
    return contents


def test_recorded_birthdays_mirror_into_seed_observations() -> None:
    """Every non-owner birthday in the year's book is a seed observation on each facet."""
    journal = BACKDROP_BUILD_DIR
    events = _year_book_events(journal)
    birthday_ids = {
        event_id
        for event_id, obj in events.items()
        if _BIRTHDAY_TITLE.search(str(obj.get("title") or ""))
    }
    expected_ids = {row[0] for row in _RECORDED_BIRTHDAYS} | {_OWNER_CHRISTENING[0]}
    assert birthday_ids == expected_ids

    mirrored: dict[str, str] = {}
    for event_id, start, title, slugs, sentence in _RECORDED_BIRTHDAYS:
        obj = events[event_id]
        assert str(obj["start"]).startswith(start), event_id
        assert obj["title"] == title, event_id
        for slug in slugs:
            mirrored[slug] = sentence

    christening = events[_OWNER_CHRISTENING[0]]
    assert christening["title"] == _OWNER_CHRISTENING[2]
    assert str(christening["start"]).startswith(_OWNER_CHRISTENING[1])

    by_slug = {ent.slug: ent for ent in world_data.CANON_CAST}
    assert set(mirrored) == {
        "susanna_shakespeare",
        "richard_shakespeare",
        "hamnet_shakespeare",
        "judith_shakespeare",
        "joan_shakespeare",
        "edmund_shakespeare",
        "gilbert_shakespeare",
        "richard_burbage",
        "john_heminges",
        "henry_carey_hunsdon",
        "elizabeth_i",
    }
    for slug, sentence in mirrored.items():
        ent = by_slug[slug]
        assert ent.is_principal is False
        assert any(obs == sentence or obs.startswith(sentence) for obs in ent.observations), slug
        primary = ent.facets[0]
        primary_path = journal / "facets" / primary / "entities" / slug / "observations.jsonl"
        assert _baseline_contents(primary_path) == list(ent.observations), (slug, primary)
        for facet in ent.facets[1:]:
            path = journal / "facets" / facet / "entities" / slug / "observations.jsonl"
            if path.is_file():
                assert _baseline_contents(path) == [], (slug, facet)

    for ent in world_data.CANON_CAST:
        if ent.slug in mirrored:
            continue
        assert not any(obs.startswith("Turns ") for obs in ent.observations), ent.slug
        for facet in ent.facets:
            path = journal / "facets" / facet / "entities" / ent.slug / "observations.jsonl"
            if not path.is_file():
                continue
            for content in _baseline_contents(path):
                assert not content.startswith("Turns "), (ent.slug, facet, content)

    will = by_slug["william_shakespeare"]
    assert will.is_principal is True
    assert will.observations == ()
    for facet in will.facets:
        for content in _baseline_contents(
            journal / "facets" / facet / "entities" / will.slug / "observations.jsonl"
        ):
            assert "christening" not in content.lower()
            assert not content.startswith("Turns ")


def test_refresh_seed_observations_keeps_weekly_rows_and_entity_json(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    slug = "hamnet_shakespeare"
    facet = "stratford"
    ent_dir = journal / "facets" / facet / "entities" / slug
    ent_dir.mkdir(parents=True)
    entity_path = ent_dir / "entity.json"
    entity_path.write_text('{"entity_id": "hamnet_shakespeare", "last_seen": "20250309"}\n', encoding="utf-8")
    weekly = '{"content": "He keeps the nail.", "observed_at": 1754164800000, "source_day": "20250802"}'
    same_day = '{"content": "A note on the year\'s first day.", "observed_at": 1735776000000, "source_day": "20250101"}'
    old = "\n".join(
        [
            '{"id": 1, "content": "Studies Latin grammar at the King\'s New School", "source_day": "20250101", "observed_at": 1735689600000}',
            '{"id": 2, "content": "Fond of mechanisms, willow boats, and wooden foils", "source_day": "20250101", "observed_at": 1735689600000}',
            weekly,
            same_day,
        ]
    ) + "\n"
    obs = ent_dir / "observations.jsonl"
    obs.write_text(old, encoding="utf-8")

    anne_dir = journal / "facets" / "stratford" / "entities" / "anne_shakespeare"
    anne_dir.mkdir(parents=True)
    anne_obs = anne_dir / "observations.jsonl"
    anne_body = (
        '{"id": 1, "content": "Manages the Henley Street household and quarterly remittances", '
        '"source_day": "20250101", "observed_at": 1735689600000}\n'
    )
    anne_obs.write_text(anne_body, encoding="utf-8")
    anne_entity = anne_dir / "entity.json"
    anne_entity.write_text("{}\n", encoding="utf-8")
    entity_before = entity_path.read_bytes()

    summary = backdrop.refresh_seed_observations(journal, only_slugs={slug})
    assert summary["updated"] == [f"facets/{facet}/entities/{slug}/observations.jsonl"]
    assert summary["missing"] == []
    assert entity_path.read_bytes() == entity_before
    assert anne_obs.read_text(encoding="utf-8") == anne_body
    assert anne_entity.read_text(encoding="utf-8") == "{}\n"
    assert not (journal / "facets" / "writing" / "entities" / slug).exists()

    lines = obs.read_text(encoding="utf-8").splitlines()
    assert lines[-2] == weekly
    assert lines[-1] == same_day
    first = json.loads(lines[0])
    assert first == {
        "id": 1,
        "content": "Turns ten on 2 February 1595",
        "source_day": "20250101",
        "observed_at": 1735689600000,
    }
    assert json.loads(lines[1])["content"] == "Studies Latin grammar at the King's New School"
    assert json.loads(lines[1])["id"] == 2
    assert json.loads(lines[2])["id"] == 3

    again = obs.read_bytes()
    second = backdrop.refresh_seed_observations(journal, only_slugs={slug})
    assert obs.read_bytes() == again
    assert second["updated"] == []
    assert second["unchanged"] == 1

    with pytest.raises(ValueError, match="unknown entity slugs"):
        backdrop.refresh_seed_observations(journal, only_slugs={"not_a_person"})


# Phrases that assert a post-1-Jan-1595 fact. Birthdays ("Turns … 1595") are not in this list.
_JAN1_SPOILER_PHRASES = (
    "ordinary and well all year",
    "plays Berowne",
    "Richard II, and Romeo",
    "Plays Costard",
    "Dogberry",
    "and Bottom",
    "Launce",
    "March court warrant",
    "on 15 March",
    "plays Armado",
    "the Gardener, and the Nurse",
    "the Nurse",
    "Richmond payee",
    "plays Tybalt",
    "Marcade",
    "the Apothecary",
    "Princess of France",
    "Queen in Richard II",
    "plays Rosaline",
    "Duchess of York",
    "Lady Capulet",
    "plays Moth",
    "Juliet's page",
    " and Puck",
    "owed 8s from January",
    "Accession Day",
    "and Richmond",
    "to Westminster and Richmond",
    "Nephew to Lord Hunsdon",
    "on 9 December",
    "guest at Sir Edward Hoby",
    "dies 17 October",
    "until 28 October",
    "North's Plutarch",
    "lends his 1587 Holinshed",
    "Plutarch (1595)",
    "Civile Wars",
    "encountered at the bookstalls",
    "met at Paul's",
    "executed at Tyburn",
    "21 February 1595",
    "1 January – 4 March",
    "until Shrove Tuesday",
    "Played at the Cross Keys in February",
    "drafted in spring",
    "noted from Brooke in March",
    "on 6 March",
    "on 19 March",
    "on 28 October",
    "Titania",
    "Pyramus",
    "printed by Richard Field in 1595",
    "in Blackfriars in 1595",
)

_DORCAS_NEW_YEAR_WEEKLY = (
    '{"content": "A dropped pan is already a demand, and money not yet had is not a dinner.", '
    '"observed_at": 1735765200000, "source_day": "20250101"}'
)


def _spoiler_hits(label: str, text: str) -> list[str]:
    return [f"{label}: {phrase}" for phrase in _JAN1_SPOILER_PHRASES if phrase in text]


def test_world_data_jan1_baseline_has_no_post_jan1_spoilers() -> None:
    hits: list[str] = []
    for ent in backdrop.ALL_ENTITIES:
        hits.extend(_spoiler_hits(f"{ent.slug} description", ent.description))
        for obs in ent.observations:
            hits.extend(_spoiler_hits(f"{ent.slug} observation", obs))
    assert hits == []


def test_backdrop_does_not_hardcode_the_march_ninth_last_seen() -> None:
    source = Path(backdrop.__file__).read_text(encoding="utf-8")
    assert '"last_seen": "20250309"' not in source
    converter_source = Path(converter.__file__).read_text(encoding="utf-8")
    assert "root_ent.read_bytes()" not in converter_source
    assert "target_ent.write_bytes" not in converter_source


def test_fresh_facet_link_omits_last_seen(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    backdrop.write_entities_and_facets(journal)
    link = json.loads(
        (journal / "facets" / "company" / "entities" / "will_sly" / "entity.json").read_text()
    )
    assert link["entity_id"] == "will_sly"
    assert "last_seen" not in link
    assert link["attached_at"] == backdrop.SETUP_COMPLETED_AT_MS
    assert '"last_seen": "20250309"' not in (
        journal / "facets" / "company" / "entities" / "will_sly" / "entity.json"
    ).read_text()


def test_last_seen_index_uses_activities_and_non_seed_observations(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    facet = journal / "facets" / "company"
    definition = facet / "activities" / "activities.jsonl"
    definition.parent.mkdir(parents=True)
    definition.write_text(
        json.dumps(
            {
                "id": "rehearsal",
                "name": "Rehearsal",
                "participation": [{"entity_id": "will_sly"}],
                "day": "20251231",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (facet / "activities" / "notes.jsonl").write_text(
        json.dumps({"day": "20251201", "participation": [{"entity_id": "will_sly"}]}) + "\n",
        encoding="utf-8",
    )
    (facet / "activities" / "20250602.jsonl").write_text(
        json.dumps(
            {"day": "20250602", "participation": [{"entity_id": "will_sly"}, {"entity_id": "will_kemp"}]}
        )
        + "\n",
        encoding="utf-8",
    )
    sincler = facet / "entities" / "john_sincler"
    sincler.mkdir(parents=True)
    (sincler / "observations.jsonl").write_text(
        "\n".join(
            [
                '{"id": 1, "content": "seed", "source_day": "20250101", "observed_at": 1}',
                '{"content": "weekly on new year", "source_day": "20250101", "observed_at": 2}',
                '{"content": "later", "source_day": "20250401", "observed_at": 3}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    edith = facet / "entities" / "edith_kettlewood"
    edith.mkdir(parents=True)
    (edith / "observations.jsonl").write_text(
        '{"content": "The eight shillings are still owing.", "source_day": "20250101", "observed_at": 4}\n',
        encoding="utf-8",
    )

    index = backdrop.facet_entity_last_seen_index(journal)
    assert index[("company", "will_sly")] == "20250602"
    assert index[("company", "will_kemp")] == "20250602"
    assert index[("company", "john_sincler")] == "20250401"
    assert index[("company", "edith_kettlewood")] == "20250101"

    ent = backdrop.CAST_BY_SLUG["davy_gannet"]
    root = journal / "entities" / ent.slug
    root.mkdir(parents=True)
    (root / "entity.json").write_text(
        '{"id": "davy_gannet", "name": "Davy Gannet", "type": "Person", "description": "root copy"}\n',
        encoding="utf-8",
    )
    backdrop.write_facet_link_entity_json(journal, "company", ent, index)
    link_path = journal / "facets" / "company" / "entities" / "davy_gannet" / "entity.json"
    link = json.loads(link_path.read_text())
    assert link["entity_id"] == "davy_gannet"
    assert "id" not in link and "name" not in link
    assert "last_seen" not in link
    assert not (link_path.parent / "observations.jsonl").exists()


def test_refresh_entity_metadata_keeps_weekly_rows_and_repairs_links(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    slug = "hamnet_shakespeare"
    facet = "stratford"
    ent_dir = journal / "facets" / facet / "entities" / slug
    ent_dir.mkdir(parents=True)
    (ent_dir / "entity.json").write_text(
        json.dumps(
            {
                "entity_id": slug,
                "description": "old spoiler",
                "attached_at": 111,
                "updated_at": 222,
                "last_seen": "20250309",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    weekly = '{"content": "He keeps the nail.", "observed_at": 1754164800000, "source_day": "20250802"}'
    same_day = '{"content": "A note on the year\'s first day.", "observed_at": 1735776000000, "source_day": "20250101"}'
    (ent_dir / "observations.jsonl").write_text(
        "\n".join(
            [
                '{"id": 1, "content": "OLD", "source_day": "20250101", "observed_at": 1735689600000}',
                weekly,
                same_day,
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    activity = journal / "facets" / facet / "activities" / "20250901.jsonl"
    activity.parent.mkdir(parents=True)
    activity.write_text(
        json.dumps({"day": "20250901", "participation": [{"entity_id": slug}]}) + "\n",
        encoding="utf-8",
    )
    root = journal / "entities" / slug
    root.mkdir(parents=True)
    (root / "entity.json").write_text(
        json.dumps(
            {
                "id": slug,
                "name": "Hamnet Shakespeare",
                "type": "Person",
                "description": "old spoiler",
                "created_at": 1735689600000,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    davy = journal / "facets" / "company" / "entities" / "davy_gannet"
    davy.mkdir(parents=True)
    (davy / "entity.json").write_text(
        json.dumps(
            {
                "id": "davy_gannet",
                "name": "Davy Gannet",
                "type": "Person",
                "description": "Waterman at Old Swan Stairs and veteran of '88.",
                "created_at": 1735689600000,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    davy_weekly = '{"content": "Rows the ordinary fare.", "observed_at": 1739145600000, "source_day": "20250211"}\n'
    (davy / "observations.jsonl").write_text(davy_weekly, encoding="utf-8")

    sly = journal / "facets" / "company" / "entities" / "will_sly"
    sly.mkdir(parents=True)
    sly_desc = backdrop.CAST_BY_SLUG["will_sly"].description
    (sly / "entity.json").write_text(
        json.dumps(
            {
                "entity_id": "will_sly",
                "description": sly_desc,
                "attached_at": backdrop.SETUP_COMPLETED_AT_MS,
                "updated_at": backdrop.SETUP_COMPLETED_AT_MS,
                "last_seen": "20250309",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    sly_obs = backdrop._baseline_observation_line(1, backdrop.CAST_BY_SLUG["will_sly"].observations[0]) + "\n"
    (sly / "observations.jsonl").write_text(sly_obs, encoding="utf-8")

    summary = backdrop.refresh_entity_metadata(journal, only_slugs={slug, "davy_gannet", "will_sly"})
    link = json.loads((ent_dir / "entity.json").read_text())
    assert link["description"] == backdrop.CAST_BY_SLUG[slug].description
    assert link["attached_at"] == 111
    assert link["updated_at"] == 222
    assert link["last_seen"] == "20250901"
    lines = (ent_dir / "observations.jsonl").read_text().splitlines()
    assert lines[-2] == weekly
    assert lines[-1] == same_day
    assert json.loads(lines[0])["content"] == "Turns ten on 2 February 1595"
    root_obj = json.loads((root / "entity.json").read_text())
    assert root_obj["description"] == backdrop.CAST_BY_SLUG[slug].description
    assert root_obj["name"] == "Hamnet Shakespeare"
    assert root_obj["created_at"] == 1735689600000

    davy_link = json.loads((davy / "entity.json").read_text())
    assert set(davy_link) <= {"entity_id", "description", "attached_at", "updated_at", "last_seen"}
    assert davy_link["entity_id"] == "davy_gannet"
    assert davy_link["attached_at"] == backdrop.SETUP_COMPLETED_AT_MS
    assert davy_link["last_seen"] == "20250211"
    assert (davy / "observations.jsonl").read_text() == davy_weekly
    assert "facets/company/entities/davy_gannet/observations.jsonl" in summary["observations_left_without_seed"]
    assert not (journal / "facets" / "household" / "entities" / "davy_gannet" / "observations.jsonl").exists()

    sly_link = json.loads((sly / "entity.json").read_text())
    assert "last_seen" not in sly_link
    assert (sly / "observations.jsonl").read_text() == sly_obs

    hamnet_link_bytes = (ent_dir / "entity.json").read_bytes()
    again = backdrop.refresh_entity_metadata(journal, only_slugs={slug, "davy_gannet", "will_sly"})
    assert (ent_dir / "entity.json").read_bytes() == hamnet_link_bytes
    assert again["facet_updated"] == []
    assert (davy / "observations.jsonl").read_text() == davy_weekly
    with pytest.raises(ValueError, match="unknown entity slugs"):
        backdrop.refresh_entity_metadata(journal, only_slugs={"not_a_person"})


def test_built_journal_jan1_baseline_has_no_post_jan1_spoilers() -> None:
    """The workshop tree matches the 1 Jan baseline after --refresh-entity-metadata."""
    journal = BACKDROP_BUILD_DIR
    hits: list[str] = []
    for ent in backdrop.ALL_ENTITIES:
        root = json.loads((journal / "entities" / ent.slug / "entity.json").read_text())
        assert root["description"] == ent.description
        hits.extend(_spoiler_hits(f"root {ent.slug}", root["description"]))
        for facet in ent.facets:
            link = json.loads(
                (journal / "facets" / facet / "entities" / ent.slug / "entity.json").read_text()
            )
            assert link["entity_id"] == ent.slug
            assert "id" not in link
            expected = (
                backdrop.PRINCIPAL_FACET_ROLES[facet] if ent.is_principal else ent.description
            )
            assert link["description"] == expected
            hits.extend(_spoiler_hits(f"{facet}/{ent.slug}", link["description"]))
            obs_path = journal / "facets" / facet / "entities" / ent.slug / "observations.jsonl"
            if not obs_path.is_file():
                continue
            for content in _baseline_contents(obs_path):
                hits.extend(_spoiler_hits(f"seed {facet}/{ent.slug}", content))
    assert hits == []

    index = backdrop.facet_entity_last_seen_index(journal)
    mismatched: list[str] = []
    malformed: list[str] = []
    for path in sorted((journal / "facets").glob("*/entities/*/entity.json")):
        facet = path.parents[2].name
        obj = json.loads(path.read_text(encoding="utf-8"))
        if "entity_id" not in obj:
            malformed.append(path.relative_to(journal).as_posix())
            continue
        expected = index.get((facet, obj["entity_id"]))
        got = obj.get("last_seen")
        if got != expected:
            mismatched.append(f"{facet}/{obj['entity_id']}: {got} != {expected}")
    assert malformed == []
    assert mismatched == []

    dorcas_household = (
        journal / "facets" / "household" / "entities" / "dorcas_ansell" / "observations.jsonl"
    ).read_text(encoding="utf-8")
    assert _DORCAS_NEW_YEAR_WEEKLY in dorcas_household.splitlines()
    for other_facet in ("company", "writing", "stratford"):
        other_obs = journal / "facets" / other_facet / "entities" / "dorcas_ansell" / "observations.jsonl"
        if other_obs.is_file():
            assert _DORCAS_NEW_YEAR_WEEKLY not in other_obs.read_text(encoding="utf-8").splitlines()

    # Company observations were weekly-only. The refresh must not invent a seed there.
    # Household already carried a seed, so that one seed is rewritten and the weekly rows stay.
    company_obs = journal / "facets" / "company" / "entities" / "davy_gannet" / "observations.jsonl"
    for line in company_obs.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        assert not (row.get("source_day") == "20250101" and "id" in row)
    household_obs = journal / "facets" / "household" / "entities" / "davy_gannet" / "observations.jsonl"
    assert _baseline_contents(household_obs) == list(
        backdrop.CAST_BY_SLUG["davy_gannet"].observations
    )


def test_converter_gap_fill_writes_a_facet_link_and_leaves_an_existing_one(tmp_path: Path) -> None:
    """Weekly observations land on one facet, gap-fill a missing link there, and leave existing links alone."""
    journal = tmp_path / "journal"
    slug = "davy_gannet"
    root = journal / "entities" / slug
    root.mkdir(parents=True)
    (root / "entity.json").write_text(
        '{"id": "davy_gannet", "name": "Davy Gannet", "type": "Person", "description": "root copy"}\n',
        encoding="utf-8",
    )
    activity = journal / "facets" / "company" / "activities" / "20250111.jsonl"
    activity.parent.mkdir(parents=True)
    activity.write_text(
        json.dumps({"day": "20250111", "participation": [{"entity_id": slug}]}) + "\n",
        encoding="utf-8",
    )
    kept_path = journal / "facets" / "company" / "entities" / "thomas_pope" / "entity.json"
    kept_path.parent.mkdir(parents=True)
    kept_path.write_text(
        json.dumps(
            {
                "entity_id": "thomas_pope",
                "description": "KEEP",
                "attached_at": 111,
                "updated_at": 222,
                "last_seen": "19990101",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    kept_bytes = kept_path.read_bytes()
    week = converter.WeekSpec(
        sunday_iso="2025-01-05",
        reflection_markdown="A short week.",
        memories=[],
        said=[],
        observations=[
            (slug, "2025-01-11", "He rowed."),
            ("thomas_pope", "2025-01-11", "He kept the part."),
        ],
    )
    converter._write_week_outputs(journal, week, {})

    # Davy appeared in a company activity on 20250111, so the observation lands on company only.
    link = json.loads(
        (journal / "facets" / "company" / "entities" / slug / "entity.json").read_text()
    )
    assert link["entity_id"] == slug
    assert "name" not in link and "id" not in link
    assert link["last_seen"] == "20250111"
    rows = [
        json.loads(line)
        for line in (
            journal / "facets" / "company" / "entities" / slug / "observations.jsonl"
        ).read_text().splitlines()
        if line.strip()
    ]
    assert rows == [
        {"content": "He rowed.", "observed_at": rows[0]["observed_at"], "source_day": "20250111"}
    ]
    assert "id" not in rows[0]
    assert not (journal / "facets" / "household" / "entities" / slug / "observations.jsonl").exists()

    # Thomas Pope had no 20250111 activity, so he falls back to his primary facet (company),
    # leaving the existing company link untouched and not duplicating to writing.
    assert kept_path.read_bytes() == kept_bytes
    assert not (journal / "facets" / "writing" / "entities" / "thomas_pope" / "observations.jsonl").exists()


_DATED_NOTE_SLUGS = (
    "a_midsummer_nights_dream",
    "richard_ii",
    "romeo_and_juliet",
    "loves_labours_lost",
    "lucrece",
    "sonnets",
    "venus_and_adonis",
    "holinshed",
    "goldings_ovid",
    "arthur_brooke",
    "norths_plutarch",
    "the_theatre",
    "cross_keys_inn",
    "henley_street",
    "new_place",
    "lord_chamberlains_men",
    "edward_hoby",
    "margaret_hoby",
    "john_sincler",
    "abraham_sturley",
    "robert_devereux",
    "thomas_heneage",
    "robert_southwell",
    "giles_allen",
    "francis_langley",
)


def _plant_note_activity(journal: Path, note: backdrop.DatedEntityNote, *, activity_id: str) -> None:
    path = journal / "facets" / note.facet / "activities" / f"{note.source_day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "id": activity_id,
                "day": note.source_day,
                "title": " ".join(note.needles),
                "description": "",
                "story": {"body": "", "topics": []},
                "participation": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _plant_seed_file(journal: Path, note: backdrop.DatedEntityNote, weekly: str) -> Path:
    ent = backdrop.CAST_BY_SLUG[note.slug]
    ent_dir = journal / "facets" / note.facet / "entities" / note.slug
    ent_dir.mkdir(parents=True)
    seed_text = ent.observations[0] if ent.observations else ent.description
    obs = ent_dir / "observations.jsonl"
    obs.write_text(
        backdrop._baseline_observation_line(1, seed_text) + "\n" + weekly + "\n",
        encoding="utf-8",
    )
    (ent_dir / "entity.json").write_text(
        json.dumps(
            {
                "entity_id": note.slug,
                "description": "old",
                "attached_at": 5,
                "updated_at": 6,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return obs


def test_writing_role_does_not_name_new_place() -> None:
    role = backdrop.PRINCIPAL_FACET_ROLES["writing"]
    assert role == "Poet and playwright at the table in Bishopsgate."
    assert "New Place" not in role
    assert "and New Place" not in Path(backdrop.__file__).read_text(encoding="utf-8")


def test_dated_note_catalog_stays_inside_known_facets() -> None:
    backdrop._validate_dated_entity_notes()
    slugs = {note.slug for note in backdrop.DATED_ENTITY_NOTES}
    assert slugs == set(_DATED_NOTE_SLUGS)
    for note in backdrop.DATED_ENTITY_NOTES:
        assert "New Place" not in note.content
        assert "Hamnet" not in note.content
        assert "executed at Tyburn" not in note.content
        assert "1596" not in note.content
        assert "deed" not in note.content.lower()
    assert any(note.chronicle_needles for note in backdrop.DATED_ENTITY_NOTES)


def test_dated_observation_clock_matches_weekly_london_nine() -> None:
    for source_day in ("20250102", "20250630", "20251229"):
        iso = f"{source_day[0:4]}-{source_day[4:6]}-{source_day[6:8]}"
        expected = converter.to_epoch_ms(
            f"{iso}T21:00:00{converter.london_offset_str(date.fromisoformat(iso))}"
        )
        assert backdrop._observed_at_2100_london_ms(source_day) == expected


def test_apply_dated_entity_notes_skips_import_activities_and_keeps_weekly_rows(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    note = next(
        item
        for item in backdrop.DATED_ENTITY_NOTES
        if item.slug == "giles_allen" and item.source_day == "20250225"
    )
    weekly = '{"content": "Leave this weekly row.", "observed_at": 1, "source_day": "20250102"}'
    obs = _plant_seed_file(journal, note, weekly)
    _plant_note_activity(journal, note, activity_id="import_imp_04")
    bystander = journal / "facets" / "company" / "entities" / "richard_burbage" / "observations.jsonl"
    bystander.parent.mkdir(parents=True)
    bystander_body = '{"content": "He keeps the glove.", "observed_at": 2, "source_day": "20250104"}\n'
    bystander.write_text(bystander_body, encoding="utf-8")
    before = obs.read_bytes()

    summary = backdrop.apply_dated_entity_notes(journal)
    assert obs.read_bytes() == before
    assert bystander.read_text(encoding="utf-8") == bystander_body
    assert f"company/giles_allen/{note.source_day}" in summary["skipped_no_evidence"]
    assert summary["added_count"] == 0


def test_apply_dated_entity_notes_appends_once_and_refreshes_last_seen(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    note = next(
        item
        for item in backdrop.DATED_ENTITY_NOTES
        if item.slug == "giles_allen" and item.source_day == "20250225"
    )
    weekly = '{"content": "Leave this weekly row.", "observed_at": 1, "source_day": "20250102"}'
    obs = _plant_seed_file(journal, note, weekly)
    _plant_note_activity(journal, note, activity_id="meeting_100000_720")

    summary = backdrop.apply_dated_entity_notes(journal)
    assert summary["added"] == [f"facets/company/entities/giles_allen/observations.jsonl:{note.source_day}"]
    lines = obs.read_text(encoding="utf-8").splitlines()
    assert lines[1] == weekly
    added = json.loads(lines[-1])
    assert added["content"] == note.content
    assert added["source_day"] == note.source_day
    assert added["observed_at"] == backdrop._observed_at_2100_london_ms(note.source_day)
    assert set(added) == {"content", "observed_at", "source_day"}
    link = json.loads((obs.parent / "entity.json").read_text(encoding="utf-8"))
    assert link["last_seen"] == note.source_day
    assert link["attached_at"] == 5
    assert link["description"] == backdrop.CAST_BY_SLUG[note.slug].description
    assert '"last_seen": null' not in (obs.parent / "entity.json").read_text(encoding="utf-8")

    again_bytes = obs.read_bytes()
    second = backdrop.apply_dated_entity_notes(journal)
    assert obs.read_bytes() == again_bytes
    assert second["added_count"] == 0
    assert second["already_present"] >= 1


def test_heneage_note_needs_the_chronicle_sentence(tmp_path: Path) -> None:
    journal = tmp_path / "journal"
    note = next(item for item in backdrop.DATED_ENTITY_NOTES if item.slug == "thomas_heneage")
    weekly = '{"content": "Leave this weekly row.", "observed_at": 1, "source_day": "20250102"}'
    obs = _plant_seed_file(journal, note, weekly)
    _plant_note_activity(journal, note, activity_id="call_190000_180")
    assert backdrop.apply_dated_entity_notes(journal)["added_count"] == 0

    chronicle = journal / "chronicle" / note.source_day / "talents"
    chronicle.mkdir(parents=True)
    (chronicle / "morning_briefing.json").write_text(
        json.dumps({"text": " ".join(note.chronicle_needles)}) + "\n",
        encoding="utf-8",
    )
    summary = backdrop.apply_dated_entity_notes(journal)
    assert summary["added_count"] == 1
    added = json.loads(obs.read_text(encoding="utf-8").splitlines()[-1])
    assert added["content"] == note.content
    assert "id" not in added


def _new_place_leaks(journal: Path) -> list[str]:
    hits: list[str] = []
    candidates = list((journal / "entities").glob("*/entity.json"))
    candidates.extend((journal / "facets").glob("*/entities/*/entity.json"))
    candidates.extend((journal / "facets").glob("*/entities/*/observations.jsonl"))
    for path in candidates:
        if "new_place" in path.parts:
            continue
        if "New Place" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(journal).as_posix())
    return hits


def _assert_dated_notes_on_tree(journal: Path) -> None:
    assert journal.is_dir(), journal
    unsupported = [
        f"{note.facet}/{note.slug}/{note.source_day}"
        for note in backdrop.DATED_ENTITY_NOTES
        if not backdrop.dated_note_supported(journal, note)
    ]
    assert unsupported == []
    for note in backdrop.DATED_ENTITY_NOTES:
        path = journal / "facets" / note.facet / "entities" / note.slug / "observations.jsonl"
        found = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("source_day") == note.source_day and obj.get("content") == note.content:
                assert set(obj) == {"content", "observed_at", "source_day"}
                assert obj["observed_at"] == backdrop._observed_at_2100_london_ms(note.source_day)
                found = True
        assert found, f"{note.slug} {note.facet} {note.source_day}"
    assert _new_place_leaks(journal) == []
    writing = json.loads(
        (journal / "facets" / "writing" / "entities" / "william_shakespeare" / "entity.json").read_text()
    )
    assert writing["description"] == backdrop.PRINCIPAL_FACET_ROLES["writing"]
    assert "New Place" not in writing["description"]
    for content in _baseline_contents(
        journal / "facets" / "writing" / "entities" / "william_shakespeare" / "observations.jsonl"
    ):
        assert "New Place" not in content
    index = backdrop.facet_entity_last_seen_index(journal)
    for path in sorted((journal / "facets").glob("*/entities/*/entity.json")):
        text = path.read_text(encoding="utf-8")
        assert '"last_seen": null' not in text
        obj = json.loads(text)
        if "entity_id" not in obj:
            continue
        got = obj.get("last_seen")
        expected = index.get((path.parents[2].name, obj["entity_id"]))
        assert got == expected, path
        if got is not None:
            assert isinstance(got, str) and len(got) == 8 and got.isdigit()
    for event_id, start, title, slugs, sentence in _RECORDED_BIRTHDAYS:
        del event_id, start, title
        for slug in slugs:
            ent = backdrop.CAST_BY_SLUG[slug]
            primary_contents = _baseline_contents(
                journal / "facets" / ent.facets[0] / "entities" / slug / "observations.jsonl"
            )
            assert any(item == sentence or item.startswith(sentence) for item in primary_contents)
            for facet in ent.facets[1:]:
                other_path = journal / "facets" / facet / "entities" / slug / "observations.jsonl"
                if other_path.is_file():
                    assert _baseline_contents(other_path) == [], (slug, facet)
    dorcas_text = (
        journal / "facets" / "household" / "entities" / "dorcas_ansell" / "observations.jsonl"
    ).read_text(encoding="utf-8")
    assert _DORCAS_NEW_YEAR_WEEKLY in dorcas_text.splitlines()
    for other_facet in ("company", "writing", "stratford"):
        other_path = journal / "facets" / other_facet / "entities" / "dorcas_ansell" / "observations.jsonl"
        if other_path.is_file():
            assert _DORCAS_NEW_YEAR_WEEKLY not in other_path.read_text(encoding="utf-8").splitlines()


def test_dated_entity_notes_are_on_workshop() -> None:
    """The built workshop tree carries all 60 grounded notes idempotently."""
    journal = BACKDROP_BUILD_DIR
    summary = backdrop.apply_dated_entity_notes(journal)
    assert summary["skipped_no_evidence"] == []
    assert summary["missing_observations"] == []
    _assert_dated_notes_on_tree(journal)
    before = {
        path: path.read_bytes()
        for path in (journal / "facets").glob("*/entities/*/*")
        if path.suffix in {".json", ".jsonl"}
    }
    second = backdrop.apply_dated_entity_notes(journal)
    after = {
        path: path.read_bytes()
        for path in (journal / "facets").glob("*/entities/*/*")
        if path.suffix in {".json", ".jsonl"}
    }
    assert second["added_count"] == 0
    assert second["skipped_no_evidence"] == []
    assert before == after


def test_built_journal_observations_are_single_facet_with_no_cross_facet_duplicates() -> None:
    """Each observation in the built workshop tree lives in one facet only."""
    journal = BACKDROP_BUILD_DIR
    seen_texts: dict[tuple[str, str], list[str]] = {}
    counts_by_entity: dict[str, dict[str, int]] = {}
    for ent in backdrop.ALL_ENTITIES:
        counts_by_entity[ent.slug] = {}
        for facet in ent.facets:
            obs_path = journal / "facets" / facet / "entities" / ent.slug / "observations.jsonl"
            if not obs_path.is_file():
                counts_by_entity[ent.slug][facet] = 0
                continue
            lines = [ln for ln in obs_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            assert lines, f"empty observations.jsonl should not be left behind: {obs_path}"
            counts_by_entity[ent.slug][facet] = len(lines)
            if not ent.is_principal and facet != ent.facets[0]:
                assert _baseline_contents(obs_path) == [], (ent.slug, facet)
            for ln in lines:
                obj = json.loads(ln)
                norm = " ".join(str(obj.get("content", "")).lower().split())
                seen_texts.setdefault((ent.slug, norm), []).append(facet)
        assert sum(counts_by_entity[ent.slug].values()) >= 1, ent.slug

    duplicates = {k: v for k, v in seen_texts.items() if len(v) > 1}
    assert duplicates == {}
    assert counts_by_entity["anne_shakespeare"] == {
        "stratford": 10,
        "company": 0,
        "writing": 0,
        "household": 3,
    }
    assert counts_by_entity["dorcas_ansell"] == {
        "household": 58,
        "company": 0,
        "writing": 0,
        "stratford": 0,
    }


def test_deduplicate_observations_strips_duplicate_seeds_and_weekly_copies(tmp_path: Path) -> None:
    """`deduplicate_observations` collapses legacy multi-facet copies to one facet idempotently."""
    journal = tmp_path / "journal"
    backdrop.write_entities_and_facets(journal)
    # Plant a legacy duplicate seed and duplicate weekly note on a non-primary facet of Anne.
    anne = backdrop.CAST_BY_SLUG["anne_shakespeare"]
    dup_weekly = json.dumps(
        {"content": "She asked once.", "observed_at": 1744488000000, "source_day": "20250412"},
        sort_keys=True,
    )
    act = journal / "facets" / "household" / "activities" / "20250412.jsonl"
    act.parent.mkdir(parents=True, exist_ok=True)
    act.write_text(
        json.dumps({"day": "20250412", "title": "Gave Anne's opinion", "participation": [{"entity_id": "anne_shakespeare"}]}) + "\n",
        encoding="utf-8",
    )
    for facet in anne.facets:
        obs_path = journal / "facets" / facet / "entities" / "anne_shakespeare" / "observations.jsonl"
        seed_lines = [
            backdrop._baseline_observation_line(i, t) for i, t in enumerate(anne.observations, start=1)
        ]
        obs_path.write_text("\n".join(seed_lines + [dup_weekly]) + "\n", encoding="utf-8")

    first = backdrop.deduplicate_observations(journal)
    assert first["rows_removed"] > 0
    stratford_obs = journal / "facets" / "stratford" / "entities" / "anne_shakespeare" / "observations.jsonl"
    household_obs = journal / "facets" / "household" / "entities" / "anne_shakespeare" / "observations.jsonl"
    assert _baseline_contents(stratford_obs) == list(anne.observations)
    assert dup_weekly not in stratford_obs.read_text(encoding="utf-8").splitlines()
    assert household_obs.read_text(encoding="utf-8").splitlines() == [dup_weekly]
    assert not (journal / "facets" / "company" / "entities" / "anne_shakespeare" / "observations.jsonl").exists()
    assert not (journal / "facets" / "writing" / "entities" / "anne_shakespeare" / "observations.jsonl").exists()

    second = backdrop.deduplicate_observations(journal)
    assert second["rows_removed"] == 0
    assert second["files_updated"] == []
    assert second["files_removed"] == []


def test_strip_missing_audio_raw_drops_absent_and_preserves_real_audio(tmp_path: Path) -> None:
    """`strip_missing_audio_raw` removes `raw` only when its recording is absent and refreshes possible_names."""
    import hashlib

    journal = tmp_path / "journal"
    backdrop.write_entities_and_facets(journal)

    # 1. Segment WITH real audio.flac keeps `raw` untouched.
    present_dir = journal / "chronicle" / "20250315" / "talk" / "091000_600"
    present_dir.mkdir(parents=True, exist_ok=True)
    (present_dir / "audio.flac").write_bytes(b"fLaC" + b"\x00" * 1024)
    present_text = (
        json.dumps({"backend": "whisper", "duration": 60.0, "model": "large-v3", "observer": "talk", "raw": "audio.flac"}, sort_keys=True)
        + "\n"
        + json.dumps({"sentence_id": 1, "speaker": "william_shakespeare", "start": "09:10:00", "text": "Good morrow."}, sort_keys=True)
        + "\n"
    )
    (present_dir / "audio.jsonl").write_text(present_text, encoding="utf-8")

    # 2. Segment WITHOUT audio.flac drops `raw` while keeping turn lines intact.
    absent_dir = journal / "chronicle" / "20250329" / "talk" / "121000_600"
    absent_dir.mkdir(parents=True, exist_ok=True)
    absent_turn = json.dumps({"sentence_id": 1, "speaker": "joan_shakespeare", "start": "12:10:00", "text": "Pass the bread."}, sort_keys=True) + "\n"
    (absent_dir / "audio.jsonl").write_text(
        json.dumps({"backend": "whisper", "duration": 600.0, "model": "large-v3", "observer": "talk", "raw": "audio.flac"}, sort_keys=True) + "\n" + absent_turn,
        encoding="utf-8",
    )

    # 3. `possible_names.json` target segment without audio.flac gets its source sha256 refreshed.
    pn_dir = journal / "chronicle" / "20251206" / "talk" / "170500_720"
    (pn_dir / "talents").mkdir(parents=True, exist_ok=True)
    pn_lines = [
        {"backend": "whisper", "duration": 720.0, "model": "large-v3", "observer": "talk", "raw": "audio.flac"},
        {"sentence_id": 6, "speaker": "william_shakespeare", "start": "17:06:00", "text": "Ask Humphrey for the reckoning."},
        {"sentence_id": 10, "speaker": "william_shakespeare", "start": "17:08:00", "text": "A church hat sat on the bench."},
    ]
    (pn_dir / "audio.jsonl").write_text(
        "".join(json.dumps(ln, sort_keys=True) + "\n" for ln in pn_lines),
        encoding="utf-8",
    )
    (pn_dir / "talents" / "possible_names.json").write_text(json.dumps({"stale": True}) + "\n", encoding="utf-8")

    first = converter.strip_missing_audio_raw(journal, SOLSTONE_REPO)
    assert first["updated"] == 2
    assert first["by_stream"] == {"talk": 2}
    assert first["kept_with_raw"] == 1
    assert first["possible_names_refreshed"] is True

    assert (present_dir / "audio.jsonl").read_text(encoding="utf-8") == present_text
    absent_after = (absent_dir / "audio.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    assert "raw" not in json.loads(absent_after[0])
    assert absent_after[1] == absent_turn

    pn_audio_bytes = (pn_dir / "audio.jsonl").read_bytes()
    assert "raw" not in json.loads(pn_audio_bytes.splitlines()[0])
    pn_sidecar = json.loads((pn_dir / "talents" / "possible_names.json").read_text(encoding="utf-8"))
    assert pn_sidecar["source"]["sha256"] == hashlib.sha256(pn_audio_bytes).hexdigest()
    assert len(pn_sidecar["entries"]) == 2

    second = converter.strip_missing_audio_raw(journal, SOLSTONE_REPO)
    assert second["updated"] == 0
    assert second["kept_with_raw"] == 1
    assert second["already_clean"] == 2
    assert second["possible_names_refreshed"] is False


def test_built_journal_audio_headers_match_present_recordings() -> None:
    """Every `audio.jsonl` in `build/journal/` names `raw` iff that recording file exists on disk."""
    import hashlib

    chronicle = BACKDROP_BUILD_DIR / "chronicle"
    if not chronicle.is_dir():
        pytest.skip("build/journal/chronicle not built")

    with_raw = 0
    without_raw = 0
    for audio_path in sorted(chronicle.glob("*/*/*/audio.jsonl")):
        header = json.loads(audio_path.read_text(encoding="utf-8").splitlines()[0])
        has_flac = (audio_path.parent / "audio.flac").is_file()
        if has_flac:
            assert header.get("raw") == "audio.flac", f"Missing raw header on recorded segment {audio_path}"
            with_raw += 1
        else:
            assert "raw" not in header, f"Stale raw header on unrecorded segment {audio_path}"
            without_raw += 1

    assert with_raw == 299
    assert without_raw == 776

    pn_seg = chronicle / "20251206" / "talk" / "170500_720"
    pn_sidecar = json.loads((pn_seg / "talents" / "possible_names.json").read_text(encoding="utf-8"))
    assert pn_sidecar["source"]["sha256"] == hashlib.sha256((pn_seg / "audio.jsonl").read_bytes()).hexdigest()
