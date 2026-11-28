"""Offline tests — everything that does not need a network or a session.

    python3 -m pytest test_ig_saved.py -q
    python3 test_ig_saved.py            # no pytest required
"""

from __future__ import annotations

import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from ig_saved import db  # noqa: E402
from ig_saved.config import Config  # noqa: E402
from ig_saved.normalize import (  # noqa: E402
    MediaRef,
    Post,
    from_apify,
    from_private_media,
    parse_collection_url,
    shortcode_from_url,
    shortcode_to_pk,
    walk_export,
)
from ig_saved.sources.export import iter_export  # noqa: E402

_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _pk_to_shortcode(pk: int) -> str:
    """Inverse of shortcode_to_pk, for round-trip checking only."""
    out = ""
    while pk:
        pk, rem = divmod(pk, 64)
        out = _B64[rem] + out
    return out or "A"


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------


def test_parse_collection_url():
    url = "https://www.instagram.com/tolis/saved/japan/18075071974439078/"
    assert parse_collection_url(url) == ("tolis", "japan", "18075071974439078")


def test_parse_collection_url_bare_id():
    assert parse_collection_url("18075071974439078") == (None, None, "18075071974439078")


def test_parse_collection_url_rejects_post_url():
    assert parse_collection_url("https://www.instagram.com/p/ABC123/") is None


def test_shortcode_from_url_variants():
    cases = {
        "https://www.instagram.com/p/CqxU1FzL0Dg/": "CqxU1FzL0Dg",
        "https://instagram.com/reel/Cx-9_aBcDeF/?igshid=1": "Cx-9_aBcDeF",
        "https://www.instagram.com/tolis/reel/Cz1234abcd/": "Cz1234abcd",
        "https://www.instagram.com/tv/CyAbCdEfGh/": "CyAbCdEfGh",
    }
    for url, expected in cases.items():
        assert shortcode_from_url(url) == expected, url


def test_shortcode_from_url_ignores_profiles():
    assert shortcode_from_url("https://www.instagram.com/tolis/") is None


# ---------------------------------------------------------------------------
# shortcode <-> pk
# ---------------------------------------------------------------------------


def test_shortcode_to_pk_known_small():
    assert shortcode_to_pk("A") == 0
    assert shortcode_to_pk("B") == 1
    assert shortcode_to_pk("BA") == 64


def test_shortcode_to_pk_roundtrip():
    for pk in (1, 63, 64, 12345678901234567, 3_000_000_000_000_000_000):
        assert shortcode_to_pk(_pk_to_shortcode(pk)) == pk


def test_shortcode_to_pk_rejects_bad_chars():
    assert shortcode_to_pk("!!!") is None
    assert shortcode_to_pk("") is None


def test_shortcode_to_pk_ignores_carousel_suffix():
    # Anything past 11 chars addresses a child, not the post.
    assert shortcode_to_pk("CqxU1FzL0Dg") == shortcode_to_pk("CqxU1FzL0DgXXXX")


# ---------------------------------------------------------------------------
# export parsing
# ---------------------------------------------------------------------------

EXPORT_BLOB = {
    "saved_saved_media": [
        {
            "title": "kyoto_eats",
            "string_map_data": {
                "Saved on": {
                    "href": "https://www.instagram.com/p/CqxU1FzL0Dg/",
                    "timestamp": 1699999999,
                }
            },
        },
        {
            "title": "tokyo_walks",
            "string_map_data": {
                "Saved on": {
                    "href": "https://www.instagram.com/reel/Cx-9_aBcDeF/",
                    "timestamp": 1700000000,
                }
            },
        },
    ]
}


def test_walk_export_extracts_posts():
    posts = list(walk_export(EXPORT_BLOB))
    assert len(posts) == 2
    first = posts[0]
    assert first.shortcode == "CqxU1FzL0Dg"
    assert first.author_username == "kyoto_eats"
    assert first.saved_at == 1699999999
    assert first.url == "https://www.instagram.com/p/CqxU1FzL0Dg/"
    assert first.source == "export"


def test_walk_export_survives_renamed_keys():
    """Meta reshapes this file; the walker keys off href, not the layout."""
    mutated = {
        "some_new_wrapper": {
            "entries": [
                {
                    "title": "kyoto_eats",
                    "totally_new_name": {
                        "Bookmarked at": {
                            "href": "https://www.instagram.com/p/CqxU1FzL0Dg/",
                            "timestamp": 1699999999,
                        }
                    },
                }
            ]
        }
    }
    posts = list(walk_export(mutated))
    assert len(posts) == 1
    assert posts[0].author_username == "kyoto_eats"


def test_walk_export_ignores_non_post_hrefs():
    blob = {"x": [{"title": "a", "d": {"k": {"href": "https://example.com/p/x/"}}}]}
    assert list(walk_export(blob)) == []


COLLECTIONS_BLOB = {
    "saved_saved_collections": [
        {"title": "japan", "string_map_data": {"Name": {"value": "japan"}}},
        {
            "title": "japan",
            "string_map_data": {
                "Added on": {
                    "href": "https://www.instagram.com/p/CzAbCdEfGhI/",
                    "timestamp": 1700000500,
                }
            },
        },
    ]
}


def test_collections_file_titles_are_collections_not_authors():
    posts = list(walk_export(COLLECTIONS_BLOB, titles_are_collections=True))
    assert len(posts) == 1
    assert posts[0].collection == "japan"
    assert posts[0].author_username is None  # 'japan' is not a person


def test_export_merges_author_and_collection_for_the_same_post():
    """A post can be in both files; each contributes the half the other lacks."""
    shared = "https://www.instagram.com/p/CqxU1FzL0Dg/"
    posts_file = {
        "saved_saved_media": [
            {"title": "kyoto_eats",
             "string_map_data": {"Saved on": {"href": shared, "timestamp": 1}}}
        ]
    }
    collections_file = {
        "saved_saved_collections": [
            {"title": "japan",
             "string_map_data": {"Added on": {"href": shared, "timestamp": 2}}}
        ]
    }
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, walk_export(posts_file))
        db.upsert_posts(conn, walk_export(collections_file,
                                          titles_are_collections=True))
        row = conn.execute("SELECT * FROM posts").fetchone()
        assert row["author_username"] == "kyoto_eats"
        assert row["collection"] == "japan"


def test_iter_export_labels_collections_correctly():
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "export.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("saved/saved_posts.json", json.dumps(EXPORT_BLOB))
            zf.writestr("saved/saved_collections.json", json.dumps(COLLECTIONS_BLOB))
        by_code = {p.shortcode: p for p in iter_export(archive)}

    assert by_code["CqxU1FzL0Dg"].author_username == "kyoto_eats"
    assert by_code["CqxU1FzL0Dg"].collection is None
    assert by_code["CzAbCdEfGhI"].collection == "japan"
    assert by_code["CzAbCdEfGhI"].author_username is None


def test_iter_export_reads_zip():
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "instagram-export.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr(
                "your_instagram_activity/saved/saved_posts.json",
                json.dumps(EXPORT_BLOB),
            )
            zf.writestr("personal_information/profile.json", "{}")
        posts = list(iter_export(archive))
    assert {p.shortcode for p in posts} == {"CqxU1FzL0Dg", "Cx-9_aBcDeF"}


def test_iter_export_reports_missing_saved_file():
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "empty.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("personal_information/profile.json", "{}")
        try:
            list(iter_export(archive))
        except LookupError as exc:
            assert "index --source browser" in str(exc)
        else:
            raise AssertionError("expected LookupError")


# ---------------------------------------------------------------------------
# private API normalisation
# ---------------------------------------------------------------------------

PRIVATE_CAROUSEL = {
    "media": {
        "code": "CqxU1FzL0Dg",
        "pk": 3000000000000000000,
        "taken_at": 1699000000,
        "media_type": 8,
        "product_type": "carousel_container",
        "like_count": 12,
        "comment_count": 3,
        "caption": {"text": "Kyoto in November"},
        "user": {"username": "kyoto_eats", "full_name": "Kyoto Eats"},
        "carousel_media": [
            {
                "image_versions2": {
                    "candidates": [{"url": "https://cdn/img0.jpg", "width": 1080,
                                    "height": 1350}]
                }
            },
            {
                "video_versions": [
                    {"url": "https://cdn/vid1.mp4", "width": 720, "height": 1280}
                ]
            },
        ],
    }
}


def test_from_private_media_unwraps_and_maps():
    post = from_private_media(PRIVATE_CAROUSEL, collection="japan")
    assert post.shortcode == "CqxU1FzL0Dg"
    assert post.caption == "Kyoto in November"
    assert post.author_username == "kyoto_eats"
    assert post.media_type == "carousel"
    assert post.collection == "japan"
    assert [m.kind for m in post.media] == ["image", "video"]
    assert post.media[1].remote_url == "https://cdn/vid1.mp4"


def test_from_private_media_single_video():
    post = from_private_media(
        {
            "code": "Cx-9_aBcDeF",
            "media_type": 2,
            "user": {"username": "tokyo_walks"},
            "video_versions": [{"url": "https://cdn/v.mp4"}],
        }
    )
    assert post.media_type == "video"
    assert len(post.media) == 1
    assert post.media[0].kind == "video"


def test_from_private_media_requires_code():
    assert from_private_media({"pk": 1}) is None


# ---------------------------------------------------------------------------
# Apify normalisation
# ---------------------------------------------------------------------------


def test_from_apify_camel_case():
    post = from_apify(
        {
            "shortCode": "CqxU1FzL0Dg",
            "url": "https://www.instagram.com/p/CqxU1FzL0Dg/",
            "caption": "Kyoto in November",
            "ownerUsername": "kyoto_eats",
            "type": "Video",
            "videoUrl": "https://cdn/v.mp4",
            "likesCount": 12,
            "timestamp": "2023-11-14T12:00:00.000Z",
        }
    )
    assert post.shortcode == "CqxU1FzL0Dg"
    assert post.media_type == "video"
    assert post.media[0].remote_url == "https://cdn/v.mp4"
    assert post.like_count == 12
    assert post.taken_at == 1699963200


def test_from_apify_alternate_spellings():
    post = from_apify(
        {
            "url": "https://www.instagram.com/p/Cx-9_aBcDeF/",
            "text": "alt caption field",
            "username": "tokyo_walks",
            "display_url": "https://cdn/i.jpg",
        }
    )
    assert post.shortcode == "Cx-9_aBcDeF"
    assert post.caption == "alt caption field"
    assert post.author_username == "tokyo_walks"
    assert post.media[0].kind == "image"


def test_from_apify_sidecar_children():
    post = from_apify(
        {
            "shortCode": "CqxU1FzL0Dg",
            "type": "Sidecar",
            "childPosts": [
                {"displayUrl": "https://cdn/0.jpg"},
                {"videoUrl": "https://cdn/1.mp4"},
            ],
        }
    )
    assert post.media_type == "carousel"
    assert [m.kind for m in post.media] == ["image", "video"]


def test_from_apify_unusable_record():
    assert from_apify({"caption": "no id anywhere"}) is None


# ---------------------------------------------------------------------------
# database
# ---------------------------------------------------------------------------


def _tmp_db(tmp: str):
    cfg = Config(root=Path(tmp))
    cfg.ensure_dirs()
    return db.connect(cfg.db_path)


def test_upsert_counts_new_and_updated():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        post = Post(shortcode="A1", url="https://www.instagram.com/p/A1/")
        assert db.upsert_posts(conn, [post]) == (1, 0)
        assert db.upsert_posts(conn, [post]) == (0, 1)


