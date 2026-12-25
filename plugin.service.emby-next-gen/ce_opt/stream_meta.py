"""CoreELEC avdvplus HDR / Dolby Vision Profile / Spatial Audio metadata enrichment.

Maps Emby 4.8+ stream fields (`VideoRangeType`, `ExtendedVideoSubType`, audio
`Profile` & `DisplayTitle`) into CoreELEC `avdvplus` extended `streamdetails`
columns (`strHdrTypeAlt`, `strDvProfile`, `strAudioProfile`) when present.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Any, Callable, Sequence

from . import config

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_CACHE_MAX = 8
_SCHEMA_CACHE: OrderedDict[Any, bool] = OrderedDict()

_DOVI_PROFILE_MAP = {
    "doviprofile42": ("4.2", "4.2"),
    "doviprofile50": ("5.0", "5"),
    "doviprofile76": ("7.6", "7"),
    "doviprofile81": ("8.1", "8.1"),
    "doviprofile84": ("8.4", "8.4"),
    "doviprofile92": ("9.2", "9.2"),
    "doviprofile10": ("10.0", "10"),
}

_DOVI_PROFILE_RE = re.compile(r"(?:dovi|dv)[\s._-]*profile[\s._-]*(\d+(?:\.\d+)?)", re.IGNORECASE)


def enrich_video_stream(raw_stream: dict[str, Any], stream_data: dict[str, Any]) -> dict[str, Any]:
    """Enrich upstream `StreamData` dict with Emby 4.8+ HDR10+/DV Profile metadata."""
    if not config.is_enabled("ce_avdvplus_badges"):
        return stream_data

    video_range = str(raw_stream.get("VideoRange") or "").strip().lower()
    range_type = str(raw_stream.get("VideoRangeType") or "").strip().lower()
    ext_type = str(raw_stream.get("ExtendedVideoType") or "").strip().lower()
    ext_sub = str(raw_stream.get("ExtendedVideoSubType") or "").strip().lower()
    title_blob = f"{raw_stream.get('DisplayTitle') or ''} {raw_stream.get('Title') or ''}".lower()

    hdr_type = stream_data.get("hdrtype")
    hdr_alt = ""
    dv_profile = ""
    hdr_detail = stream_data.get("hdrdetail") or ""

    # 1. Detect Dolby Vision & base compatibility layer
    is_dovi = (
        hdr_type == "dolbyvision"
        or "dovi" in range_type
        or "dolby" in video_range
        or ext_type == "dolbyvision"
        or "dolby vision" in title_blob
    )
    if is_dovi:
        hdr_type = "dolbyvision"
        if "hdr10plus" in range_type or "hdr10+" in title_blob:
            hdr_alt = "hdr10plus"
        elif "hdr10" in range_type or "el" in range_type:
            hdr_alt = "hdr10"
        elif "hlg" in range_type:
            hdr_alt = "hlg"

        if ext_sub in _DOVI_PROFILE_MAP:
            dv_profile, detail = _DOVI_PROFILE_MAP[ext_sub]
            if not hdr_detail:
                hdr_detail = detail
        else:
            m = _DOVI_PROFILE_RE.search(f"{ext_sub} {title_blob}")
            if m:
                raw_p = m.group(1)
                dv_profile = raw_p if "." in raw_p else f"{raw_p}.0"
                if not hdr_detail:
                    hdr_detail = raw_p
    else:
        # 2. Detect HDR10+ / HDR10 / HLG (including Emby 4.8+ where VideoRange="HDR")
        is_hdr10plus = (
            range_type == "hdr10plus"
            or ext_type == "hdr10plus"
            or "hdr10+" in video_range
            or "hdr10plus" in video_range
            or "hdr10+" in title_blob
        )
        if is_hdr10plus:
            hdr_type = "hdr10"
            hdr_alt = "hdr10plus"
        elif not hdr_type:
            if range_type == "hlg" or ext_type == "hyperloggamma" or video_range == "hlg":
                hdr_type = "hlg"
            elif range_type == "hdr10" or ext_type == "hdr10" or video_range in ("hdr", "hdr10", "hdr 10"):
                hdr_type = "hdr10"

    stream_data["hdrtype"] = hdr_type
    stream_data["hdrdetail"] = hdr_detail
    stream_data["ce_hdr_alt"] = hdr_alt
    stream_data["ce_dv_profile"] = dv_profile
    return stream_data


def enrich_audio_stream(raw_stream: dict[str, Any], stream_data: dict[str, Any]) -> dict[str, Any]:
    """Enrich upstream audio `StreamData` dict with Dolby Atmos / DTS:X / codec profile."""
    if not config.is_enabled("ce_avdvplus_badges"):
        return stream_data

    codec = str(stream_data.get("codec") or "").lower()
    profile_raw = str(raw_stream.get("Profile") or "").strip()
    display = str(raw_stream.get("DisplayTitle") or "")
    title = str(raw_stream.get("Title") or "")
    blob = f"{profile_raw} {display} {title}".lower()

    audio_profile = ""
    if "atmos" in blob:
        audio_profile = "Dolby Atmos"
    elif "dts:x" in blob or "dts-x" in blob or "dtsx" in blob:
        audio_profile = "DTS:X"
    elif codec == "dtshd_ma" or "dts-hd ma" in blob:
        audio_profile = "DTS-HD MA"
    elif codec == "dtshd_hra" or "dts-hd hra" in blob:
        audio_profile = "DTS-HD HRA"
    elif codec == "truehd":
        audio_profile = "Dolby TrueHD"
    elif codec == "aac":
        pl = profile_raw.lower()
        if pl == "lc" or "aac-lc" in blob:
            audio_profile = "AAC-LC"
        elif "he-aac" in pl or "he-aac" in blob:
            audio_profile = "HE-AAC"

    stream_data["ce_audio_profile"] = audio_profile
    return stream_data


def has_avdvplus_streamdetails_columns(cursor: Any) -> bool:
    """Return True if the video DB's `streamdetails` table has avdvplus extended columns.

    Keys a small bounded LRU directly on the live connection object (never raw `id()`),
    so CPython `sqlite3.Connection` instances (which are non-weakrefable) still hit the
    in-memory cache with zero address-reuse collisions.
    """
    conn_obj = getattr(cursor, "connection", cursor)
    cacheable = True
    try:
        with _SCHEMA_LOCK:
            cached = _SCHEMA_CACHE.get(conn_obj)
            if cached is not None:
                _SCHEMA_CACHE.move_to_end(conn_obj)
    except TypeError:
        cacheable = False
        cached = None
    if cached is not None:
        return cached

    try:
        cols = {row[1] for row in cursor.execute("PRAGMA table_info(streamdetails)").fetchall()}
        supported = {"strHdrTypeAlt", "strDvProfile", "strAudioProfile"}.issubset(cols)
    except Exception:
        supported = False

    if cacheable:
        try:
            with _SCHEMA_LOCK:
                _SCHEMA_CACHE[conn_obj] = supported
                _SCHEMA_CACHE.move_to_end(conn_obj)
                while len(_SCHEMA_CACHE) > _SCHEMA_CACHE_MAX:
                    _SCHEMA_CACHE.popitem(last=False)
        except TypeError:
            pass
    return supported


def clear_schema_cache() -> None:
    with _SCHEMA_LOCK:
        _SCHEMA_CACHE.clear()


def has_kodi_streamdetails(media_source: Any, video_db_version: int = 131) -> bool:
    """Return True iff `media_source` carries at least one stream Kodi writes to `streamdetails`.

    Prevents upstream #599 regressions where an unprobed STRM/ISO (or one carrying only
    external sidecar subtitles on Kodi < 149) erases Kodi's playback-probed `streamdetails`.
    """
    if not isinstance(media_source, dict):
        return False
    ks = media_source.get("KodiStreams")
    if not isinstance(ks, dict):
        return False
    if ks.get("Video") or ks.get("Audio"):
        return True
    subs = ks.get("Subtitle") or ()
    if video_db_version >= 149:
        return bool(subs)
    return any(str(track.get("external", "0")) == "0" for track in subs if isinstance(track, dict))


def write_avdvplus_streamdetails(
    cursor: Any,
    kodi_file_id: int,
    videostream: Sequence[dict[str, Any]],
    audiostream: Sequence[dict[str, Any]],
    subtitlestream: Sequence[dict[str, Any]],
    runtime: Any,
    video_db_version: int = 131,
) -> bool:
    """Write `streamdetails` including avdvplus extended columns when supported.

    Returns True if handled (caller should return early), False to fall back to
    upstream `VideoDatabase.add_streams()`.
    """
    if not config.is_enabled("ce_avdvplus_badges"):
        return False
    # Kodi 22 (v144+) has its own native strHdrDetail schema; let upstream handle it
    if video_db_version >= 144:
        return False
    if not has_avdvplus_streamdetails_columns(cursor):
        return False

    rows = []

    for track in videostream:
        rows.append(
            (
                kodi_file_id,
                0,
                track.get("codec"),
                track.get("aspect"),
                track.get("width"),
                track.get("height"),
                runtime,
                track.get("stereomode"),
                track.get("language"),
                track.get("hdrtype"),
                track.get("ce_hdr_alt", "") or None,
                track.get("ce_dv_profile", "") or None,
                None,
                None,
                None,
                None,
                None,
            )
        )

    for track in audiostream:
        rows.append(
            (
                kodi_file_id,
                1,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
                track.get("codec"),
                track.get("channels"),
                track.get("language"),
                track.get("ce_audio_profile", "") or None,
                None,
            )
        )

    for track in subtitlestream:
        if str(track.get("external", "0")) == "0":
            rows.append(
                (
                    kodi_file_id,
                    2,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    track.get("language"),
                )
            )

    if rows:
        cursor.execute("DELETE FROM streamdetails WHERE idFile = ?", (kodi_file_id,))
        cursor.executemany(
            "INSERT INTO streamdetails("
            "idFile, iStreamType, strVideoCodec, fVideoAspect, iVideoWidth, iVideoHeight, "
            "iVideoDuration, strStereoMode, strVideoLanguage, strHdrType, strHdrTypeAlt, strDvProfile, "
            "strAudioCodec, iAudioChannels, strAudioLanguage, strAudioProfile, strSubtitleLanguage"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return True


_BACKFILL_STRICT_AUDIO_CODECS = ("truehd", "dtshd_ma", "dtshd_hra")
_BACKFILL_BROAD_AUDIO_CODECS = ("truehd", "dtshd_ma", "dtshd_hra", "eac3", "dca", "dts", "aac")


def find_avdvplus_backfill_file_ids(video_cur: Any, include_broad: bool = False) -> list[int]:
    """Find Kodi `idFile` values in `streamdetails` missing avdvplus extended badge columns.

    By default (`include_broad=False`) uses strict zero-false-positive criteria:
    - Dolby Vision video tracks with empty `strDvProfile`
    - TrueHD / DTS-HD MA / DTS-HD HRA audio tracks with empty `strAudioProfile`
    When `include_broad=True`, also includes HDR10 (potential HDR10+) and EAC3/DTS/AAC tracks.
    """
    if not has_avdvplus_streamdetails_columns(video_cur):
        return []

    if include_broad:
        audio_ph = ",".join("?" for _ in _BACKFILL_BROAD_AUDIO_CODECS)
        sql = (
            "SELECT DISTINCT idFile FROM streamdetails WHERE "
            "(iStreamType = 0 AND LOWER(IFNULL(strHdrType, '')) IN ('dolbyvision', 'hdr10', 'hlg') "
            " AND IFNULL(strDvProfile, '') = '' AND IFNULL(strHdrTypeAlt, '') = '') "
            f"OR (iStreamType = 1 AND LOWER(IFNULL(strAudioCodec, '')) IN ({audio_ph}) "
            " AND IFNULL(strAudioProfile, '') = '')"
        )
        rows = video_cur.execute(sql, _BACKFILL_BROAD_AUDIO_CODECS).fetchall()
    else:
        audio_ph = ",".join("?" for _ in _BACKFILL_STRICT_AUDIO_CODECS)
        sql = (
            "SELECT DISTINCT idFile FROM streamdetails WHERE "
            "(iStreamType = 0 AND LOWER(IFNULL(strHdrType, '')) = 'dolbyvision' "
            " AND IFNULL(strDvProfile, '') = '') "
            f"OR (iStreamType = 1 AND LOWER(IFNULL(strAudioCodec, '')) IN ({audio_ph}) "
            " AND IFNULL(strAudioProfile, '') = '')"
        )
        rows = video_cur.execute(sql, _BACKFILL_STRICT_AUDIO_CODECS).fetchall()

    return [int(r[0]) for r in rows if r and r[0] is not None]


def _norm_basename(raw_path: str) -> str:
    if not raw_path:
        return ""
    clean = str(raw_path).split("|", 1)[0].split("?", 1)[0].replace("\\", "/").rstrip("/")
    return clean.rsplit("/", 1)[-1].lower() if clean else ""


def _norm_audio_codec(codec: str) -> str:
    c = str(codec or "").strip().lower()
    if c in ("dca", "dts", "dtshd_ma", "dtshd_hra", "dts-hd", "dts-hd ma", "dts-hd hra"):
        return "dts"
    if c in ("eac3", "ec3", "e-ac-3"):
        return "eac3"
    if c in ("ac3", "ac-3"):
        return "ac3"
    return c


def find_avdvplus_backfill_candidates(
    emby_cur: Any,
    video_cur: Any,
    include_broad: bool = False,
) -> list[tuple[str, int, str]]:
    """Map missing-badge Kodi `idFile` rows back to `(EmbyId, KodiFileId, file_hint)` tuples."""
    file_ids = find_avdvplus_backfill_file_ids(video_cur, include_broad=include_broad)
    if not file_ids:
        return []

    file_hints: dict[int, str] = {}
    for i in range(0, len(file_ids), 500):
        chunk = file_ids[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        try:
            for fid, fname in video_cur.execute(
                f"SELECT idFile, strFilename FROM files WHERE idFile IN ({ph})",
                chunk,
            ).fetchall():
                if fid and fname:
                    file_hints[int(fid)] = str(fname)
        except Exception:
            break

    found: dict[int, str] = {}
    for table in ("Movie", "Episode", "Video"):
        for i in range(0, len(file_ids), 500):
            chunk = file_ids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            try:
                rows = emby_cur.execute(
                    f"SELECT EmbyId, KodiFileId FROM {table} WHERE KodiFileId IN ({ph})",
                    chunk,
                ).fetchall()
            except Exception:
                continue
            for emby_id, kodi_file_id in rows:
                if emby_id and kodi_file_id:
                    found.setdefault(int(kodi_file_id), str(emby_id))

    return [(found[fid], fid, file_hints.get(fid, "")) for fid in file_ids if fid in found]


_LOCAL_LOSSLESS_AUDIO_FALLBACK: dict[str, str] = {
    "dtshd_ma": "DTS-HD MA",
    "dtshd_hra": "DTS-HD HRA",
    "truehd": "Dolby TrueHD",
}


def _extract_item_media_streams_status(
    emby_item: dict[str, Any],
    file_hint: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Return `(status, streams)` where status is `'ok'`, `'ambiguous'`, or `'empty'`."""
    sources = emby_item.get("MediaSources")
    if isinstance(sources, list):
        valid_sources = [
            src
            for src in sources
            if isinstance(src, dict) and isinstance(src.get("MediaStreams"), list) and src.get("MediaStreams")
        ]
        if len(valid_sources) == 1:
            return "ok", [s for s in valid_sources[0]["MediaStreams"] if isinstance(s, dict)]
        if len(valid_sources) > 1:
            # Multiversion safety: match target version explicitly; skip ambiguous sources.
            target_base = _norm_basename(file_hint)
            if not target_base:
                return "ambiguous", []
            matched = []
            for src in valid_sources:
                src_base = _norm_basename(str(src.get("Path") or ""))
                src_name = _norm_basename(str(src.get("Name") or ""))
                if target_base == src_base or (src_name and target_base == src_name):
                    matched.append(src)
            if len(matched) == 1:
                return "ok", [s for s in matched[0]["MediaStreams"] if isinstance(s, dict)]
            return "ambiguous", []

    streams = emby_item.get("MediaStreams")
    if isinstance(streams, list) and streams:
        return "ok", [s for s in streams if isinstance(s, dict)]
    return "empty", []


