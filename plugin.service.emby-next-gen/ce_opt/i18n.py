"""Lightweight localization helper for YoEmby ce_opt UI & diagnostics.

Works both inside Kodi (resolving strings from `strings.po` via `xbmcaddon`)
and offline in unit tests / CLI diagnostics (with optional forced locale).
"""

from __future__ import annotations

from typing import Any

try:
    import xbmc  # type: ignore
except ImportError:
    xbmc = None  # type: ignore[assignment]

try:
    import xbmcaddon  # type: ignore
except ImportError:
    xbmcaddon = None  # type: ignore[assignment]

_ADDON: Any = None
_LOCALE_OVERRIDE: str | None = None


def set_locale_override(locale: str | None) -> None:
    """Force UI language ('zh' | 'en' | None) for deterministic unit tests."""
    global _LOCALE_OVERRIDE
    _LOCALE_OVERRIDE = locale


def reset_state() -> None:
    """Reset cached addon handle and locale override (for tests)."""
    global _ADDON, _LOCALE_OVERRIDE
    _ADDON = None
    _LOCALE_OVERRIDE = None


def is_chinese_ui() -> bool:
    """Return True if the active Kodi UI language is Chinese (default True offline)."""
    if _LOCALE_OVERRIDE is not None:
        return _LOCALE_OVERRIDE.lower().startswith("zh")
    if xbmc is not None:
        try:
            lang = str(xbmc.getLanguage(xbmc.ISO_639_1) or "").strip().lower()
            if lang:
                return lang.startswith("zh")
            name = str(xbmc.getLanguage() or "").strip().lower()
            if name:
                return "chinese" in name or "zh" in name
        except Exception:
            pass
    return True


def pick(zh_text: str, en_text: str) -> str:
    """Choose Chinese or English text based on active Kodi UI language."""
    return zh_text if is_chinese_ui() else en_text


def tr(msg_id: int, fallback: str, *args: Any) -> str:
    """Resolve localized addon string from `strings.po`, falling back cleanly offline."""
    global _ADDON
    text = ""
    if _LOCALE_OVERRIDE is None and xbmcaddon is not None:
        try:
            if _ADDON is None:
                _ADDON = xbmcaddon.Addon("plugin.service.emby-next-gen")
            text = _ADDON.getLocalizedString(msg_id) or ""
        except Exception:
            text = ""
    resolved = text or fallback
    if args:
        try:
            return resolved.format(*args)
        except Exception:
            return resolved
    return resolved