def test_hydration_never_blanks_indexed_fields():
    """Index gives saved_at; hydrate gives caption. Neither may erase the other."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(
            conn,
            [Post(shortcode="A1", url="u", saved_at=1700000000,
                  author_username="kyoto_eats", collection="japan",
                  source="export")],
        )
        db.upsert_posts(
            conn,
            [Post(shortcode="A1", url="u", caption="hydrated caption",
                  media=[MediaRef(0, "image", "https://cdn/i.jpg")],
                  source="apify")],
        )
        row = conn.execute("SELECT * FROM posts WHERE shortcode='A1'").fetchone()
        assert row["saved_at"] == 1700000000
        assert row["author_username"] == "kyoto_eats"
        assert row["collection"] == "japan"
        assert row["caption"] == "hydrated caption"
        assert row["hydrated_at"] is not None


def test_pending_hydration_excludes_hydrated():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="A1", url="u")])
        db.upsert_posts(conn, [Post(shortcode="A2", url="u", caption="done")])
        assert db.pending_hydration(conn) == ["A1"]


def test_media_rows_are_deduped_by_index():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        for url in ("https://cdn/old.jpg", "https://cdn/fresh.jpg"):
            db.upsert_posts(
                conn,
                [Post(shortcode="A1", url="u", media=[MediaRef(0, "image", url)])],
            )
        rows = list(conn.execute("SELECT remote_url FROM media WHERE shortcode='A1'"))
        assert len(rows) == 1
        assert rows[0]["remote_url"] == "https://cdn/fresh.jpg"


def test_pending_downloads_and_mark():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(
            conn,
            [Post(shortcode="A1", url="u",
                  media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
        )
        pending = db.pending_downloads(conn)
        assert len(pending) == 1
        db.mark_downloaded(conn, pending[0]["id"], "/tmp/v.mp4")
        assert db.pending_downloads(conn) == []


def test_transcripts_become_searchable():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(
            conn,
            [Post(shortcode="A1", url="https://www.instagram.com/p/A1/",
                  author_username="kyoto_eats", caption="no keyword here",
                  media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
        )
        media_id = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, media_id, "/tmp/v.mp4")
        db.save_transcript(
            conn, media_id=media_id, shortcode="A1",
            text="the best tonkotsu ramen in Fukuoka",
            segments=[{"start": 0.0, "end": 2.0, "text": "the best tonkotsu ramen"}],
            language="en", model="faster-whisper:small",
        )
        db.reindex(conn)

        assert [r["shortcode"] for r in db.search(conn, "tonkotsu")] == ["A1"]
        assert db.search(conn, "kyoto_eats")  # author is indexed too
        assert db.search(conn, "nonexistentterm") == []


def test_pending_transcripts_only_downloaded_videos():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(
            conn,
            [
                Post(shortcode="V1", url="u",
                     media=[MediaRef(0, "video", "https://cdn/v.mp4")]),
                Post(shortcode="I1", url="u",
                     media=[MediaRef(0, "image", "https://cdn/i.jpg")]),
            ],
        )
        assert db.pending_transcripts(conn) == []  # nothing downloaded yet

        for row in db.pending_downloads(conn):
            db.mark_downloaded(conn, row["id"], f"/tmp/{row['shortcode']}")

        pending = db.pending_transcripts(conn)
        assert [r["shortcode"] for r in pending] == ["V1"]  # images excluded


def test_stats_shape():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="A1", url="u", collection="japan")])
        s = db.stats(conn)
        assert s["posts"] == 1 and s["collections"] == 1


# ---------------------------------------------------------------------------
# transcription plumbing
#
# The model itself is third-party; what needs testing is everything around it —
# backend selection, which media get picked up, and the write into FTS.
# ---------------------------------------------------------------------------


def _stub_backend(segments, language="en"):
    from ig_saved import transcribe as t

    calls = []

    def fake(path):
        calls.append(path)
        return segments, language

    t._BACKEND = ("stub-whisper", fake)
    return t, calls


def test_transcribe_writes_rows_and_indexes_them():
    from ig_saved.config import Config as Cfg

    t, calls = _stub_backend(
        [{"start": 0.0, "end": 2.0, "text": "the best tonkotsu in Fukuoka"},
         {"start": 2.0, "end": 4.0, "text": "open until midnight"}]
    )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="V1", url="https://www.instagram.com/p/V1/",
                      caption="no keyword in the caption",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
            )
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"not really a video")
            media_id = db.pending_downloads(conn)[0]["id"]
            db.mark_downloaded(conn, media_id, str(video))

            counts = t.transcribe_all(conn, cfg)
            assert counts["transcribed"] == 1, counts
            assert len(calls) == 1

            row = conn.execute("SELECT * FROM transcripts").fetchone()
            assert "tonkotsu" in row["text"]
            assert "midnight" in row["text"]
            assert json.loads(row["segments_json"])[0]["start"] == 0.0
            assert row["language"] == "en"

            db.reindex(conn)
            # Found by spoken words that appear nowhere in the caption.
            assert [r["shortcode"] for r in db.search(conn, "tonkotsu")] == ["V1"]
    finally:
        t._BACKEND = None


def test_transcribe_skips_missing_files_without_failing():
    from ig_saved.config import Config as Cfg

    t, calls = _stub_backend([{"start": 0, "end": 1, "text": "x"}])
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="V1", url="u",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
            )
            media_id = db.pending_downloads(conn)[0]["id"]
            db.mark_downloaded(conn, media_id, "/nonexistent/gone.mp4")

            counts = t.transcribe_all(conn, cfg)
            assert counts["skipped"] == 1
            assert counts["transcribed"] == counts["failed"] == 0
            assert calls == []  # the model was never invoked
    finally:
        t._BACKEND = None


def test_transcribe_survives_a_bad_video():
    from ig_saved.config import Config as Cfg
    from ig_saved import transcribe as t

    def explode(path):
        raise RuntimeError("could not decode audio")

    t._BACKEND = ("stub-whisper", explode)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="V1", url="u",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")]),
                 Post(shortcode="V2", url="u",
                      media=[MediaRef(0, "video", "https://cdn/w.mp4")])],
            )
            for row in db.pending_downloads(conn):
                path = Path(tmp) / f"{row['shortcode']}.mp4"
                path.write_bytes(b"x")
                db.mark_downloaded(conn, row["id"], str(path))

            counts = t.transcribe_all(conn, cfg)
            # One bad reel must not abort the rest of the archive.
            assert counts["failed"] == 2 and counts["transcribed"] == 0
    finally:
        t._BACKEND = None


def test_failed_transcript_is_not_retried_forever():
    """A reel that can never be transcribed must drop out of the queue.

    Regression: `DSTB7SvkyIi: tuple index out of range` was re-attempted on
    every run, which on a large archive burns model time indefinitely.
    """
    from ig_saved.config import Config as Cfg
    from ig_saved import transcribe as t

    def explode(path):
        raise IndexError("tuple index out of range")

    t._BACKEND = ("stub-whisper", explode)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="DSTB7SvkyIi", url="u",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
            )
            row = db.pending_downloads(conn)[0]
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"x")
            db.mark_downloaded(conn, row["id"], str(video))

            first = t.transcribe_all(conn, cfg)
            assert first["no_speech"] == 1, first
            assert first["failed"] == 0

            # Second run must not pick it up again.
            assert db.pending_transcripts(conn) == []
            assert t.transcribe_all(conn, cfg)["no_speech"] == 0

            # ...unless explicitly asked to retry real errors.
            conn.execute("UPDATE transcripts SET status = 'error'")
            conn.commit()
            assert len(db.pending_transcripts(conn, retry_failed=True)) == 1
    finally:
        t._BACKEND = None


def test_empty_transcript_is_recorded_as_no_speech():
    from ig_saved.config import Config as Cfg

    t, _ = _stub_backend([])  # model ran fine, found nothing to say
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="V1", url="u",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
            )
            row = db.pending_downloads(conn)[0]
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"x")
            db.mark_downloaded(conn, row["id"], str(video))

            counts = t.transcribe_all(conn, cfg)
            assert counts["no_speech"] == 1 and counts["transcribed"] == 0
            assert db.pending_transcripts(conn) == []
    finally:
        t._BACKEND = None


def test_transcribe_classifies_real_errors_separately():
    from ig_saved.config import Config as Cfg
    from ig_saved import transcribe as t

    assert t._classify(IndexError("tuple index out of range")) == "no_speech"
    assert t._classify(ValueError("cannot reshape array of size 0")) == "no_speech"
    assert t._classify(RuntimeError("CUDA out of memory")) == "error"


def test_missing_file_stays_pending():
    """An absent file may come back; it must not be written off."""
    from ig_saved.config import Config as Cfg

    t, _ = _stub_backend([{"start": 0, "end": 1, "text": "x"}])
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(
                conn,
                [Post(shortcode="V1", url="u",
                      media=[MediaRef(0, "video", "https://cdn/v.mp4")])],
            )
            row = db.pending_downloads(conn)[0]
            db.mark_downloaded(conn, row["id"], "/nonexistent/gone.mp4")

            assert t.transcribe_all(conn, cfg)["skipped"] == 1
            assert len(db.pending_transcripts(conn)) == 1  # still queued
    finally:
        t._BACKEND = None


def test_migration_adds_status_to_an_existing_database():
    """Their database already has data; the upgrade must be non-destructive."""
    import sqlite3 as sq

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "old.db"
        old = sq.connect(path)
        old.executescript(
            """
            CREATE TABLE transcripts (
                media_id      INTEGER PRIMARY KEY,
                shortcode     TEXT NOT NULL,
                text          TEXT,
                segments_json TEXT,
                language      TEXT,
                model         TEXT,
                created_at    INTEGER
            );
            INSERT INTO transcripts VALUES
                (1, 'V1', 'existing transcript', '[]', 'en', 'old-model', 123);
            """
        )
        old.commit()
        old.close()

        conn = db.connect(path)  # runs the migration
        row = conn.execute("SELECT * FROM transcripts").fetchone()
        assert row["text"] == "existing transcript"  # data preserved
        assert row["status"] == "ok"                 # backfilled

        # And the migration is idempotent.
        db.connect(path)
        assert conn.execute("SELECT count(*) c FROM transcripts").fetchone()["c"] == 1


def test_profile_lock_blocks_a_second_browser_command():
    from ig_saved.sources.browser import ProfileBusy, _ProfileLock

    with tempfile.TemporaryDirectory() as tmp:
        first = _ProfileLock(Path(tmp))
        first.acquire()
        try:
            second = _ProfileLock(Path(tmp))
            try:
                second.acquire()
            except ProfileBusy as exc:
                assert "one process per profile" in str(exc)
                assert "search" in str(exc)  # tells you what you can run
            else:
                raise AssertionError("second acquire should have failed")
        finally:
            first.release()

        # Once released, the profile is free again.
        third = _ProfileLock(Path(tmp))
        third.acquire()
        third.release()


# ---------------------------------------------------------------------------
# collection scoping
#
# The point of scoping is that a single-collection run can be measured without
# the rest of the archive bleeding into the numbers.
# ---------------------------------------------------------------------------

JAPAN_URL = "https://www.instagram.com/tolis/saved/japan/18075071974439078/"


def _two_collection_db(tmp):
    """One post in 'japan', one in 'sf', one uncollected."""
    from ig_saved.config import Config as Cfg

    cfg = Cfg(root=Path(tmp))
    cfg.ensure_dirs()
    conn = db.connect(cfg.db_path)
    db.upsert_posts(
        conn,
        [
            Post(shortcode="J1", url="https://www.instagram.com/p/J1/",
                 collection="japan", caption="kyoto ramen",
                 media=[MediaRef(0, "image", "https://cdn/j.jpg"),
                        MediaRef(1, "video", "https://cdn/j.mp4")]),
            Post(shortcode="S1", url="https://www.instagram.com/p/S1/",
                 collection="sf", caption="mission burrito",
                 media=[MediaRef(0, "video", "https://cdn/s.mp4")]),
            Post(shortcode="U1", url="https://www.instagram.com/p/U1/",
                 caption="uncollected ramen",
                 media=[MediaRef(0, "image", "https://cdn/u.jpg")]),
        ],
    )
    return cfg, conn


def test_post_in_two_collections_keeps_both():
    """Regression: indexing 'japan' relabelled posts already marked 'sf'.

    76 Japan posts included 15 already in SF; the single collection column
    meant SF silently lost them.
    """
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)

        db.upsert_posts(conn, [Post(shortcode="X1", url="u", collection="sf")])
        db.upsert_posts(conn, [Post(shortcode="X1", url="u", collection="japan")])

        assert db.stats(conn, "sf")["posts"] == 1      # not stolen
        assert db.stats(conn, "japan")["posts"] == 1   # and gained
        assert db.stats(conn)["posts"] == 1            # still one post
        assert db.stats(conn)["collections"] == 2


def test_overlap_counted_once_overall_but_in_each_collection():
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)

        # 2 sf-only, 3 shared, 1 japan-only.
        for code in ("A", "B", "S1", "S2", "S3"):
            db.upsert_posts(conn, [Post(shortcode=code, url="u", collection="sf")])
        for code in ("S1", "S2", "S3", "J"):
            db.upsert_posts(conn, [Post(shortcode=code, url="u",
                                        collection="japan")])

        assert db.stats(conn, "sf")["posts"] == 5
        assert db.stats(conn, "japan")["posts"] == 4
        assert db.stats(conn)["posts"] == 6  # union, not 9


def test_migration_seeds_join_table_from_existing_labels():
    import sqlite3 as sq

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "old.db"
        old = sq.connect(path)
        old.executescript(
            """
            CREATE TABLE posts (
                shortcode TEXT PRIMARY KEY, media_id TEXT, url TEXT NOT NULL,
                author_username TEXT, author_full_name TEXT, caption TEXT,
                taken_at INTEGER, saved_at INTEGER, media_type TEXT,
                product_type TEXT, like_count INTEGER, comment_count INTEGER,
                collection TEXT, source TEXT, indexed_at INTEGER,
                hydrated_at INTEGER, raw_json TEXT
            );
            INSERT INTO posts (shortcode, url, collection)
                VALUES ('J1', 'u', 'japan'), ('U1', 'u', NULL);
            """
        )
        old.commit()
        old.close()

        conn = db.connect(path)
        rows = list(conn.execute("SELECT * FROM post_collections"))
        assert len(rows) == 1 and rows[0]["collection"] == "japan"
        assert db.stats(conn, "japan")["posts"] == 1


def test_search_shows_every_collection_a_post_is_in():
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="X1", url="u", collection="sf",
                                    caption="ramen")])
        db.upsert_posts(conn, [Post(shortcode="X1", url="u",
                                    collection="japan")])
        db.reindex(conn)

        hit = db.search(conn, "ramen")[0]
        assert set(hit["collection"].split(", ")) == {"sf", "japan"}
        assert db.search(conn, "ramen", collection="sf")
        assert db.search(conn, "ramen", collection="japan")


# ---------------------------------------------------------------------------
# transcript quality
# ---------------------------------------------------------------------------


def test_hallucinated_transcripts_are_rejected():
    from ig_saved.transcribe import is_meaningful

    # Observed in the Japan run: 3 and 8 character results on music-only reels.
    assert not is_meaningful("")
    assert not is_meaningful("you")
    assert not is_meaningful("Thank you.")
    assert not is_meaningful("Thanks for watching!")
    assert not is_meaningful("ご視聴ありがとうございました")
    assert not is_meaningful("시청해주셔서 감사합니다")
    assert not is_meaningful("Subtitles by the Amara.org community")
    assert not is_meaningful("thank you thank you thank you thank you")


def test_real_transcripts_are_kept():
    from ig_saved.transcribe import is_meaningful

    assert is_meaningful("the best tonkotsu ramen in Fukuoka")
    assert is_meaningful("京都で一番美味しいラーメン屋さんです")
    assert is_meaningful("open until midnight, cash only")


def test_short_transcript_is_recorded_as_no_speech():
    from ig_saved.config import Config as Cfg

    t, _ = _stub_backend([{"start": 0, "end": 1, "text": "you"}])
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Cfg(root=Path(tmp))
            cfg.ensure_dirs()
            conn = db.connect(cfg.db_path)
            db.upsert_posts(conn, [Post(shortcode="V1", url="u",
                                        media=[MediaRef(0, "video", "u")])])
            row = db.pending_downloads(conn)[0]
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"x")
            db.mark_downloaded(conn, row["id"], str(video))

            counts = t.transcribe_all(conn, cfg)
            assert counts["no_speech"] == 1 and counts["transcribed"] == 0

            db.reindex(conn)
            assert db.search(conn, "you") == []  # never indexed
            # ...but the text is kept for inspection.
            assert conn.execute(
                "SELECT text FROM transcripts").fetchone()["text"] == "you"
    finally:
        t._BACKEND = None


def test_reclassify_cleans_existing_rows_without_a_model():
    from ig_saved.config import Config as Cfg
    from ig_saved import transcribe as t

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(
            conn,
            [Post(shortcode="V1", url="u", media=[MediaRef(0, "video", "a")]),
             Post(shortcode="V2", url="u", media=[MediaRef(0, "video", "b")])],
        )
        ids = {r["shortcode"]: r["id"] for r in db.pending_downloads(conn)}
        for code, mid in ids.items():
            db.mark_downloaded(conn, mid, f"/tmp/{code}")

        # Written before the filter existed: one junk, one real, both 'ok'.
        db.save_transcript(conn, media_id=ids["V1"], shortcode="V1",
                           text="Thank you.", segments=[], language="en",
                           model="m", status="ok")
        db.save_transcript(conn, media_id=ids["V2"], shortcode="V2",
                           text="the best tonkotsu ramen in Fukuoka",
                           segments=[], language="en", model="m", status="ok")

        moved = t.reclassify(conn)
        assert moved == {"demoted": 1, "promoted": 0}

        db.reindex(conn)
        assert [r["shortcode"] for r in db.search(conn, "tonkotsu")] == ["V2"]
        assert db.stats(conn)["transcripts"] == 1
        assert db.stats(conn)["untranscribable"] == 1

        # Idempotent.
        assert t.reclassify(conn) == {"demoted": 0, "promoted": 0}


def test_japanese_and_korean_are_searchable():
    """unicode61 indexed a whole CJK caption as one token and found nothing.

    Their reels are ja/ko-heavy, so this decides whether search works at all
    on most of the archive.
    """
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [
            Post(shortcode="JP", url="u", caption="東京ラーメン二郎 渋谷店 本日開店"),
            Post(shortcode="KR", url="u", caption="서울 맛집 추천 리스트"),
        ])
        db.reindex(conn)

        assert [r["shortcode"] for r in db.search(conn, "ラーメン")] == ["JP"]
        assert [r["shortcode"] for r in db.search(conn, "本日開店")] == ["JP"]
        assert [r["shortcode"] for r in db.search(conn, "리스트")] == ["KR"]
        # Two-character terms fall below trigram's minimum and take the
        # LIKE path instead — 東京 is the obvious query for this collection.
        assert [r["shortcode"] for r in db.search(conn, "東京")] == ["JP"]
        assert [r["shortcode"] for r in db.search(conn, "맛집")] == ["KR"]


def test_search_matches_inside_unspaced_ocr_text():
    """OCR on compressed video drops spaces; substring matching recovers it."""
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="R1", url="u",
                                    media=[MediaRef(0, "video", "u")])])
        media_id = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, media_id, "/tmp/v.mp4")
        db.save_ocr(conn, media_id=media_id, shortcode="R1",
                    text="ICHIRANSHIBUYA", lines=[{"t": 0, "text": "ICHIRANSHIBUYA"}],
                    frames=3, engine="stub")
        db.reindex(conn)

        assert [r["shortcode"] for r in db.search(conn, "ichiran")] == ["R1"]


def test_fts_is_rebuilt_when_the_tokenizer_changes():
    """A tokenizer swap keeps the same columns, so it needs its own check."""
    import sqlite3 as sq

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "old.db"
        old = sq.connect(path)
        old.execute(
            "CREATE VIRTUAL TABLE search USING fts5("
            "shortcode UNINDEXED, author, caption, transcript, screen_text, "
            "description, collection UNINDEXED, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        old.commit()
        old.close()

        conn = db.connect(path)  # must notice and rebuild
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='search'"
        ).fetchone()["sql"]
        assert "tokenize='trigram'" in sql
        assert "tokenize='unicode61" not in sql


def test_ocr_and_description_have_their_own_queues():
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(
            shortcode="P1", url="u", collection="japan",
            media=[MediaRef(0, "video", "a"), MediaRef(1, "image", "b")])])
        for row in db.pending_downloads(conn):
            db.mark_downloaded(conn, row["id"], f"/tmp/{row['idx']}")

        # OCR covers images too; description is videos only.
        assert len(db.pending_ocr(conn)) == 2
        assert len(db.pending_ocr(conn, include_images=False)) == 1
        assert len(db.pending_descriptions(conn)) == 1
        assert len(db.pending_ocr(conn, collection="japan")) == 2
        assert len(db.pending_ocr(conn, collection="sf")) == 0

        ids = [r["id"] for r in db.pending_ocr(conn)]
        db.save_ocr(conn, media_id=ids[0], shortcode="P1", text="x",
                    lines=[], frames=1, engine="stub")
        assert len(db.pending_ocr(conn)) == 1  # written rows leave the queue


def test_empty_ocr_is_recorded_so_it_is_not_rescanned():
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="P1", url="u",
                                    media=[MediaRef(0, "video", "a")])])
        row = db.pending_downloads(conn)[0]
        db.mark_downloaded(conn, row["id"], "/tmp/v.mp4")
        db.save_ocr(conn, media_id=row["id"], shortcode="P1", text="",
                    lines=[], frames=5, engine="stub", status="empty")

        assert db.pending_ocr(conn) == []
        db.reindex(conn)
        assert db.stats(conn)["screen_text"] == 0  # not counted as read


# ---------------------------------------------------------------------------
# extraction + report
# ---------------------------------------------------------------------------


def _entry_db(tmp):
    from ig_saved.config import Config as Cfg

    cfg = Cfg(root=Path(tmp))
    cfg.ensure_dirs()
    conn = db.connect(cfg.db_path)
    db.upsert_posts(conn, [
        Post(shortcode="J1", url="https://www.instagram.com/p/J1/",
             author_username="kyoto_eats", collection="japan",
             caption="best tonkotsu in Shibuya"),
        Post(shortcode="S1", url="https://www.instagram.com/p/S1/",
             collection="sf", caption="mission burrito"),
        Post(shortcode="N1", url="https://www.instagram.com/p/N1/"),  # nothing
    ])
    return cfg, conn


def _save(conn, shortcode, **over):
    payload = dict(
        title="Ichiran", category="restaurant", location="Shibuya",
        summary="Counter ramen.", highlights=["extra rich broth"],
        action="visit", practical="open late", confidence="high",
        needs_review=False, sources=["caption"], model="claude-opus-5",
        review_kind="none",
    )
    payload.update(over)
    db.save_entry(conn, shortcode=shortcode, **payload)


def test_pending_entries_needs_something_to_read():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        pending = {r["shortcode"] for r in db.pending_entries(conn)}
        assert pending == {"J1", "S1"}  # N1 has no caption or tracks

        _save(conn, "J1")
        assert [r["shortcode"] for r in db.pending_entries(conn)] == ["S1"]
        # --redo brings extracted posts back.
        assert {r["shortcode"] for r in db.pending_entries(conn, redo=True)} \
            == {"J1", "S1"}


def test_pending_entries_scoped_by_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        assert [r["shortcode"] for r in
                db.pending_entries(conn, collection="japan")] == ["J1"]


def test_entry_roundtrip_and_filters():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1")
        _save(conn, "S1", title="", category="cafe", confidence="low",
              needs_review=True, highlights=[])

        rows = db.entries(conn)
        assert len(rows) == 2
        assert json.loads(rows[0]["highlights"]) in (["extra rich broth"], [])

        assert [r["shortcode"] for r in db.entries(conn, category="cafe")] == ["S1"]
        assert [r["shortcode"] for r in db.entries(conn, needs_review=True)] == ["S1"]
        assert [r["shortcode"] for r in db.entries(conn, collection="japan")] == ["J1"]


def test_entry_upsert_replaces_not_duplicates():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="First")
        _save(conn, "J1", title="Second")
        rows = db.entries(conn)
        assert len(rows) == 1 and rows[0]["title"] == "Second"


def test_extract_evidence_labels_every_track():
    from ig_saved import extract as extract_mod

    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="J1", url="u",
                                    media=[MediaRef(0, "video", "u")])])
        media_id = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, media_id, "/tmp/v.mp4")
        db.save_transcript(conn, media_id=media_id, shortcode="J1",
                           text="the broth is incredible", segments=[],
                           language="en", model="m", status="ok")
        db.save_ocr(conn, media_id=media_id, shortcode="J1",
                    text="ICHIRAN SHIBUYA",
                    lines=[{"t": 1.0, "text": "ICHIRAN SHIBUYA"}],
                    frames=3, engine="stub")
        db.save_description(conn, media_id=media_id, shortcode="J1",
                            text="A narrow counter with wooden booths.",
                            model="m", frames=4)

        evidence, present = extract_mod._evidence(conn, "J1")
        for header in ("CAPTION:", "SPEECH:", "ON-SCREEN TEXT:", "FOOTAGE:"):
            assert header in evidence, header
        assert set(present) == {"caption", "voice", "screen_text", "description"}
        assert "ICHIRAN SHIBUYA" in evidence
        assert "@kyoto_eats" in evidence


def test_extract_schema_is_closed_and_enumerated():
    from ig_saved.extract import ACTIONS, CATEGORIES, SCHEMA

    assert SCHEMA["additionalProperties"] is False
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"])
    assert SCHEMA["properties"]["category"]["enum"] == CATEGORIES
    assert SCHEMA["properties"]["action"]["enum"] == ACTIONS


def test_extract_prompt_forbids_invention():
    from ig_saved.extract import SYSTEM

    lowered = SYSTEM.lower()
    assert "never invent" in lowered
    assert "leave the field empty" in lowered


def test_report_writes_all_three_formats():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1")
        _save(conn, "S1", title="Tartine", category="cafe", location="Mission",
              needs_review=True)

        out = Path(tmp) / "report"
        written = report_mod.build(conn, cfg, out)
        assert written["count"] == 2
        for kind in ("html", "csv", "md"):
            assert written[kind].exists(), kind

        page = written["html"].read_text()
        assert "Ichiran" in page and "Tartine" in page
        assert 'data-review="1"' in page       # the flag reaches the markup
        assert "All categories" in page        # filters rendered

        csv_text = written["csv"].read_text()
        assert "Tartine" in csv_text and "restaurant" in csv_text

        markdown = written["md"].read_text()
        assert "## Restaurant (1)" in markdown
        assert "](https://www.instagram.com/p/J1/)" in markdown


def test_report_scopes_to_one_collection():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1")
        _save(conn, "S1", category="cafe")

        written = report_mod.build(conn, cfg, Path(tmp) / "jp",
                                   collection="japan")
        assert written["count"] == 1
        assert "Tartine" not in written["html"].read_text()


def test_report_escapes_html_in_extracted_text():
    """Extracted fields come from captions — never trust them as markup."""
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="<script>alert(1)</script>",
              summary="a & b <b>bold</b>")
        written = report_mod.build(conn, cfg, Path(tmp) / "r",
                                   formats=("html",))
        page = written["html"].read_text()
        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;" in page
        assert "a &amp; b" in page


def test_report_returns_nothing_when_no_entries():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        assert report_mod.build(conn, cfg, Path(tmp) / "r") == {}


def test_collection_name_resolves_from_url():
    from ig_saved.cli import _collection_name

    assert _collection_name(JAPAN_URL) == "japan"
    assert _collection_name("japan") == "japan"
    assert _collection_name("18075071974439078") == "18075071974439078"
    assert _collection_name(None) is None


def test_pending_downloads_scoped_to_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _two_collection_db(tmp)
        assert len(db.pending_downloads(conn)) == 4  # everything
        japan = db.pending_downloads(conn, collection="japan")
        assert {r["shortcode"] for r in japan} == {"J1"}
        assert len(japan) == 2  # both of J1's files


def test_pending_transcripts_scoped_to_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _two_collection_db(tmp)
        for row in db.pending_downloads(conn):
            db.mark_downloaded(conn, row["id"], f"/tmp/{row['shortcode']}-{row['idx']}")

        assert len(db.pending_transcripts(conn)) == 2  # J1 video + S1 video
        japan = db.pending_transcripts(conn, collection="japan")
        assert [r["shortcode"] for r in japan] == ["J1"]


def test_stats_scoped_to_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _two_collection_db(tmp)
        overall = db.stats(conn)
        japan = db.stats(conn, "japan")

        assert overall["posts"] == 3 and japan["posts"] == 1
        assert overall["media"] == 4 and japan["media"] == 2
        assert overall["videos"] == 2 and japan["videos"] == 1


def test_search_scoped_to_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _two_collection_db(tmp)
        db.reindex(conn)

        # 'ramen' appears in japan and in an uncollected post.
        assert {r["shortcode"] for r in db.search(conn, "ramen")} == {"J1", "U1"}
        assert [r["shortcode"] for r in db.search(conn, "ramen",
                                                  collection="japan")] == ["J1"]
        assert db.search(conn, "burrito", collection="japan") == []


def test_scoped_download_leaves_other_collections_alone():
    from ig_saved import media as media_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _two_collection_db(tmp)
        # Mark only japan's files as downloaded, as a scoped run would.
        for row in db.pending_downloads(conn, collection="japan"):
            db.mark_downloaded(conn, row["id"], f"/tmp/{row['shortcode']}")

        assert db.pending_downloads(conn, collection="japan") == []
        assert len(db.pending_downloads(conn)) == 2  # sf + uncollected untouched
        assert db.stats(conn, "japan")["downloaded"] == 2
        assert db.stats(conn)["downloaded"] == 2


def test_cli_wires_collection_through_every_stage():
    from ig_saved.cli import build_parser, _collection_name

    parser = build_parser()
    for command in ("media", "transcribe", "stats"):
        args = parser.parse_args([command, "--collection", JAPAN_URL])
        assert _collection_name(args.collection) == "japan", command

    args = parser.parse_args(["search", "ramen", "--collection", JAPAN_URL])
    assert _collection_name(args.collection) == "japan"


def test_doctor_runs_and_reports():
    from ig_saved import doctor
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        code = doctor.run(cfg)
        assert code in (0, 1)  # depends on the host, but must not raise


# ---------------------------------------------------------------------------
# Apify input building
# ---------------------------------------------------------------------------


def test_apify_input_object_vs_string_style():
    from ig_saved.hydrate.apify import build_input

    cfg = Config()
    cfg.apify_url_field = "startUrls"
    payload = build_input(cfg, ["https://www.instagram.com/p/A1/"])
    assert payload["startUrls"] == [{"url": "https://www.instagram.com/p/A1/"}]

    cfg.apify_url_field = "directUrls"
    payload = build_input(cfg, ["https://www.instagram.com/p/A1/"])
    assert payload["directUrls"] == ["https://www.instagram.com/p/A1/"]


def test_apify_actor_path_uses_tilde():
    from ig_saved.hydrate.apify import _actor_path

    assert _actor_path("patient_discovery/instagram-posts") == (
        "patient_discovery~instagram-posts"
    )


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def test_cli_parses_the_test_collection_url():
    from ig_saved.cli import build_parser

    args = build_parser().parse_args(
        ["index", "--source", "browser", "--collection",
         "https://www.instagram.com/tolis/saved/japan/18075071974439078/"]
    )
    assert args.source == "browser"
    assert parse_collection_url(args.collection)[2] == "18075071974439078"


def test_cli_subcommands_exist():
    from ig_saved.cli import build_parser

    parser = build_parser()
    for command in ("login", "collections", "index", "hydrate", "media",
                    "transcribe", "search", "stats", "dump", "sync"):
        assert parser.parse_args([command] if command != "search"
                                 else [command, "q"])


def test_search_never_returns_a_stale_empty_index():
    """Regression: only the CLI called reindex, so any other writer left the
    index empty — indistinguishable from "no matches"."""
    from ig_saved.config import Config as Cfg

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)

        db.upsert_posts(conn, [Post(shortcode="A", url="u",
                                    caption="tonkotsu ramen")])
        assert [r["shortcode"] for r in db.search(conn, "tonkotsu")] == ["A"]

        # Same second as the reindex above — a timestamp watermark misses this.
        db.upsert_posts(conn, [Post(shortcode="B", url="u", caption="gyoza")])
        assert [r["shortcode"] for r in db.search(conn, "gyoza")] == ["B"]

        db.upsert_posts(conn, [Post(shortcode="A", url="u",
                                    media=[MediaRef(0, "video", "x")])])
        mid = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, mid, "/tmp/v.mp4")
        db.save_transcript(conn, media_id=mid, shortcode="A",
                           text="open past midnight", segments=[],
                           language="en", model="m")
        assert [r["shortcode"] for r in db.search(conn, "midnight")] == ["A"]

        db.save_ocr(conn, media_id=mid, shortcode="A", text="ICHIRAN SHIBUYA",
                    lines=[], frames=1, engine="e")
        assert [r["shortcode"] for r in db.search(conn, "ichiran")] == ["A"]

        assert db._index_is_stale(conn) is False
        assert db.ensure_fresh_index(conn) is False  # no needless rebuilds


def test_ocr_dedupe_collapses_engine_jitter():
    """266 lines from 178 frames: the same caption read slightly differently
    each frame, none a substring of another."""
    from ig_saved.ocr import dedupe

    jitter = ["ICHIRAN SHIBUYA", "ICHlRAN SHIBUYA", "1CHIRAN SHIBUYA",
              "ICHIRAN SHIBUYA.", "ICHIRAN  SHIBUYA",
              "OPEN UNTIL MIDNIGHT", "OPEN UNTIL MIDNlGHT",
              "0PEN UNTIL MIDNIGHT"]
    assert len(dedupe(jitter)) == 2


def test_ocr_dedupe_keeps_genuinely_different_names():
    """Over-collapsing would merge distinct restaurants into one."""
    from ig_saved.ocr import dedupe

    distinct = ["Ichiran Shibuya", "Ippudo Shibuya", "Afuri Harajuku",
                "Tsuta Sugamo", "Menya Saimi", "Ramen Jiro Mita"]
    assert len(dedupe(distinct)) == len(distinct)


def test_ocr_dedupe_still_collapses_partial_reveals():
    from ig_saved.ocr import dedupe

    assert dedupe(["Tokyo Ram", "Tokyo Ramen", "Tokyo Ramen"]) == ["Tokyo Ramen"]


def test_ocr_reclean_fixes_rows_written_before_the_fuzzy_pass():
    from ig_saved.config import Config as Cfg
    from ig_saved import ocr as ocr_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="R", url="u",
                                    media=[MediaRef(0, "video", "x")])])
        mid = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, mid, "/tmp/v.mp4")

        bloated = []
        for i in range(40):
            bloated.append({"t": float(i), "text":
                            ["ICHIRAN SHIBUYA", "ICHlRAN SHIBUYA",
                             "1CHIRAN SHIBUYA", "ICHIRAN SHIBUYA."][i % 4]})
        db.save_ocr(conn, media_id=mid, shortcode="R", text="x",
                    lines=bloated, frames=178, engine="rapidocr")

        moved = ocr_mod.reclean(conn)
        assert moved["files"] == 1
        assert moved["lines_removed"] == 39

        stored = json.loads(conn.execute(
            "SELECT lines_json FROM ocr").fetchone()["lines_json"])
        assert len(stored) == 1
        assert [r["shortcode"] for r in db.search(conn, "ichiran")] == ["R"]

        # Idempotent.
        assert ocr_mod.reclean(conn)["lines_removed"] == 0


def test_extract_dedupes_screen_text_before_sending():
    """Existing rows benefit without re-running the 13-minute OCR pass."""
    from ig_saved.config import Config as Cfg
    from ig_saved import extract as extract_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="R", url="u", caption="c",
                                    media=[MediaRef(0, "video", "x")])])
        mid = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, mid, "/tmp/v.mp4")
        db.save_ocr(conn, media_id=mid, shortcode="R", text="x",
                    lines=[{"t": float(i), "text": v} for i, v in enumerate(
                        ["ICHIRAN SHIBUYA", "ICHlRAN SHIBUYA",
                         "1CHIRAN SHIBUYA"] * 10)],
                    frames=30, engine="rapidocr")

        evidence, present = extract_mod._evidence(conn, "R")
        block = evidence.split("ON-SCREEN TEXT:\n", 1)[1]
        assert len(block.strip().splitlines()) == 1, block
        assert present["screen_text"]


def test_review_reason_survives_the_roundtrip():
    """A flag with no reason is not actionable — 14 entries came back flagged
    with nothing saying why."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1", needs_review=True, confidence="low",
              review_reason="name legible but no city stated")
        row = db.entries(conn)[0]
        assert row["review_reason"] == "name legible but no city stated"
        assert row["needs_review"] == 1


