"""STRM / HTTP 302 path normalization and smart multiversion selection.

Handles:
1. Fixing upstream double-pipe `|redirect-limit=...` corruption on HTTP/STRM paths.
2. Safe RFC-3986 percent-encoding of HTTP 307 Location URLs (Chinese/spaces in cloud URLs).
3. Smart multiversion selection for mixed LAN SMB + cloud STRM libraries.
"""

from __future__ import annotations

import re
from typing import Any, Sequence
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from . import config, safety

_DV_TEXT_RE = re.compile(r"(?<![a-z0-9])(dv|dovi|dolby[\s._-]*vision)(?![a-z0-9])", re.IGNORECASE)
_HDR10PLUS_TEXT_RE = re.compile(r"(?<![a-z0-9])(hdr10\+|hdr10plus|hdr10[\s._-]*plus)(?![a-z0-9])", re.IGNORECASE)
_HDR_TEXT_RE = re.compile(r"(?<![a-z0-9])(hdr10|hdr|hlg)(?![a-z0-9])", re.IGNORECASE)
_REMUX_RE = re.compile(r"(?<![a-z0-9])(remux|bdmv|bluray[\s._-]*disc|uhd[\s._-]*bd)(?![a-z0-9])", re.IGNORECASE)
_BARE_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def is_local_path(path: str) -> bool:
    """Return True if path points to LAN/local storage rather than HTTP/STRM/plugin."""
    if not path:
        return False
    low = path.strip().lower()
    if low.startswith(("http://", "https://", "plugin://", "dav://", "davs://")):
        return False
    if low.startswith(("\\\\", "smb://", "nfs://", "afp://", "/")):
        return True
    return False


def _append_kodi_pipe_options(url: str, extra_params: str) -> str:
    """Append Kodi curl pipe options cleanly without duplicating `|` or existing keys."""
    if not url:
        return url
    if "|" not in url:
        return f"{url}|{extra_params}"

    base, existing = url.split("|", 1)
    pairs: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    for token in (existing + "&" + extra_params).split("&"):
        if not token:
            continue
        k, sep, v = token.partition("=")
        kl = k.lower()
        if kl in seen:
            pairs[seen[kl]] = (k, v if sep else "")
        else:
            seen[kl] = len(pairs)
            pairs.append((k, v if sep else ""))
    merged = "&".join(f"{k}={v}" if v != "" else k for k, v in pairs)
    return f"{base}|{merged}"


def finalize_http_paths(
    item: dict[str, Any],
    is_http_by_emby: bool,
    follow_http: bool,
    follow_http_timeout: int,
) -> bool:
    """Normalize local proxy & STRM HTTP curl pipe options on `Item`.

    Fixes upstream bug where `core/common.py:378-392` appended `|redirect-limit=...`
    twice when `KodiPath` started with `http://127.0.0.1:57342/` and `followhttp`
    was enabled. Returns True when applied, False to let upstream code run.
    """
    if not config.is_enabled("ce_strm_path_fix"):
        return False

    kodi_path = item.get("KodiPath", "")
    is_proxy = kodi_path.startswith("http://127.0.0.1:57342/") or kodi_path.startswith("dav://127.0.0.1:57342/")
    is_audio = item.get("Type") == "Audio"

    if is_http_by_emby and follow_http:
        timeout = max(int(follow_http_timeout or 0), int(config.get("ce_strm_timeout", 15)))
        kodi_path = kodi_path.replace("/emby_addon_mode/", "http://127.0.0.1:57342/").replace(
            "dav://127.0.0.1:57342/", "http://127.0.0.1:57342/"
        )
        item["KodiPath"] = kodi_path
        item["KodiFullPath"] = f"{kodi_path}{item.get('KodiFilename', '')}"
        opts = f"redirect-limit=1000&failonerror=false&connection-timeout={timeout}"
        item["KodiFullPath"] = _append_kodi_pipe_options(item["KodiFullPath"], opts)
        item["KodiPath"] = _append_kodi_pipe_options(item["KodiPath"], opts)
        if "KodiPathParent" in item:
            item["KodiPathParent"] = _append_kodi_pipe_options(item["KodiPathParent"], opts)
        return True

    if is_proxy and not is_audio:
        opts = "redirect-limit=1000&failonerror=false"
        if is_http_by_emby:
            timeout = int(config.get("ce_strm_timeout", 15))
            opts += f"&connection-timeout={timeout}"
        item["KodiFullPath"] = _append_kodi_pipe_options(item.get("KodiFullPath", ""), opts)
        item["KodiPath"] = _append_kodi_pipe_options(kodi_path, opts)
        if "KodiPathParent" in item:
            item["KodiPathParent"] = _append_kodi_pipe_options(item["KodiPathParent"], opts)
        return True

    return True


def _escape_bare_percent(text: str) -> str:
    return _BARE_PERCENT_RE.sub("%25", text)