def _extract_item_media_streams(emby_item: dict[str, Any], file_hint: str = "") -> list[dict[str, Any]]:
    _status, streams = _extract_item_media_streams_status(emby_item, file_hint=file_hint)
    return streams


def apply_avdvplus_badges_from_item(
    video_cur: Any,
    kodi_file_id: int,
    emby_item: dict[str, Any],
    file_hint: str = "",
) -> bool:
    """Fill missing `strHdrType`/`strHdrTypeAlt`/`strDvProfile`/`strAudioProfile` in-place.

    Strictly fill-missing-only (never overwrites populated badge columns) and matches
    audio tracks consistently with `core/common.py` (`Type in ('Audio', 'Default')`)
    with codec verification to avoid track-alignment drift.

    When Emby reports zero streams (e.g. locally-played STRM/file unprobed on Emby),
    falls back safely to codec-certain lossless audio labels (`dtshd_ma`, `dtshd_hra`,
    `truehd`) without ever guessing ambiguous multiversion items.
    """
    if not config.is_enabled("ce_avdvplus_badges"):
        return False
    if not has_avdvplus_streamdetails_columns(video_cur):
        return False

    status, raw_streams = _extract_item_media_streams_status(emby_item, file_hint=file_hint)
    if status == "ambiguous":
        return False

    raw_videos = [s for s in raw_streams if str(s.get("Type") or "").lower() == "video"]
    raw_audios = [s for s in raw_streams if str(s.get("Type") or "").lower() in ("audio", "default")]

    existing_rows = video_cur.execute(
        "SELECT rowid, iStreamType, strHdrType, strHdrTypeAlt, strDvProfile, strAudioCodec, strAudioProfile "
        "FROM streamdetails WHERE idFile = ? ORDER BY rowid ASC",
        (kodi_file_id,),
    ).fetchall()
    if not existing_rows:
        return False

    v_idx = 0
    used_audio_indices: set[int] = set()
    next_audio_pos = 0
    changed = False

    for rowid, stype, cur_hdr, cur_alt, cur_dv, cur_acodec, cur_aprof in existing_rows:
        if stype == 0 and v_idx < len(raw_videos):
            enriched = enrich_video_stream(raw_videos[v_idx], {"hdrtype": cur_hdr or ""})
            v_idx += 1
            # Fill missing badge fields only; preserve already populated values
            new_hdr = cur_hdr or enriched.get("hdrtype")
            new_alt = cur_alt or enriched.get("ce_hdr_alt")
            new_dv = cur_dv or enriched.get("ce_dv_profile")
            if (new_hdr or "") != (cur_hdr or "") or (new_alt or "") != (cur_alt or "") or (new_dv or "") != (cur_dv or ""):
                video_cur.execute(
                    "UPDATE streamdetails SET strHdrType = ?, strHdrTypeAlt = ?, strDvProfile = ? WHERE rowid = ?",
                    (new_hdr or None, new_alt or None, new_dv or None, rowid),
                )
                changed = True
        elif stype == 1:
            if cur_aprof:
                # Track already has a populated audio profile; advance cursor if aligned
                if next_audio_pos < len(raw_audios):
                    used_audio_indices.add(next_audio_pos)
                    next_audio_pos += 1
                continue

            new_aprof = ""
            if raw_audios:
                cur_norm = _norm_audio_codec(cur_acodec or "")
                matched_idx: int | None = None
                if next_audio_pos < len(raw_audios) and next_audio_pos not in used_audio_indices:
                    cand_norm = _norm_audio_codec(str(raw_audios[next_audio_pos].get("Codec") or ""))
                    if not cur_norm or not cand_norm or cur_norm == cand_norm:
                        matched_idx = next_audio_pos
                if matched_idx is None and cur_norm:
                    for idx, raw_a in enumerate(raw_audios):
                        if idx in used_audio_indices:
                            continue
                        if _norm_audio_codec(str(raw_a.get("Codec") or "")) == cur_norm:
                            matched_idx = idx
                            break
                if matched_idx is not None:
                    used_audio_indices.add(matched_idx)
                    next_audio_pos = max(next_audio_pos, matched_idx + 1)
                    raw_a = raw_audios[matched_idx]
                    codec_hint = cur_acodec or str(raw_a.get("Codec") or "").lower()
                    enriched = enrich_audio_stream(raw_a, {"codec": codec_hint})
                    new_aprof = enriched.get("ce_audio_profile") or ""

            if not new_aprof:
                # Codec-certain fallback when Emby has no streams or omits this track
                new_aprof = _LOCAL_LOSSLESS_AUDIO_FALLBACK.get(str(cur_acodec or "").strip().lower(), "")

            if new_aprof:
                video_cur.execute(
                    "UPDATE streamdetails SET strAudioProfile = ? WHERE rowid = ?",
                    (new_aprof, rowid),
                )
                changed = True

    return changed