def test_only_flagged_requeues_just_the_flagged_entries():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1", needs_review=True, review_reason="thin")
        _save(conn, "S1", needs_review=False)

        assert db.pending_entries(conn) == []          # both extracted
        flagged = db.pending_entries(conn, only_flagged=True)
        assert [r["shortcode"] for r in flagged] == ["J1"]
        # ...and --redo still means everything.
        assert len(db.pending_entries(conn, redo=True)) == 2


def test_entries_migrate_without_review_reason():
    """Their database already holds 76 entries written before the column."""
    import sqlite3 as sq

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "old.db"
        old = sq.connect(path)
        old.executescript("""
            CREATE TABLE entries (
                shortcode TEXT PRIMARY KEY, title TEXT, category TEXT,
                location TEXT, summary TEXT, highlights TEXT, action TEXT,
                practical TEXT, confidence TEXT,
                needs_review INTEGER NOT NULL DEFAULT 0,
                sources TEXT, model TEXT, created_at INTEGER
            );
            INSERT INTO entries (shortcode, title, needs_review)
                VALUES ('J1', 'Ichiran', 1);
        """)
        old.commit(); old.close()

        conn = db.connect(path)
        row = conn.execute("SELECT * FROM entries").fetchone()
        assert row["title"] == "Ichiran"        # preserved
        assert row["review_reason"] is None     # added, empty