def prepare_redirect_location(raw_url: str) -> str:
    """Safely percent-encode spaces/non-ASCII chars and bare `%` in HTTP 307
    Location headers while preserving already-encoded `%XX` sequences and URL structure.
    """
    if not raw_url or not config.is_enabled("ce_strm_path_fix"):
        return raw_url
    url = raw_url.strip()
    try:
        parts = urlsplit(url)
        if not parts.scheme or not parts.netloc:
            return url
        safe_path = quote(_escape_bare_percent(parts.path), safe="/:@!$&'()*+,;=-._~%")
        safe_query = quote(_escape_bare_percent(parts.query), safe="=&/:@!$'()*+,;?-._~%")
        safe_frag = quote(_escape_bare_percent(parts.fragment), safe="/:?@-._~%")
        return urlunsplit((parts.scheme, parts.netloc, safe_path, safe_query, safe_frag))
    except Exception:
        return url


def _clean_free_text(text: str) -> str:
    """Strip Kodi pipe options and URL query strings, then decode percent-encoding once."""
    if not text:
        return ""
    tokens = []
    for part in str(text).split():
        base = part.split("|", 1)[0].split("?", 1)[0]
        if "%" in base:
            try:
                base = unquote(base)
            except Exception:
                pass
        tokens.append(base)
    return " ".join(tokens)


def infer_hdr_rank(text: str, video_stream: dict[str, Any] | None = None) -> int:
    """Rank dynamic range quality for avdvplus playback: DV(4) > HDR10+(3) > HDR/HLG(2) > SDR(0).

    Separates structured Emby/Kodi stream fields (allowing values like `DOVIWithHDR10`)
    from free-text filenames/titles (requiring strict token boundaries and single-pass
    URL percent-decoding so `HDR10%2B` matches HDR10+ while `DVD` / `endovis` stay SDR).
    """
    if isinstance(video_stream, dict):
        # 1. Structured Emby / enriched Kodi stream metadata
        hdrtype = str(video_stream.get("hdrtype") or "").strip().lower()
        hdr_alt = str(video_stream.get("ce_hdr_alt") or "").strip().lower()
        dv_prof = str(video_stream.get("ce_dv_profile") or "").strip()
        range_type = str(video_stream.get("VideoRangeType") or "").strip().lower()
        ext_type = str(video_stream.get("ExtendedVideoType") or "").strip().lower()
        v_range = str(video_stream.get("VideoRange") or "").strip().lower()

        if (
            hdrtype == "dolbyvision"
            or dv_prof
            or "dovi" in range_type
            or ext_type == "dolbyvision"
            or "dolby" in v_range
        ):
            return 4
        if hdr_alt == "hdr10plus" or range_type == "hdr10plus" or ext_type == "hdr10plus" or "hdr10+" in v_range:
            return 3
        if hdrtype in ("hdr10", "hlg") or range_type in ("hdr10", "hlg") or ext_type in ("hdr10", "hyperloggamma") or v_range in ("hdr", "hdr10", "hlg"):
            return 2

        extra_titles = " ".join(
            str(video_stream.get(k) or "") for k in ("DisplayTitle", "Title") if video_stream.get(k)
        )
        if extra_titles:
            text = f"{text or ''} {extra_titles}"

    clean = _clean_free_text(text)
    if not clean:
        return 0
    if _DV_TEXT_RE.search(clean):
        return 4
    if _HDR10PLUS_TEXT_RE.search(clean):
        return 3
    if _HDR_TEXT_RE.search(clean):
        return 2
    return 0


def infer_remux_rank(text: str) -> int:
    """Return 1 if version title/path indicates a lossless REMUX or disc rip."""
    return 1 if _REMUX_RE.search(_clean_free_text(text)) else 0


def _score_source(
    path: str,
    name: str,
    width: int,
    bitrate: int,
    size: int,
    policy: str,
    video_stream: dict[str, Any] | None = None,
) -> tuple[int, int, int, int, int, int]:
    blob = f"{name} {path}"
    eff_width = width if width > 0 else safety.infer_width_from_text(blob)
    local_flag = 1 if is_local_path(path) else 0
    if config.is_enabled("ce_avdvplus_badges"):
        hdr_rank = infer_hdr_rank(blob, video_stream)
        remux_rank = infer_remux_rank(blob)
    else:
        hdr_rank = 0
        remux_rank = 0

    if policy == "prefer_local":
        return (local_flag, eff_width, hdr_rank, remux_rank, bitrate, size)
    # prefer_resolution
    return (eff_width, hdr_rank, local_flag, remux_rank, bitrate, size)