def backfill_avdvplus_badges(
    candidates: Sequence[tuple[Any, ...]],
    fetch_items_fn: Callable[[list[str]], list[dict[str, Any]] | None],
    apply_batch_fn: Callable[[list[tuple[Any, ...]]], int],
    batch_size: int = 100,
    progress_cb: Callable[[int, int, int], bool | None] | None = None,
) -> dict[str, int]:
    """Incrementally fetch Emby stream metadata in batches and apply badges without holding DB locks over HTTP."""
    total = len(candidates)
    if total == 0:
        return {
            "candidates": 0,
            "processed": 0,
            "fetched": 0,
            "updated": 0,
            "missing": 0,
            "failed": 0,
            "cancelled": 0,
        }

    step = max(1, int(batch_size))
    processed = 0
    fetched = 0
    updated = 0
    missing = 0
    failed = 0
    cancelled = 0

    for i in range(0, total, step):
        chunk = candidates[i : i + step]
        id_to_meta: dict[str, tuple[int, str]] = {}
        for entry in chunk:
            eid = str(entry[0])
            fid = int(entry[1])
            hint = str(entry[2]) if len(entry) > 2 and entry[2] else ""
            id_to_meta[eid] = (fid, hint)

        try:
            items = fetch_items_fn(list(id_to_meta.keys()))
        except Exception:
            items = None

        if items is None:
            failed += len(chunk)
        else:
            returned_ids: set[str] = set()
            matched_batch: list[tuple[int, dict[str, Any], str]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                eid = str(item.get("Id") or "")
                meta = id_to_meta.get(eid)
                if meta is not None and eid not in returned_ids:
                    returned_ids.add(eid)
                    matched_batch.append((meta[0], item, meta[1]))

            fetched += len(returned_ids)
            missing += max(0, len(id_to_meta) - len(returned_ids))

            if matched_batch:
                updated += int(apply_batch_fn(matched_batch))

        processed += len(chunk)
        if progress_cb is not None:
            cont = progress_cb(processed, total, updated)
            if cont is False:
                cancelled = 1
                break

    return {
        "candidates": total,
        "processed": processed,
        "fetched": fetched,
        "updated": updated,
        "missing": missing,
        "failed": failed,
        "cancelled": cancelled,
    }