def test_region_groups_neighbourhoods_and_exposes_outliers():
    """A saved collection is a folder, not a promise about geography:
    Izakaya Full Moon (Ojai, California) sat in the japan collection."""
    from ig_saved.report import region_of

    assert region_of("Shibuya, Tokyo") == "Tokyo"
    assert region_of("Otemachi, Tokyo") == "Tokyo"
    assert region_of("Ojai, California") == "California"
    assert region_of("Seoul") == "Seoul"
    assert region_of(None) == ""


def test_report_offers_a_region_filter_and_shows_why_flagged():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="Ichiran", location="Shibuya, Tokyo")
        _save(conn, "S1", title="Izakaya Full Moon",
              location="Ojai, California", needs_review=True,
              review_reason="named, but not in Japan")

        written = report_mod.build(conn, cfg, Path(tmp) / "r")
        page = written["html"].read_text()
        assert 'data-region="Tokyo"' in page
        assert 'data-region="California"' in page   # the outlier is filterable
        assert "Any city" in page                   # region dropdown rendered
        assert "named, but not in Japan" in page    # reason is visible

        csv_text = written["csv"].read_text()
        assert "region" in csv_text.splitlines()[0]
        assert "California" in csv_text


def test_doctor_finds_an_ant_profile_with_no_env_var():
    """Regression: doctor reported "no ANTHROPIC_API_KEY" against a working
    `ant auth login` profile, and its suggested fix did not clear the flag."""
    import os

    from ig_saved.doctor import _anthropic_credentials

    saved = {k: os.environ.get(k) for k in
             ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
              "HOME", "XDG_CONFIG_HOME")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                        "ANTHROPIC_PROFILE", "XDG_CONFIG_HOME"):
                os.environ.pop(key, None)
            os.environ["HOME"] = tmp

            assert _anthropic_credentials()[0] is False

            creds = Path(tmp) / ".config/anthropic/credentials"
            creds.mkdir(parents=True)
            (creds / "default.json").write_text("{}")
            available, detail = _anthropic_credentials()
            assert available is True
            assert "default" in detail

            os.environ["ANTHROPIC_API_KEY"] = "sk-test"
            assert _anthropic_credentials() == (True, "ANTHROPIC_API_KEY set")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_doctor_does_not_claim_everything_is_present_when_it_is_not():
    """It printed "Everything needed is present" with a missing OCR engine
    listed directly above — which is how a run got as far as failing."""
    from ig_saved.doctor import OK, WARN, Report

    report = Report()
    report.add(OK, "python", "3.12")
    report.add(WARN, "on-screen text", "no OCR engine",
               fix="pip install rapidocr-onnxruntime", stage="ocr")

    import io
    import contextlib

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = report.render()
    text = out.getvalue()

    assert code == 0                       # absent-but-optional is not a blocker
    assert "Everything needed is present" not in text
    assert "cannot run: ocr" in text
    assert "pip install rapidocr-onnxruntime" in text


