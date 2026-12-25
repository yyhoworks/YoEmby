"""Pure-additive SQLite indexes and CoreELEC PRAGMA tuning for YoEmby.

Strictly respects AGENTS.md YoPlayer DB schema contract:
- NEVER alters, renames, or deletes any existing table or column.
- ONLY creates additive `CREATE INDEX IF NOT EXISTS idx_ce_*` indexes.
"""

from __future__ import annotations

from typing import Any, Sequence

from . import config

# Sentinel index used to skip redundant DDL checks once applied.
SENTINEL_INDEX = "idx_ce_Episode_PresentationKey"

# Additive indexes targeting verified unindexed WHERE clauses in emby_db.py & YoPlayer queries.
EMBY_ADDITIVE_INDEXES: tuple[tuple[str, str], ...] = (
    ("idx_ce_Movie_PresentationKey", "CREATE INDEX IF NOT EXISTS idx_ce_Movie_PresentationKey ON Movie (EmbyPresentationKey)"),
    ("idx_ce_Episode_PresentationKey", "CREATE INDEX IF NOT EXISTS idx_ce_Episode_PresentationKey ON Episode (EmbyPresentationKey)"),
    ("idx_ce_Series_PresentationKey", "CREATE INDEX IF NOT EXISTS idx_ce_Series_PresentationKey ON Series (EmbyPresentationKey)"),
    ("idx_ce_Season_PresentationKey", "CREATE INDEX IF NOT EXISTS idx_ce_Season_PresentationKey ON Season (EmbyPresentationKey)"),
    ("idx_ce_Episode_KodiParentId", "CREATE INDEX IF NOT EXISTS idx_ce_Episode_KodiParentId ON Episode (KodiParentId)"),
    ("idx_ce_Season_KodiParentId", "CREATE INDEX IF NOT EXISTS idx_ce_Season_KodiParentId ON Season (KodiParentId)"),
    ("idx_ce_Video_KodiId", "CREATE INDEX IF NOT EXISTS idx_ce_Video_KodiId ON Video (KodiId)"),
    ("idx_ce_UpdateItems_LibraryId", "CREATE INDEX IF NOT EXISTS idx_ce_UpdateItems_LibraryId ON UpdateItems (EmbyLibraryId)"),
)


def apply_connection_pragmas(conn: Any, readonly: bool = False) -> None:
    """Apply safe CoreELEC SQLite PRAGMAs on open connections."""
    if not config.is_enabled("ce_db_pragmas"):
        return
    cache_kb = int(config.get("ce_db_cache_kb", 16384))
    try:
        conn.execute(f"PRAGMA cache_size=-{cache_kb}")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
    except Exception:
        pass


def ensure_emby_indexes(cursor: Any, commit_transaction: bool = True) -> int:
    """Create any missing additive `idx_ce_*` indexes on emby_*.db.

    Checks the full set of existing `idx_ce_%` indexes instead of a single sentinel
    so partial failures or newly added indexes are always detected and repaired.
    Returns the number of indexes created (0 if already complete or disabled).
    """
    if not config.is_enabled("ce_db_indexes"):
        return 0

    existing = {
        row[0]
        for row in cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_ce_%'"
        ).fetchall()
        if row and row[0]
    }
    missing = [(name, ddl) for name, ddl in EMBY_ADDITIVE_INDEXES if name not in existing]
    if not missing:
        return 0

    created = 0
    for _name, ddl in missing:
        cursor.execute(ddl)
        created += 1

    cursor.execute("ANALYZE")
    if commit_transaction:
        try:
            cursor.connection.commit()
            cursor.execute("BEGIN IMMEDIATE TRANSACTION")
        except Exception:
            pass
    return created


def drop_emby_indexes(cursor: Any) -> None:
    """Drop `idx_ce_*` indexes during bulk sync (paired with emby_db.delete_Index)."""
    for name, _ddl in EMBY_ADDITIVE_INDEXES:
        try:
            cursor.execute(f"DROP INDEX IF EXISTS {name}")
        except Exception:
            pass


def escape_like_prefix(prefix: str) -> str:
    """Escape SQLite LIKE wildcards (`\\`, `_`, `%`) and append a trailing `%`."""
    escaped = str(prefix).replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%")
    return f"{escaped}%"