def select_best_mediasource_webservice(media_sources: Sequence[Any]) -> int:
    """Select best MediaSource index for webservice MetaData respecting `ce_multiversion_policy`."""
    policy = str(config.get("ce_multiversion_policy", "prefer_local")) if config.get("ce_enabled", True) else "upstream"
    if policy == "upstream" or not media_sources:
        return safety.safe_highest_resolution_index_webservice(media_sources)

    best_idx = 0
    best_score = (-1, -1, -1, -1, -1, -1)
    for idx, source in enumerate(media_sources):
        info = source[0] if len(source) > 0 and isinstance(source[0], dict) else {}
        vstreams = source[1] if len(source) > 1 and source[1] else []
        v0 = vstreams[0] if vstreams and isinstance(vstreams[0], dict) else {}
        score = _score_source(
            path=str(info.get("Path") or ""),
            name=str(info.get("Name") or ""),
            width=safety.safe_int(v0.get("Width"), 0),
            bitrate=safety.safe_int(v0.get("BitRate"), 0),
            size=safety.safe_int(info.get("Size"), 0),
            policy=policy,
            video_stream=v0,
        )
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def select_best_mediasource_native(media_sources: Sequence[Any], video_streams: Sequence[Any]) -> int:
    """Select best MediaSource index for native direct-path playback."""
    policy = str(config.get("ce_multiversion_policy", "prefer_local")) if config.get("ce_enabled", True) else "upstream"
    if policy == "upstream" or not media_sources:
        return safety.safe_highest_resolution_index_native(media_sources, video_streams)

    best_idx = 0
    best_score = (-1, -1, -1, -1, -1, -1)
    for idx, source in enumerate(media_sources):
        path = str(source[2] or "") if len(source) > 2 else ""
        name = str(source[3] or "") if len(source) > 3 else ""
        size = safety.safe_int(source[4], 0) if len(source) > 4 else 0
        width = 0
        bitrate = 0
        if video_streams and idx < len(video_streams):
            width = safety.safe_int(video_streams[idx][4], 0)
            bitrate = safety.safe_int(video_streams[idx][3], 0)
        score = _score_source(path, name, width, bitrate, size, policy)
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _source_descriptor(path: str, source: dict[str, Any] | None) -> tuple[str, dict[str, Any] | None]:
    if not isinstance(source, dict):
        return path, None
    raw_path = str(source.get("Path") or "")
    name = str(source.get("Name") or "")
    blob = " ".join(p for p in (name, raw_path, path) if p)
    kodi_streams = source.get("KodiStreams")
    vstream = None
    if isinstance(kodi_streams, dict):
        vids = kodi_streams.get("Video")
        if isinstance(vids, list) and vids and isinstance(vids[0], dict):
            vstream = vids[0]
    if vstream is None:
        mstreams = source.get("MediaStreams")
        if isinstance(mstreams, list):
            for ms in mstreams:
                if isinstance(ms, dict) and str(ms.get("Type") or "").lower() == "video":
                    vstream = ms
                    break
    return blob, vstream


def should_prefer_movie_version(
    cand_path: str,
    cand_width: int,
    cur_path: str,
    cur_width: int,
    cand_source: dict[str, Any] | None = None,
    cur_source: dict[str, Any] | None = None,
) -> bool:
    """Decide whether candidate movie version should replace current default in `add_multiversion`.

    Fixes upstream bug where `cur_width == 0` (unprobed STRM) prevented upgrading
    to a probed higher-resolution or local SMB version.
    """
    policy = str(config.get("ce_multiversion_policy", "prefer_local")) if config.get("ce_enabled", True) else "upstream"
    cand_blob, cand_vs = _source_descriptor(cand_path, cand_source)
    cur_blob, cur_vs = _source_descriptor(cur_path, cur_source)

    cand_w = safety.safe_int(cand_width, 0) or safety.infer_width_from_text(cand_blob)
    cur_w = safety.safe_int(cur_width, 0) or safety.infer_width_from_text(cur_blob)

    if policy == "upstream":
        return cand_w > cur_w

    cand_local_path = str(cand_source.get("Path") or cand_path) if isinstance(cand_source, dict) else cand_path
    cur_local_path = str(cur_source.get("Path") or cur_path) if isinstance(cur_source, dict) else cur_path
    cand_local = 1 if is_local_path(cand_local_path) else 0
    cur_local = 1 if is_local_path(cur_local_path) else 0
    if config.is_enabled("ce_avdvplus_badges"):
        cand_hdr = infer_hdr_rank(cand_blob, cand_vs)
        cur_hdr = infer_hdr_rank(cur_blob, cur_vs)
        cand_remux = infer_remux_rank(cand_blob)
        cur_remux = infer_remux_rank(cur_blob)
    else:
        cand_hdr = cur_hdr = cand_remux = cur_remux = 0

    if policy == "prefer_local":
        return (cand_local, cand_w, cand_hdr, cand_remux) > (cur_local, cur_w, cur_hdr, cur_remux)
    # prefer_resolution
    return (cand_w, cand_hdr, cand_local, cand_remux) > (cur_w, cur_hdr, cur_local, cur_remux)


def format_version_label(name: str, size_text: str, path: str) -> str:
    """Format a clear multiversion selection label indicating local SMB vs cloud STRM & HDR tier."""
    if not config.get("ce_enabled", True):
        return f"{name} - {size_text} - {path}"
    tag = "[SMB]" if is_local_path(path) else "[STRM]"
    hdr_badge = ""
    if config.is_enabled("ce_avdvplus_badges"):
        rank = infer_hdr_rank(f"{name} {path}")
        if rank == 4:
            hdr_badge = "[DV] "
        elif rank == 3:
            hdr_badge = "[HDR10+] "
        elif rank == 2:
            hdr_badge = "[HDR] "
    return f"{tag} {hdr_badge}{name} - {size_text} - {path}"