def test_doctor_still_says_all_clear_when_it_really_is():
    from ig_saved.doctor import OK, Report

    import contextlib
    import io

    report = Report()
    report.add(OK, "python", "3.12")
    report.add(OK, "on-screen text", "rapidocr", stage="ocr")

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert report.render() == 0
    assert "Everything needed is present" in out.getvalue()


def _ocr_fixture(tmp):
    """Two posts, both already OCR'd; one has a flagged entry."""
    from ig_saved.config import Config as Cfg

    cfg = Cfg(root=Path(tmp))
    cfg.ensure_dirs()
    conn = db.connect(cfg.db_path)
    for code in ("FLAG", "FINE"):
        db.upsert_posts(conn, [Post(shortcode=code, url="u", collection="japan",
                                    caption="x",
                                    media=[MediaRef(0, "video", "v")])])
    for row in db.pending_downloads(conn):
        db.mark_downloaded(conn, row["id"], "/tmp/v.mp4")
    for row in db.pending_ocr(conn):
        db.save_ocr(conn, media_id=row["id"], shortcode=row["shortcode"],
                    text="garbled", lines=[], frames=6, engine="rapidocr")

    common = dict(category="restaurant", summary="s", highlights=[],
                  action="visit", practical="", sources=[], model="m")
    db.save_entry(conn, shortcode="FLAG", title="", location="",
                  confidence="low", needs_review=True,
                  review_reason="name garbled", **common)
    db.save_entry(conn, shortcode="FINE", title="Ok", location="Tokyo",
                  confidence="high", needs_review=False, review_reason="",
                  **common)
    return cfg, conn


def test_ocr_redo_re_reads_media_that_already_has_a_row():
    """A garbled read is stored just like a good one, so re-scanning at a
    finer --interval needs an explicit opt-in."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _ocr_fixture(tmp)

        assert db.pending_ocr(conn) == []                  # nothing outstanding
        assert len(db.pending_ocr(conn, redo=True)) == 2    # both come back


def test_ocr_only_flagged_targets_just_the_posts_worth_rescanning():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _ocr_fixture(tmp)

        rows = db.pending_ocr(conn, only_flagged=True)
        assert [r["shortcode"] for r in rows] == ["FLAG"]


def test_ocr_only_flagged_composes_with_collection_scope():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _ocr_fixture(tmp)

        assert [r["shortcode"] for r in
                db.pending_ocr(conn, only_flagged=True, collection="japan")] \
            == ["FLAG"]
        assert db.pending_ocr(conn, only_flagged=True, collection="sf") == []


def test_extract_and_describe_are_pinned_to_one_model():
    """No conditional escalation: the flagged path uses the same model as the
    bulk path, so a re-run cannot quietly cost a different rate."""
    from ig_saved import describe as describe_mod
    from ig_saved import extract as extract_mod

    assert extract_mod.MODEL == "claude-opus-5"
    assert describe_mod.MODEL == "claude-opus-5"
    assert extract_mod._params("x")["model"] == extract_mod.MODEL


def test_extract_skips_posts_whose_evidence_has_not_changed():
    """Re-running over identical input bills the model to reproduce what is
    already on disk — one real re-run was wasted exactly that way."""
    from ig_saved.config import Config as Cfg
    from ig_saved import extract as extract_mod

    calls: list[str] = []

    class _Stub:
        def __init__(self):
            self.messages = self

        def create(self, **kw):
            calls.append(kw["messages"][0]["content"])

            class M:
                class B:
                    type = "text"
                    text = json.dumps({
                        "title": "X", "category": "restaurant", "location": "",
                        "summary": "s", "highlights": [], "action": "visit",
                        "practical": "", "confidence": "low",
                        "needs_review": True, "review_reason": "thin",
                        "review_kind": "fixable"})
                content = [B()]
            return M()

    extract_mod._client = lambda _c: _Stub()
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Cfg(root=Path(tmp))
        cfg.ensure_dirs()
        conn = db.connect(cfg.db_path)
        db.upsert_posts(conn, [Post(shortcode="A", url="u",
                                    caption="best ramen in shibuya")])

        first = extract_mod.run_all(conn, cfg)
        assert first["extracted"] == 1 and len(calls) == 1

        # Nothing changed: the flagged re-run must cost nothing.
        second = extract_mod.run_all(conn, cfg, only_flagged=True)
        assert second["extracted"] == 0
        assert second["unchanged"] == 1
        assert len(calls) == 1

        # --force overrides.
        forced = extract_mod.run_all(conn, cfg, only_flagged=True, force=True)
        assert forced["extracted"] == 1 and len(calls) == 2

        # A better OCR read changes the evidence, so it runs again on its own.
        db.upsert_posts(conn, [Post(shortcode="A", url="u",
                                    media=[MediaRef(0, "video", "v")])])
        mid = db.pending_downloads(conn)[0]["id"]
        db.mark_downloaded(conn, mid, "/tmp/v.mp4")
        db.save_ocr(conn, media_id=mid, shortcode="A", text="ICHIRAN SHIBUYA",
                    lines=[{"t": 0, "text": "ICHIRAN SHIBUYA"}], frames=9,
                    engine="rapidocr")
        after = extract_mod.run_all(conn, cfg, only_flagged=True)
        assert after["extracted"] == 1 and after["unchanged"] == 0
        assert len(calls) == 3


def test_review_kind_separates_fixable_from_the_source_floor():
    """Halving the OCR interval buys better names; it cannot manufacture an
    address that was never on screen. The flag has to say which."""
    from ig_saved.extract import REVIEW_KINDS, SCHEMA

    assert SCHEMA["properties"]["review_kind"]["enum"] == REVIEW_KINDS
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"])

    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1", needs_review=True, review_reason="name garbled",
              review_kind="fixable")
        _save(conn, "S1", needs_review=True,
              review_reason="deliberately unnamed", review_kind="source_limit")

        kinds = {r["shortcode"]: r["review_kind"] for r in db.entries(conn)}
        assert kinds == {"J1": "fixable", "S1": "source_limit"}


def test_report_labels_the_floor_differently_from_the_recheck():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="Garbled", needs_review=True,
              review_reason="name garbled", review_kind="fixable")
        _save(conn, "S1", title="Unnamed", needs_review=True,
              review_reason="deliberately unnamed", review_kind="source_limit")

        page = report_mod.build(conn, cfg, Path(tmp) / "r")["html"].read_text()
        assert ">recheck<" in page
        assert ">source limit<" in page
        assert 'data-kind="fixable"' in page
        # The toggle isolates what is worth paying for, not every flag.
        assert "worth another pass" in page


def test_source_link_points_reels_at_the_player():
    """Everything is stored as /p/<code>/, which works, but a reel opened
    through /reel/ lands in the player rather than the grid."""
    from ig_saved.report import source_link

    reel = {"shortcode": "DGqbgumyA74",
            "url": "https://www.instagram.com/p/DGqbgumyA74/",
            "product_type": "clips", "media_type": "video"}
    assert source_link(reel) == (
        "https://www.instagram.com/reel/DGqbgumyA74/", "reel")

    for kind in ("carousel", "image"):
        post = {"shortcode": "CzAbCdEfGhI",
                "url": "https://www.instagram.com/p/CzAbCdEfGhI/",
                "media_type": kind}
        assert source_link(post) == (
            "https://www.instagram.com/p/CzAbCdEfGhI/", "post")

    # Nothing known: fall back to whatever was stored, never invent a URL.
    assert source_link({"url": "https://www.instagram.com/p/X/"}) == (
        "https://www.instagram.com/p/X/", "post")
    assert source_link({}) == ("", "post")


def test_report_shows_an_explicit_source_link_in_every_format():
    """The title was already a link, but nothing marked it as one — the person
    who commissioned the report did not know it was clickable."""
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        conn.execute("UPDATE posts SET media_type='video', product_type='clips' "
                     "WHERE shortcode='J1'")
        conn.commit()
        _save(conn, "J1", title="Asakusa Itcho")

        written = report_mod.build(conn, cfg, Path(tmp) / "r")

        page = written["html"].read_text()
        assert "open reel on Instagram" in page
        assert "https://www.instagram.com/reel/J1/" in page
        assert ">J1<" in page or "· J1" in page      # shortcode is visible

        csv_text = written["csv"].read_text()
        header = csv_text.splitlines()[0]
        assert "link" in header and "link_kind" in header
        assert "https://www.instagram.com/reel/J1/" in csv_text

        markdown = written["md"].read_text()
        assert "| Source |" in markdown
        assert "[reel](https://www.instagram.com/reel/J1/)" in markdown


def test_report_card_keeps_its_three_column_grid():
    """The link belongs inside the content column; a fourth grid child pushes
    the meta column onto a new row."""
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1")
        page = report_mod.build(conn, cfg, Path(tmp) / "r",
                                formats=("html",))["html"].read_text()

        card = page.split('<article class="card', 1)[1].split("</article>", 1)[0]
        assert card.index('class="src"') < card.index('class="meta"')
        # src sits inside the content div, which closes after it
        assert card.count("</div>") >= 2


# ---------------------------------------------------------------------------
# places: one row per named place, and the citation check
# ---------------------------------------------------------------------------


def _places_db(tmp):
    from ig_saved.config import Config as Cfg

    cfg = Cfg(root=Path(tmp))
    cfg.ensure_dirs()
    conn = db.connect(cfg.db_path)
    db.upsert_posts(conn, [Post(shortcode="L1", url="u", collection="japan",
                                caption="8 ramen shops in Tokyo")], ordered=True)
    return cfg, conn


def test_a_listicle_becomes_one_row_per_place():
    """The reason those posts were flagged: `entries` holds one title, and a
    post naming eight restaurants had nowhere to put the other seven."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _places_db(tmp)
        names = [{"name": f"Shop {i}", "kind": "restaurant", "locality": "Tokyo"}
                 for i in range(8)]
        assert db.save_places(conn, "L1", names, "claude-opus-5") == 8
        assert len(db.places_for(conn, "L1")) == 8