def select_episode_ids_by_presentation_prefix(cursor: Any, prefix: str) -> list[tuple[Any, ...]]:
    """Query Episode EmbyIds by PresentationKey prefix using the covering index safely.

    SQLite disables B-tree index usage for a standalone `LIKE ? ESCAPE '\\'`. Combining
    an unescaped `LIKE ?` (which activates `idx_ce_Episode_PresentationKey`) with a second
    `LIKE ? ESCAPE '\\'` predicate preserves the 33.6x covering-index speedup while
    matching literal `_`, `%`, and `\\` characters accurately under `COLLATE NOCASE`.
    """
    if not prefix:
        return []
    raw_pattern = f"{prefix}%"
    escaped_pattern = escape_like_prefix(prefix)
    cursor.execute(
        "SELECT EmbyId FROM Episode WHERE EmbyPresentationKey LIKE ? AND EmbyPresentationKey LIKE ? ESCAPE '\\'",
        (raw_pattern, escaped_pattern),
    )
    return list(cursor.fetchall())


def replace_streamdata_rows(
    cursor: Any,
    emby_id: Any,
    media_sources_rows: Sequence[tuple[Any, ...]],
    video_rows: Sequence[tuple[Any, ...]],
    audio_rows: Sequence[tuple[Any, ...]],
    subtitle_rows: Sequence[tuple[Any, ...]],
) -> bool:
    """Update `MediaSources` and stream tables while preserving healed STRM streams (#599).

    Returns True when handled, or False when `ce_enabled` is off so upstream fallback runs.
    """
    if not config.is_enabled("ce_enabled"):
        return False

    cursor.execute("DELETE FROM MediaSources WHERE EmbyId = ?", (emby_id,))
    if media_sources_rows:
        cursor.executemany(
            "INSERT OR REPLACE INTO MediaSources (EmbyId, MediaSourceId, Path, Name, Size, IntroStart, IntroEnd, CreditsStart) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            media_sources_rows,
        )

    has_av = bool(video_rows or audio_rows)
    if has_av:
        cursor.execute("DELETE FROM VideoStreams WHERE EmbyId = ?", (emby_id,))
        cursor.execute("DELETE FROM AudioStreams WHERE EmbyId = ?", (emby_id,))
        cursor.execute("DELETE FROM Subtitles WHERE EmbyId = ?", (emby_id,))
        if video_rows:
            cursor.executemany(
                "INSERT OR REPLACE INTO VideoStreams (EmbyId, StreamIndex, Codec, BitRate, Width) VALUES (?, ?, ?, ?, ?)",
                video_rows,
            )
        if audio_rows:
            cursor.executemany(
                "INSERT OR REPLACE INTO AudioStreams (EmbyId, StreamIndex, DisplayTitle, Codec, BitRate) VALUES (?, ?, ?, ?, ?)",
                audio_rows,
            )
        if subtitle_rows:
            cursor.executemany(
                "INSERT OR REPLACE INTO Subtitles (EmbyId, StreamIndex, Codec, Language, DisplayTitle, External) VALUES (?, ?, ?, ?, ?, ?)",
                subtitle_rows,
            )
        return True

    # Incoming MediaSources carried no probed Video/Audio streams (e.g. unprobed STRM/ISO).
    # Keep existing healed VideoStreams/AudioStreams intact; only refresh Subtitles when
    # the item has no existing A/V stream rows (or has no existing subtitle rows).
    has_existing_av = (
        cursor.execute("SELECT 1 FROM VideoStreams WHERE EmbyId = ? LIMIT 1", (emby_id,)).fetchone()
        is not None
        or cursor.execute("SELECT 1 FROM AudioStreams WHERE EmbyId = ? LIMIT 1", (emby_id,)).fetchone()
        is not None
    )
    if not has_existing_av:
        cursor.execute("DELETE FROM Subtitles WHERE EmbyId = ?", (emby_id,))
        if subtitle_rows:
            cursor.executemany(
                "INSERT OR REPLACE INTO Subtitles (EmbyId, StreamIndex, Codec, Language, DisplayTitle, External) VALUES (?, ?, ?, ?, ?, ?)",
                subtitle_rows,
            )
    elif subtitle_rows:
        has_existing_subs = (
            cursor.execute("SELECT 1 FROM Subtitles WHERE EmbyId = ? LIMIT 1", (emby_id,)).fetchone()
            is not None
        )
        if not has_existing_subs:
            cursor.executemany(
                "INSERT OR REPLACE INTO Subtitles (EmbyId, StreamIndex, Codec, Language, DisplayTitle, External) VALUES (?, ?, ?, ?, ?, ?)",
                subtitle_rows,
            )
    return True