def test_re_extracting_places_keeps_addresses_already_found():
    """A second pass must not throw away a lookup that cost money."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _places_db(tmp)
        db.save_places(conn, "L1", [{"name": "Ichiran", "kind": "restaurant",
                                     "locality": "Shibuya"}], "m")
        place = db.places_for(conn, "L1")[0]
        db.save_enrichment(conn, place["id"], address="1-22-7 Jinnan, Shibuya",
                           website="https://ichiran.com", verified=True)

        added = db.save_places(conn, "L1", [{"name": "Ichiran"}], "m")
        assert added == 0
        kept = db.places_for(conn, "L1")[0]
        assert kept["address"] == "1-22-7 Jinnan, Shibuya"
        assert kept["website"] == "https://ichiran.com"


def test_pending_enrichment_does_not_re_search_settled_rows():
    """Searches are billed per use, so a place already looked up — found or
    genuinely not findable — must not come back round every run."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _places_db(tmp)
        db.save_places(conn, "L1", [{"name": "Found"}, {"name": "Missing"},
                                    {"name": "Broke"}, {"name": "Fresh"}], "m")
        by_name = {p["name"]: p["id"] for p in db.places_for(conn, "L1")}
        db.save_enrichment(conn, by_name["Found"], address="somewhere", status="ok")
        db.save_enrichment(conn, by_name["Missing"], status="not_found")
        db.save_enrichment(conn, by_name["Broke"], status="error")

        pending = {r["name"] for r in db.pending_enrichment(conn)}
        assert pending == {"Fresh"}

        # --retry-failed reopens the error but not the honest "not found".
        retry = {r["name"] for r in db.pending_enrichment(conn, retry_failed=True)}
        assert retry == {"Fresh", "Broke"}

        assert len(db.pending_enrichment(conn, redo=True)) == 4


def test_enrichment_is_scoped_to_the_collection():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _places_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="S9", url="u", collection="sf",
                                    caption="c")], ordered=True)
        db.save_places(conn, "L1", [{"name": "Tokyo place"}], "m")
        db.save_places(conn, "S9", [{"name": "SF place"}], "m")
        scoped = {r["name"] for r in db.pending_enrichment(conn, collection="japan")}
        assert scoped == {"Tokyo place"}


def test_a_cited_page_must_actually_have_been_searched():
    """The whole anti-hallucination check. An address is only as good as the
    page it came from, and a model can produce a plausible URL it never read."""
    from ig_saved.places import _verify

    searched = {"https://tabelog.com/tokyo/A1303/1303841/13001111/",
                "https://www.timeout.com/tokyo/restaurants/ichiran"}

    assert _verify("https://tabelog.com/tokyo/A1303/1303841/13001111/", searched)
    # Same site, different page — the model cited the canonical page of a site
    # search did return. Honest, so it counts.
    assert _verify("https://tabelog.com/tokyo/A1303/", searched)
    # A site that never came back from the search did not inform anything.
    assert not _verify("https://ichiran.co.jp/shop/shibuya.html", searched)
    assert not _verify("", searched)
    assert not _verify("https://tabelog.com/x", set())


def test_maps_link_is_built_not_recalled():
    """Asking a model for a canonical Maps URL invites a plausible wrong one;
    the format is documented, so build it."""
    from ig_saved.places import maps_link

    url = maps_link("一蘭 渋谷店", "1-22-7 Jinnan, Shibuya, Tokyo")
    assert url.startswith("https://www.google.com/maps/search/?api=1&query=")
    assert "%E4%B8%80%E8%98%AD" in url          # CJK percent-encoded
    assert " " not in url
    assert maps_link("", "") == ""


def test_search_result_error_is_not_mistaken_for_zero_results():
    """Server-tool errors arrive as HTTP 200 with `content` as an error object
    rather than a list — indexing it yields nothing, which would make a failed
    search look like a search that found no pages."""
    from ig_saved.places import _search_error, _searched_urls

    class Block:
        type = "web_search_tool_result"

        def __init__(self, content):
            self.content = content

    class Err:
        error_code = "max_uses_exceeded"

    class Result:
        def __init__(self, url):
            self.url = url

    class Message:
        def __init__(self, content):
            self.content = content

    ok = Message([Block([Result("https://a.example/1")])])
    assert _searched_urls(ok) == {"https://a.example/1"}
    assert _search_error(ok) == ""

    bad = Message([Block(Err())])
    assert _searched_urls(bad) == set()
    assert _search_error(bad) == "max_uses_exceeded"

    # A real search that matched nothing returns an empty list, not an error.
    empty = Message([Block([])])
    assert _searched_urls(empty) == set() and _search_error(empty) == ""


def test_place_schemas_meet_the_structured_output_constraints():
    """Structured outputs require additionalProperties:false and every property
    listed in required — a schema that misses either is a 400 at request time,
    which is an expensive way to find out."""
    from ig_saved.places import LOOKUP_SCHEMA, NAMES_SCHEMA

    def audit(schema, path="root"):
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False, path
            assert set(schema.get("properties", {})) == set(schema.get("required", [])), path
            for key, value in schema.get("properties", {}).items():
                audit(value, f"{path}.{key}")
        if schema.get("type") == "array":
            audit(schema.get("items", {}), f"{path}[]")

    audit(NAMES_SCHEMA)
    audit(LOOKUP_SCHEMA)


def test_search_tool_is_pinned_to_a_real_version():
    from ig_saved.places import SEARCH_TOOL

    assert SEARCH_TOOL["type"] == "web_search_20260318"
    assert SEARCH_TOOL["name"] == "web_search"
    # max_uses caps what a single lookup can bill at $0.01 a search.
    assert SEARCH_TOOL["max_uses"] <= 3
    # allowed_domains and blocked_domains together are a 400.
    assert not ({"allowed_domains", "blocked_domains"} <= set(SEARCH_TOOL))


def test_places_use_the_same_pinned_model_as_extraction():
    """No silent escalation, same as extract.py and describe.py."""
    from ig_saved import places as places_mod

    assert places_mod.MODEL == "claude-opus-5"
    source = Path(places_mod.__file__).read_text()
    assert "claude-sonnet" not in source and "claude-haiku" not in source


def test_report_shows_places_and_marks_unverified_addresses():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="Tokyo ramen list", location="Tokyo")
        db.save_places(conn, "J1", [
            {"name": "Ichiran", "kind": "restaurant", "locality": "Shibuya"},
            {"name": "Fuglen", "kind": "cafe", "locality": "Tomigaya"},
            {"name": "Ghost Bar", "kind": "bar", "locality": ""},
        ], "claude-opus-5")
        ids = {p["name"]: p["id"] for p in db.places_for(conn, "J1")}
        db.save_enrichment(conn, ids["Ichiran"], address="1-22-7 Jinnan, Shibuya",
                           website="https://ichiran.com",
                           maps_url="https://maps.example/1",
                           source_url="https://tabelog.com/x", verified=True)
        db.save_enrichment(conn, ids["Fuglen"], address="1-16-11 Tomigaya",
                           source_url="https://invented.example/x", verified=False)
        db.save_enrichment(conn, ids["Ghost Bar"], status="not_found",
                           note="no such bar in the results")

        written = report_mod.build(conn, cfg, Path(tmp) / "r")
        page = written["html"].read_text()

        assert "1-22-7 Jinnan, Shibuya" in page
        assert 'href="https://ichiran.com"' in page
        # An unverified citation is called out, a verified one is not.
        assert page.count("citation not verified") == 1
        # A place with no address is still listed, not silently dropped.
        assert "Ghost Bar" in page and "no such bar in the results" in page

        places_csv = written["places"].read_text()
        assert places_csv.splitlines()[0].startswith("name,kind,locality,address")
        assert "Ichiran" in places_csv and "Ghost Bar" in places_csv
        assert len(places_csv.strip().splitlines()) == 4  # header + 3


def test_places_markdown_groups_by_city_and_keeps_the_not_found():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", title="Tokyo list", location="Tokyo")
        _save(conn, "S1", title="Kyoto list", location="Kyoto")
        db.save_places(conn, "J1", [
            {"name": "Ichiran", "kind": "restaurant", "locality": "Shibuya, Tokyo"},
            {"name": "Menya", "kind": "restaurant", "locality": "Shinjuku, Tokyo"},
            {"name": "Nameless stand", "kind": "restaurant", "locality": "Tokyo"},
        ], "m")
        db.save_places(conn, "S1", [
            {"name": "Nishiki Market", "kind": "market", "locality": "Nakagyo, Kyoto"},
        ], "m")
        ids = {p["name"]: p["id"]
               for code in ("J1", "S1") for p in db.places_for(conn, code)}
        db.save_enrichment(conn, ids["Ichiran"], address="1-22-7 Jinnan",
                           website="https://ichiran.com", verified=True)
        db.save_enrichment(conn, ids["Menya"], address="7-2-6 Nishishinjuku",
                           verified=False)
        db.save_enrichment(conn, ids["Nishiki Market"], address="609 Nishidaimonjicho",
                           verified=True)
        db.save_enrichment(conn, ids["Nameless stand"], status="not_found",
                           note="the post never names it")

        written = report_mod.build(conn, cfg, Path(tmp) / "r", formats=("md",))
        doc = written["places_md"].read_text()

        # Grouped city -> neighbourhood, which is how you move through a place.
        assert "## Kyoto (1)" in doc and "## Tokyo (2)" in doc
        assert "### Shibuya" in doc and "### Nakagyo" in doc
        assert doc.index("## Kyoto") < doc.index("## Tokyo")  # alphabetical

        # An unverified citation is marked; a verified one is not.
        assert "Menya ⚠️" in doc
        assert "Ichiran ⚠️" not in doc
        assert "citation" in doc  # the legend only appears when something is flagged

        # A place the lookup could not pin down is kept, with the reason.
        assert "## Not found (1)" in doc
        assert "Nameless stand" in doc and "the post never names it" in doc

        # Every row links back to the post it came from.
        assert doc.count("[post](") == 4


def test_places_markdown_omits_the_legend_when_nothing_is_flagged():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1", location="Tokyo")
        db.save_places(conn, "J1", [{"name": "Ichiran", "kind": "restaurant",
                                     "locality": "Shibuya, Tokyo"}], "m")
        db.save_enrichment(conn, db.places_for(conn, "J1")[0]["id"],
                           address="1-22-7 Jinnan", verified=True)
        doc = report_mod.build(conn, cfg, Path(tmp) / "r",
                               formats=("md",))["places_md"].read_text()
        assert "⚠️" not in doc
        assert "Not found" not in doc


def test_places_csv_is_skipped_when_nothing_named_a_place():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "J1")
        written = report_mod.build(conn, cfg, Path(tmp) / "r")
        assert "places" not in written


def test_stats_counts_places_and_how_many_were_located():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _places_db(tmp)
        db.save_places(conn, "L1", [{"name": "A"}, {"name": "B"}], "m")
        db.save_enrichment(conn, db.places_for(conn, "L1")[0]["id"],
                           address="somewhere")
        s = db.stats(conn, "japan")
        assert s["places"] == 2 and s["located"] == 1


# ---------------------------------------------------------------------------
# ordering and the neighbourhood filter
# ---------------------------------------------------------------------------


def test_area_is_the_neighbourhood_not_the_city():
    from ig_saved.report import area_of, region_of

    assert area_of("Shibuya, Tokyo") == "Shibuya"
    assert region_of("Shibuya, Tokyo") == "Tokyo"
    # A bare city has no neighbourhood — calling it one would put every city
    # into the area filter and make the filter meaningless.
    assert area_of("Tokyo") == ""
    assert region_of("Tokyo") == "Tokyo"
    assert area_of("") == "" and area_of(None) == ""
    assert area_of("Gion, Kyoto, Japan") == "Gion"


def test_index_records_save_order_and_hydration_does_not():
    """Feed order is the only record of when something was saved: the private
    API returns no saved-at timestamp. A hydrate pass carries a handful of
    posts in arbitrary order, so it must not touch the ranks."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        feed = [Post(shortcode=c, url="u", collection="japan")
                for c in ("NEWEST", "MIDDLE", "OLDEST")]
        db.upsert_posts(conn, feed, ordered=True)

        ranks = dict(conn.execute(
            "SELECT shortcode, rank FROM post_collections WHERE collection='japan'"))
        assert ranks == {"NEWEST": 0, "MIDDLE": 1, "OLDEST": 2}

        # A hydrate-shaped call: same posts, wrong order, no `ordered`.
        db.upsert_posts(conn, [Post(shortcode="OLDEST", url="u", collection="japan"),
                               Post(shortcode="NEWEST", url="u", collection="japan")])
        after = dict(conn.execute(
            "SELECT shortcode, rank FROM post_collections WHERE collection='japan'"))
        assert after == ranks, "hydration scrambled save order"


def test_save_order_is_per_collection():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="A", url="u", collection="japan"),
                               Post(shortcode="B", url="u", collection="japan")],
                        ordered=True)
        # B was saved to sf first, so it leads there and trails in japan.
        db.upsert_posts(conn, [Post(shortcode="B", url="u", collection="sf"),
                               Post(shortcode="A", url="u", collection="sf")],
                        ordered=True)
        ranks = {(r[0], r[1]): r[2] for r in conn.execute(
            "SELECT collection, shortcode, rank FROM post_collections")}
        assert ranks[("japan", "A")] == 0 and ranks[("japan", "B")] == 1
        assert ranks[("sf", "B")] == 0 and ranks[("sf", "A")] == 1


def test_a_rewalk_moves_ranks_instead_of_keeping_the_first():
    """Saving a new post pushes everything else down; keeping the first rank
    seen would freeze the order at whatever it was on the first run."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="OLD", url="u", collection="japan")],
                        ordered=True)
        db.upsert_posts(conn, [Post(shortcode="NEW", url="u", collection="japan"),
                               Post(shortcode="OLD", url="u", collection="japan")],
                        ordered=True)
        ranks = dict(conn.execute(
            "SELECT shortcode, rank FROM post_collections WHERE collection='japan'"))
        assert ranks == {"NEW": 0, "OLD": 1}


def test_entries_carry_the_dates_the_report_sorts_on():
    """`saved_at` is null on the browser path and `taken_at` was not selected
    at all, so the report had no date to order by."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="J1", url="u", collection="japan",
                                    taken_at=1_700_000_000)], ordered=True)
        _save(conn, "J1")
        row = dict(db.entries(conn, collection="japan")[0])
        assert row["taken_at"] == 1_700_000_000
        assert row["saved_rank"] == 0


def test_report_can_sort_by_date_and_filter_by_neighbourhood():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        db.upsert_posts(conn, [
            Post(shortcode="J1", url="u", collection="japan",
                 taken_at=1_600_000_000),
            Post(shortcode="S1", url="u", collection="japan",
                 taken_at=1_700_000_000),
        ], ordered=True)
        _save(conn, "J1", title="Ichiran", location="Shibuya, Tokyo")
        _save(conn, "S1", title="Sushi Saito", location="Roppongi, Tokyo",
              category="restaurant")

        page = report_mod.build(conn, cfg, Path(tmp) / "r",
                                collection="japan", formats=("html",))["html"].read_text()

        assert 'id="sort"' in page
        assert 'value="saved:asc">Recently saved' in page
        assert 'value="taken:desc">Newest post' in page
        assert 'data-area="Shibuya"' in page and 'data-area="Roppongi"' in page
        # Areas are offered scoped to the city they sit in.
        assert '<option value="Shibuya" data-region="Tokyo">' in page
        assert "Any area" in page
        # Both sort keys reach the markup.
        assert 'data-taken="1600000000"' in page
        assert 'data-saved="0"' in page and 'data-saved="1"' in page
        # Cards are one flat list so a date sort can cross category groups.
        assert "<section>" not in page
        assert page.count('class="ghdr"') >= 1
        # An author display rule beats the UA's [hidden] on .card{display:grid}.
        assert "[hidden]{display:none!important}" in page


def test_report_hides_sort_options_the_data_cannot_produce():
    from ig_saved import report as report_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _entry_db(tmp)
        _save(conn, "N1")  # no taken_at, no collection rank
        page = report_mod.build(conn, cfg, Path(tmp) / "r",
                                formats=("html",))["html"].read_text()
        assert "Newest post" not in page, "offered a date sort with no dates"


# ---------------------------------------------------------------------------
# incremental re-runs
#
# Two new posts were added to a collection, the chain was re-run, and they
# never appeared in the report — with every counter along the way looking
# healthy. These pin the two things that let that happen quietly.
# ---------------------------------------------------------------------------


def test_known_shortcodes_names_what_is_new():
    """`upsert_posts` can only say how many were new, not which."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="OLD", url="u")])

        known = db.known_shortcodes(conn, ["OLD", "NEW1", "NEW2"])
        assert known == {"OLD"}
        assert [c for c in ["OLD", "NEW1", "NEW2"] if c not in known] == \
            ["NEW1", "NEW2"]


def test_known_shortcodes_survives_more_than_999_codes():
    """SQLite caps host parameters, so this has to chunk."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        codes = [f"C{i}" for i in range(1200)]
        db.upsert_posts(conn, [Post(shortcode=c, url="u") for c in codes])
        assert db.known_shortcodes(conn, codes + ["MISSING"]) == set(codes)


def test_stats_counts_what_actually_reached_the_report():
    """The funnel stopped at `described`, one rung short of the report, so a
    post that never got an entry was invisible in every counter."""
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        _save(conn, "J1")

        assert db.stats(conn, "japan")["posts"] == 1
        assert db.stats(conn, "japan")["entries"] == 1

        db.upsert_posts(conn, [Post(shortcode="J2", url="u", collection="japan",
                                    caption="new save")])
        # The gap is the whole signal: 2 posts, still 1 entry.
        assert db.stats(conn, "japan")["posts"] == 2
        assert db.stats(conn, "japan")["entries"] == 1


def test_unreported_names_the_stage_that_is_blocking():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [
            Post(shortcode="NOMEDIA", url="u", collection="japan"),
            Post(shortcode="UNDOWNLOADED", url="u", collection="japan",
                 caption="c", media=[MediaRef(0, "video", "x")]),
            Post(shortcode="SILENT", url="u", collection="japan",
                 media=[MediaRef(0, "video", "x")]),
            Post(shortcode="READY", url="u", collection="japan",
                 caption="best tonkotsu", media=[MediaRef(0, "video", "x")]),
        ])
        for row in db.pending_downloads(conn):
            if row["shortcode"] in ("SILENT", "READY"):
                db.mark_downloaded(conn, row["id"], "/tmp/v.mp4")

        reasons = {m["shortcode"]: m["reason"]
                   for m in db.unreported(conn, collection="japan")}
        assert reasons == {
            "NOMEDIA": "no_media",
            "UNDOWNLOADED": "not_downloaded",
            "SILENT": "no_evidence",   # downloaded, but nothing readable
            "READY": "ready",          # has a caption, just never extracted
        }
        # Every reason names a command to run, not just a complaint.
        assert all(m["detail"] for m in db.unreported(conn, collection="japan"))


def test_unreported_drops_posts_once_they_are_extracted():
    with tempfile.TemporaryDirectory() as tmp:
        _cfg, conn = _entry_db(tmp)
        assert "J1" in {m["shortcode"] for m in db.unreported(conn)}
        _save(conn, "J1")
        assert "J1" not in {m["shortcode"] for m in db.unreported(conn)}


def test_unreported_is_scoped_to_one_collection():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [
            Post(shortcode="J1", url="u", collection="japan", caption="c"),
            Post(shortcode="S1", url="u", collection="sf", caption="c"),
        ])
        assert {m["shortcode"] for m in db.unreported(conn, collection="japan")} \
            == {"J1"}
        assert {m["shortcode"] for m in db.unreported(conn)} == {"J1", "S1"}


def test_sync_full_includes_places_and_enrichment_before_the_report():
    """"Process them fully" has to mean fully — the report is built last so it
    picks up the addresses this run just found."""
    from ig_saved import cli

    ran: list[str] = []
    names = ("index", "media", "transcribe", "ocr", "describe", "extract",
             "places", "enrich", "report", "stats")
    originals = {n: getattr(cli, f"cmd_{n}") for n in names}
    try:
        for name in names:
            setattr(cli, f"cmd_{name}",
                    (lambda n: lambda a: (ran.append(n), 0)[1])(name))

        parser = cli.build_parser()
        cli.cmd_sync(parser.parse_args(
            ["sync", "--collection", "japan", "--full"]))
        assert ran == ["index", "media", "transcribe", "ocr", "extract",
                       "places", "enrich", "report", "stats"], ran
        assert ran.index("enrich") < ran.index("report")
        assert ran.index("extract") < ran.index("places")
    finally:
        for name, fn in originals.items():
            setattr(cli, f"cmd_{name}", fn)


def test_sync_redo_does_not_reach_the_billed_lookup_stage():
    """`--redo` in a sync means "extract again". If it cascaded into enrich it
    would re-search every place already found, at $0.01 a search."""
    from ig_saved import cli

    seen: dict[str, bool] = {}
    original = cli.cmd_enrich
    try:
        cli.cmd_enrich = lambda a: (seen.update(redo=a.redo), 0)[1]

        parser = cli.build_parser()
        cli._sync_enrich(parser.parse_args(
            ["sync", "--collection", "japan", "--full", "--redo"]))
        assert seen["redo"] is False, "a free --redo triggered paid re-searches"

        cli._sync_enrich(parser.parse_args(
            ["sync", "--collection", "japan", "--full", "--re-enrich"]))
        assert seen["redo"] is True, "--re-enrich is the way to ask for it"
    finally:
        cli.cmd_enrich = original


def test_only_new_restricts_every_stage_to_this_run_s_arrivals():
    """"Full scope, new posts only" — the backlog stays where it is."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [
            Post(shortcode="OLD1", url="u", collection="japan", caption="c",
                 media=[MediaRef(0, "video", "x")]),
            Post(shortcode="NEW1", url="u", collection="japan", caption="c",
                 media=[MediaRef(0, "video", "x")]),
        ], ordered=True)
        fresh = ["NEW1"]
        assert {r["shortcode"] for r in db.pending_downloads(
            conn, collection="japan", shortcodes=fresh)} == {"NEW1"}
        assert {r["shortcode"] for r in db.pending_entries(
            conn, collection="japan", shortcodes=fresh)} == {"NEW1"}
        # Checked before any places exist: the stage skips posts already scanned.
        assert {r["shortcode"] for r in db.pending_place_extraction(
            conn, collection="japan", shortcodes=fresh)} == {"NEW1"}

        db.save_places(conn, "OLD1", [{"name": "Old place"}], "m")
        db.save_places(conn, "NEW1", [{"name": "New place"}], "m")
        assert {r["name"] for r in db.pending_enrichment(
            conn, collection="japan", shortcodes=fresh)} == {"New place"}

        # Unscoped still sees everything, so the backlog is deferred, not lost.
        assert len(db.pending_enrichment(conn, collection="japan")) == 2


def test_only_new_with_nothing_new_processes_nothing():
    """An empty scope must mean "no posts", not "all posts" — the difference
    between a no-op run and an unintended full backlog pass."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        db.upsert_posts(conn, [Post(shortcode="OLD1", url="u",
                                    collection="japan", caption="c")],
                        ordered=True)
        db.save_places(conn, "OLD1", [{"name": "Old place"}], "m")

        assert db.pending_entries(conn, shortcodes=[]) == []
        assert db.pending_enrichment(conn, shortcodes=[]) == []
        # None is the "no restriction" signal, and stays that way.
        assert len(db.pending_enrichment(conn, shortcodes=None)) == 1


def test_sync_only_new_scopes_the_stages_after_index():
    from ig_saved import cli

    seen: list = []
    names = ("index", "media", "transcribe", "ocr", "describe", "extract",
             "places", "enrich", "report", "stats")
    originals = {n: getattr(cli, f"cmd_{n}") for n in names}
    with tempfile.TemporaryDirectory() as tmp:
        try:
            def stub(name):
                def run(a):
                    if name == "index":
                        a.new_shortcodes = ["NEW1", "NEW2"]
                    else:
                        seen.append((name, getattr(a, "only_shortcodes", None)))
                    return 0
                return run

            for name in names:
                setattr(cli, f"cmd_{name}", stub(name))
            args = cli.build_parser().parse_args(
                ["--home", tmp, "sync", "--collection", "japan",
                 "--full", "--only-new"])
            cli.cmd_sync(args)

            assert seen, "no stages ran"
            for name, scope in seen:
                assert scope == ["NEW1", "NEW2"], f"{name} saw {scope}"
        finally:
            for name, fn in originals.items():
                setattr(cli, f"cmd_{name}", fn)


def test_enrichment_prefers_the_most_recently_saved():
    """The only pending query whose order decides what a budget buys: with
    --max-searches, row order would spend the cap on the oldest backlog."""
    with tempfile.TemporaryDirectory() as tmp:
        conn = _tmp_db(tmp)
        # Feed order is save order: newest first.
        db.upsert_posts(conn, [
            Post(shortcode="NEWEST", url="u", collection="japan", caption="c"),
            Post(shortcode="MIDDLE", url="u", collection="japan", caption="c"),
            Post(shortcode="OLDEST", url="u", collection="japan", caption="c"),
        ], ordered=True)
        # Insert the place rows in the opposite order, so row id disagrees.
        for code in ("OLDEST", "MIDDLE", "NEWEST"):
            db.save_places(conn, code, [{"name": f"{code} place"}], "m")

        order = [r["shortcode"] for r in db.pending_enrichment(
            conn, collection="japan")]
        assert order == ["NEWEST", "MIDDLE", "OLDEST"], order


def test_enrichment_stops_at_the_search_budget_and_resumes_next_run():
    """A stage billed per use, running unattended inside sync, needs a hard
    stop that leaves the remainder pending rather than half-written.

    Concurrency loosens this from exact to bounded: the budget is checked
    before each submission, so up to `workers` lookups can already be in
    flight when it runs out. Requests sent are billed whether or not we wait
    for them, so they are allowed to finish and counted honestly.
    """
    from ig_saved import places as places_mod

    def run(workers, n_places=6, max_searches=5, per_call=2):
        cfg, conn = _places_db(tmp)
        db.save_places(conn, "L1", [{"name": f"P{i}"} for i in range(n_places)], "m")
        calls = {"n": 0}

        class FakeMessages:
            def create(self, **kw):
                calls["n"] += 1
                return type("M", (), {
                    "content": [_TextBlock(json.dumps({
                        "found": True, "address": "1 Some St", "website": "",
                        "phone": "", "source_url": "https://a.example/x",
                        "note": "",
                    }))],
                    "usage": _Usage(per_call),
                })()

        real = places_mod._client
        places_mod._client = lambda c: type("C", (), {"messages": FakeMessages()})()
        try:
            result = places_mod.enrich_all(conn, cfg, max_searches=max_searches,
                                           workers=workers)
        finally:
            places_mod._client = real
        return result, calls["n"], len(db.pending_enrichment(conn))

    with tempfile.TemporaryDirectory() as tmp:
        # Serial: the exact behaviour, unchanged.
        result, calls, left = run(workers=1)
        assert calls == 3 and result["searches"] == 6, (calls, result)
        assert result["stopped_early"] is True
        assert left == 3, "the untouched rows must stay pending"

    with tempfile.TemporaryDirectory() as tmp:
        # Concurrent: overshoot is bounded by the worker count, never unbounded.
        workers = 4
        result, calls, left = run(workers=workers)
        assert calls <= 3 + workers, f"overshot by more than {workers}: {calls}"
        assert left == 6 - calls, "every row not looked up must stay pending"


def test_enrichment_dedupes_the_same_venue_across_posts():
    """A venue three accounts recommended was three lookups, each billing up
    to `max_uses` searches for the same answer."""
    from ig_saved.places import group_for_lookup

    def row(name, locality, entry=""):
        return {"name": name, "locality": locality, "entry_location": entry,
                "id": f"{name}/{locality}"}

    # Same place, worded differently by each post — one lookup.
    groups = group_for_lookup([
        row("Ichiran", "Shibuya"),
        row("ichiran ", "Shibuya, Tokyo"),
        row("Ichiran", ""),
    ])
    assert len(groups) == 1 and len(groups[0]) == 3

    # Same chain, two cities that cannot both be right — kept apart. Paying
    # twice beats writing the Shibuya address onto the Fukuoka row.
    groups = group_for_lookup([
        row("Ichiran", "Shibuya, Tokyo"),
        row("Ichiran", "Hakata, Fukuoka"),
    ])
    assert len(groups) == 2

    # Different places never merge.
    assert len(group_for_lookup([row("Ichiran", "Tokyo"),
                                 row("Fuglen", "Tokyo")])) == 2


def test_dedupe_searches_with_the_most_specific_locality():
    """Searching 'Fuglen' alone finds the Oslo original, so the group must be
    looked up with the richest locality any of its rows carries."""
    from ig_saved.places import _query_for, _richest

    group = [{"name": "Fuglen", "locality": "", "entry_location": "", "kind": "cafe"},
             {"name": "Fuglen", "locality": "Tomigaya, Tokyo",
              "entry_location": "", "kind": "cafe"}]
    assert _richest(group)["locality"] == "Tomigaya, Tokyo"
    assert "Tomigaya, Tokyo" in _query_for(_richest(group))


def test_parallel_returns_every_item_and_isolates_failures():
    """One failed row must not abandon the rest of a part-paid run, and
    nothing may be silently dropped just because it completed out of order."""
    from ig_saved import parallel

    def flaky(n):
        if n % 5 == 0:
            raise RuntimeError(f"boom {n}")
        return n * 2

    seen = {}
    errors = []
    for item, result, error in parallel.imap(flaky, range(40), workers=8):
        if error is None:
            seen[item] = result
        else:
            errors.append(item)

    assert len(seen) + len(errors) == 40, "an item went missing"
    assert all(seen[i] == i * 2 for i in seen), "a result landed on the wrong item"
    assert sorted(errors) == [0, 5, 10, 15, 20, 25, 30, 35]


def test_parallel_stops_submitting_when_the_budget_runs_out():
    from ig_saved import parallel

    done = []
    budget = {"left": 3}

    def work(n):
        return n

    for item, _result, _error in parallel.imap(
            work, range(50), workers=1,
            keep_going=lambda: budget["left"] > 0):
        done.append(item)
        budget["left"] -= 1

    assert done == [0, 1, 2], done


class _TextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class _Usage:
    def __init__(self, searches):
        self.server_tool_use = type("S", (), {"web_search_requests": searches})()


def test_sync_without_full_stays_free():
    """`sync` stopped after transcribe unless you knew to pass --ocr and
    --extract, so a re-run downloaded the new posts and never reported them.
    The default is still allowed to stop early — it just must not reach any
    stage that spends money, and must not pretend to have reported."""
    from ig_saved import cli

    ran: list[str] = []
    # Every stage has to be patched, including the paid ones: an unpatched
    # stage here would run for real against the default ~/.ig-saved.
    names = ("index", "media", "transcribe", "ocr", "describe", "extract",
             "places", "enrich", "report", "stats")
    originals = {n: getattr(cli, f"cmd_{n}") for n in names}
    try:
        for name in names:
            setattr(cli, f"cmd_{name}",
                    (lambda n: lambda a: (ran.append(n), 0)[1])(name))

        parser = cli.build_parser()
        cli.cmd_sync(parser.parse_args(["sync", "--collection", "japan"]))
        assert ran == ["index", "media", "transcribe", "stats"], ran
        for paid in ("extract", "places", "enrich", "describe", "report"):
            assert paid not in ran, f"{paid} ran without being asked for"
    finally:
        for name, fn in originals.items():
            setattr(cli, f"cmd_{name}", fn)


def test_digest_drops_items_citing_posts_that_were_not_in_the_input():
    """The citations are the whole guarantee that a checklist built from your
    posts is built from your posts. An uncheckable one makes the item worth
    less than nothing."""
    from ig_saved.digest import _render

    corpus = [{"shortcode": "A1"}, {"shortcode": "A2"}]
    data = {
        "title": "Pre-launch security",
        "overview": "o",
        "sections": [{"heading": "Auth", "items": [
            {"check": "Rotate secrets", "why": "w", "detail": "d",
             "priority": "must", "sources": ["A1"]},
            {"check": "Something I just knew", "why": "w", "detail": "",
             "priority": "must", "sources": ["NOTREAL"]},
            {"check": "Rate limit login", "why": "w", "detail": "",
             "priority": "should", "sources": ["A2", "NOTREAL"]},
        ]}],
        "gaps": ["nothing on dependency scanning"],
    }
    doc, kept, dropped = _render(data, corpus, "app-security")

    assert kept == 2 and dropped == 1
    assert "Rotate secrets" in doc and "Rate limit login" in doc
    assert "Something I just knew" not in doc
    # A real citation survives alongside a bogus one; only the bogus link goes.
    assert "[A2](https://www.instagram.com/p/A2/)" in doc
    assert "NOTREAL" not in doc
    assert "1 item(s) were dropped" in doc


def test_digest_states_what_the_collection_does_not_cover():
    """A checklist assembled from whatever happened to be bookmarked has
    holes; presenting it as complete is the failure that matters here."""
    from ig_saved.digest import _render

    doc, _kept, _dropped = _render(
        {"title": "t", "overview": "o",
         "sections": [{"heading": "H", "items": [
             {"check": "c", "why": "w", "detail": "", "priority": "must",
              "sources": ["A1"]}]}],
         "gaps": ["nothing on secrets management", "no mobile guidance"]},
        [{"shortcode": "A1"}], "app-security")
    assert "## Not covered by these posts" in doc
    assert "nothing on secrets management" in doc
    assert "only as complete as the collection" in doc


def test_digest_orders_must_before_should_before_consider():
    from ig_saved.digest import _render

    items = [{"check": f"{p} item", "why": "w", "detail": "", "priority": p,
              "sources": ["A1"]} for p in ("consider", "must", "should")]
    doc, _k, _d = _render({"title": "t", "overview": "", "gaps": [],
                           "sections": [{"heading": "H", "items": items}]},
                          [{"shortcode": "A1"}], "s")
    assert doc.index("must item") < doc.index("should item") < doc.index("consider item")


def test_digest_schema_meets_the_structured_output_constraints():
    from ig_saved.digest import SCHEMA

    def audit(schema, path="root"):
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False, path
            assert set(schema.get("properties", {})) == set(schema.get("required", [])), path
            for k, v in schema.get("properties", {}).items():
                audit(v, f"{path}.{k}")
        if schema.get("type") == "array":
            audit(schema.get("items", {}), f"{path}[]")

    audit(SCHEMA)


def test_digest_refuses_to_invent_a_home_directory_from_a_typo():
    """`mkdir(parents=True)` on /Users/<typo>/Desktop/AC Personal/x.md builds
    the whole tree and reports success, leaving the document somewhere nobody
    will look. Creating the last folder is helpful; the ones above it are not."""
    from ig_saved.digest import prepare_out

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "Desktop").mkdir()

        # The folder exists, or only its last component is missing: fine.
        assert prepare_out(base / "Desktop" / "out.md").name == "out.md"
        assert prepare_out(base / "Desktop" / "AC Personal" / "out.md").name == "out.md"
        assert (base / "Desktop" / "AC Personal").is_dir()

        # A misspelled home directory is a typo, not a folder to create.
        try:
            prepare_out(base / "Users" / "typo" / "Desktop" / "AC Personal" / "x.md")
            raise AssertionError("built a whole tree from a typo")
        except SystemExit as exc:
            assert "typo" in str(exc) and "nothing was written" in str(exc)
        assert not (base / "Users").exists()


def test_every_command_can_actually_be_called():
    """`ocr` crashed with TypeError on every run for weeks: cli.py passed
    `force=` to ocr.run_all(), which has no such parameter. It survived
    because no test ever called cmd_ocr — the suite tested the stage functions
    and the argument parser, and never the wiring between them.

    This walks each command's real parsed arguments into its real handler
    against an empty archive. Nothing has work to do, so nothing is spent; the
    only thing under test is that the call signatures line up.
    """
    from ig_saved import cli

    # Everything that reaches a stage function without network or credentials.
    commands = [
        ["stats"],
        ["media"],
        ["transcribe"],
        ["ocr"],
        ["ocr", "--redo", "--only-flagged", "--videos-only"],
        ["extract", "--dry-run"],
        ["extract", "--dry-run", "--redo", "--force", "--only-flagged"],
        ["places", "--dry-run"],
        ["enrich", "--dry-run"],
        ["enrich", "--dry-run", "--retry-failed", "--max-searches", "5"],
        ["digest", "--dry-run"],
        ["report"],
        ["search", "anything"],
        ["dump", "--out", "-"],
    ]
    parser = cli.build_parser()
    with tempfile.TemporaryDirectory() as tmp:
        for argv in commands:
            args = parser.parse_args(["--home", tmp] + argv)
            try:
                args.func(args)
            except SystemExit:
                pass  # a clean refusal is fine; a TypeError is not
            except TypeError as exc:
                raise AssertionError(
                    f"`{' '.join(argv)}` does not line up with its handler: {exc}"
                ) from exc


def test_place_extraction_survives_its_own_thread_pool():
    """A sqlite3.Connection belongs to the thread that opened it. extract_all
    was reading evidence inside the worker, so with the default six workers
    every post raised ProgrammingError — and because parallel.imap hands an
    exception back as a per-row error, the run printed a tidy
    "0 places, N failed" instead of crashing. A total failure that looks
    merely unlucky is the kind that ships.
    """
    from ig_saved import places as places_mod

    with tempfile.TemporaryDirectory() as tmp:
        cfg, conn = _places_db(tmp)
        db.upsert_posts(conn, [
            Post(shortcode=f"T{i}", url="u", collection="japan",
                 caption=f"Dinner at Place {i} in Shibuya")
            for i in range(8)
        ], ordered=True)

        class FakeMessages:
            def create(self, **kw):
                return type("M", (), {"content": [_TextBlock(json.dumps(
                    {"places": [{"name": "Somewhere", "kind": "restaurant",
                                 "locality": "Shibuya"}]}))]})()

        real = places_mod._client
        places_mod._client = lambda c: type("C", (), {"messages": FakeMessages()})()
        try:
            # More than one worker is the whole point: at workers=1 the bug
            # cannot appear, because everything runs on the calling thread.
            result = places_mod.extract_all(conn, cfg, collection="japan",
                                            workers=4)
        finally:
            places_mod._client = real

        assert result["failed"] == 0, f"workers broke it: {result}"
        assert result["places"] == 9, result   # 8 new posts + the fixture post
        assert len(db.places_for(conn, "T0")) == 1


def _run() -> int:
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = []
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as exc:  # noqa: BLE001
            print(f"  FAIL {name}: {exc}")
            failed.append(name)
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_run())
