# -*- coding: utf-8 -*-
"""YoEmby Health Checkup Dashboard (WindowXMLDialog controller).

Drop this module into YoEmby and ship the fallback skin XML under:
  resources/skins/default/1080i/script-yoemby-health.xml

When YoPlayer skin (skin.yoplayer.infuse) is active, Kodi automatically uses
YoPlayer's frosted glass override `1080p/script-yoemby-health.xml`.
"""

from __future__ import annotations

from . import i18n

try:
    import xbmc
    import xbmcaddon
    import xbmcgui
except ImportError:  # Allow importing pure helpers & unit testing outside Kodi
    xbmc = None  # type: ignore[assignment]
    xbmcaddon = None  # type: ignore[assignment]
    xbmcgui = None  # type: ignore[assignment]


def _tr(msg_id, fallback):
    if xbmcaddon is None:
        return fallback
    return i18n.tr(msg_id, fallback)

XML_FILENAME = "script-yoemby-health.xml"

CTRL_TITLE = 1001
CTRL_SUMMARY = 1002
CTRL_FOOTER_HINT = 1003
CTRL_CLOSE = 1009
CTRL_TAB_IDS = (1101, 1102, 1103)
CTRL_CARD_PANEL = 2000
CTRL_REFRESH = 3001
CTRL_RAW_REPORT = 3002

ACTION_PREVIOUS_MENU = 10
ACTION_NAV_BACK = 92
ACTION_PAGE_UP = 5
ACTION_PAGE_DOWN = 6

_BASE_WINDOW_DIALOG = xbmcgui.WindowXMLDialog if xbmcgui is not None else object


def _quantize_percent(value):
    if value is None or value == "":
        return ""
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return ""
    if numeric <= 0:
        return ""
    step = int(round(numeric / 10.0) * 10)
    step = max(10, min(100, step))
    return str(step)


def _empty_dashboard_data() -> dict:
    p = i18n.pick
    return {
        "title": _tr(33955, p("YoEmby 健康体检仪表盘", "YoEmby Health Checkup Dashboard")),
        "summary": p("暂无诊断数据", "No diagnostic data available"),
        "pages": [
            {"title": _tr(33956, p("1. 存储分布", "1. Storage")), "cards": []},
            {"title": _tr(33957, p("2. 媒体库与流信息", "2. Library & Streams")), "cards": []},
            {"title": _tr(33958, p("3. 维护与一键修复", "3. Maintenance")), "cards": []},
        ],
    }


class YoEmbyHealthDashboard(_BASE_WINDOW_DIALOG):
    """3-page 2x2 metric & maintenance card dialog for YoEmby."""

    def __init__(self, *args, **kwargs):
        self._data = kwargs.pop("report_data", None) or {}
        self._raw_text = kwargs.pop("raw_text", "") or ""
        self._actions = dict(kwargs.pop("actions", None) or {})
        self._page = 0
        if _BASE_WINDOW_DIALOG is not object:
            super(YoEmbyHealthDashboard, self).__init__(*args, **kwargs)
        else:
            super(YoEmbyHealthDashboard, self).__init__()

    def onInit(self):
        self._apply_header_and_tabs()
        self._render_page(self._page)
        self.setFocusId(CTRL_CARD_PANEL)

    def _pages(self):
        pages = self._data.get("pages") or []
        return pages[:3]

    def _apply_header_and_tabs(self):
        title = self._data.get("title") or _tr(
            33955, i18n.pick("YoEmby 健康体检仪表盘", "YoEmby Health Checkup Dashboard")
        )
        summary = self._data.get("summary") or ""
        self._set_label(CTRL_TITLE, title)
        self._set_label(CTRL_SUMMARY, summary)
        pages = self._pages()
        for idx, ctrl_id in enumerate(CTRL_TAB_IDS):
            if idx < len(pages):
                fallback_tab = i18n.pick(f"第 {idx + 1} 页", f"Page {idx + 1}")
                self._set_label(ctrl_id, pages[idx].get("title") or fallback_tab)

    def _set_label(self, ctrl_id, text):
        try:
            ctrl = self.getControl(ctrl_id)
            ctrl.setLabel(str(text))
        except Exception:
            pass

    def _render_page(self, page_index):
        pages = self._pages()
        if not pages:
            return
        self._page = page_index % len(pages)
        self.setProperty("YoEmby.Page", str(self._page))
        footer_tpl = _tr(
            33965,
            i18n.pick(
                "顶部标签 / 翻页键切页（第 {0} / {1} 页）· 确定执行维护 · 返回退出",
                "Top tabs / Page keys switch ({0}/{1}) · OK to run action · Back to exit",
            ),
        )
        self._set_label(
            CTRL_FOOTER_HINT,
            footer_tpl.format(self._page + 1, len(pages)),
        )
        panel = self.getControl(CTRL_CARD_PANEL)
        panel.reset()
        cards = pages[self._page].get("cards") or []
        for card in cards[:4]:
            item = xbmcgui.ListItem(
                label=str(card.get("title") or ""),
                label2=str(card.get("detail") or ""),
            )
            item.setProperty("value", str(card.get("value") or ""))
            item.setProperty("badge", str(card.get("badge") or ""))
            item.setProperty("tone", str(card.get("tone") or "info"))
            item.setProperty("meter_step", _quantize_percent(card.get("percent")))
            item.setProperty("action_id", str(card.get("action_id") or ""))
            item.setProperty("action_label", str(card.get("action_label") or ""))
            panel.addItem(item)

    def _run_action(self, action_id):
        if not action_id:
            return
        if action_id == "raw_report":
            self._open_raw_report()
            return
        callback = self._actions.get(action_id)
        if not callable(callback):
            return
        result = callback()
        if action_id == "refresh":
            self._ingest_refresh_result(result)
        elif callable(self._actions.get("refresh")):
            self._ingest_refresh_result(self._actions["refresh"]())

    def _ingest_refresh_result(self, result):
        if isinstance(result, tuple) and len(result) == 2:
            data_part, raw_part = result
            if isinstance(data_part, dict):
                self._data = data_part
            if isinstance(raw_part, str) and raw_part.strip():
                self._raw_text = raw_part
        elif isinstance(result, dict):
            self._data = result
            raw_in_dict = result.get("raw_text")
            if isinstance(raw_in_dict, str) and raw_in_dict.strip():
                self._raw_text = raw_in_dict
        elif isinstance(result, str) and result.strip():
            self._raw_text = result
        self._apply_header_and_tabs()
        self._render_page(self._page)

    def _open_raw_report(self):
        heading = self._data.get("title") or i18n.pick("YoEmby 健康体检报告", "YoEmby Health Checkup Report")
        body = self._raw_text or self._data.get("summary") or i18n.pick("暂无原始报告内容", "No report content")
        xbmcgui.Dialog().textviewer(heading, body)

    def onFocus(self, control_id):
        if control_id in CTRL_TAB_IDS:
            idx = CTRL_TAB_IDS.index(control_id)
            if idx != self._page:
                self._render_page(idx)

    def onClick(self, control_id):
        if control_id == CTRL_CLOSE:
            self.close()
        elif control_id in CTRL_TAB_IDS:
            self._render_page(CTRL_TAB_IDS.index(control_id))
            self.setFocusId(CTRL_CARD_PANEL)
        elif control_id == CTRL_REFRESH:
            self._run_action("refresh")
        elif control_id == CTRL_RAW_REPORT:
            self._open_raw_report()
        elif control_id == CTRL_CARD_PANEL:
            item = self.getControl(CTRL_CARD_PANEL).getSelectedItem()
            if item is not None:
                action_id = item.getProperty("action_id")
                if action_id:
                    self._run_action(action_id)
                else:
                    self._notify_readonly_card(item.getLabel())

    def _notify_readonly_card(self, label):
        if xbmcgui is None:
            return
        try:
            dlg = xbmcgui.Dialog()
            notify = getattr(dlg, "notification", None)
            if callable(notify):
                title = str(label or i18n.pick("该项", "This metric"))
                icon = getattr(xbmcgui, "NOTIFICATION_INFO", "info")
                toast_tpl = _tr(
                    33966,
                    i18n.pick("{0} 为只读指标，可在第 3 页执行维护", "{0} is read-only; run actions on Page 3"),
                )
                notify("YoEmby", toast_tpl.format(title), icon, 2200, False)
        except Exception:
            pass

    def onAction(self, action):
        action_id = action.getId()
        if action_id in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK):
            self.close()
        elif action_id == ACTION_PAGE_UP:
            self._render_page(self._page - 1)
        elif action_id == ACTION_PAGE_DOWN:
            self._render_page(self._page + 1)


def open_health_dashboard(addon_path, report_data=None, raw_text="", actions=None):
    """Open YoEmby Health Dashboard (uses YoPlayer glass override automatically)."""
    data = report_data if isinstance(report_data, dict) else _empty_dashboard_data()
    dialog = YoEmbyHealthDashboard(
        XML_FILENAME,
        addon_path,
        "default",
        "1080i",
        report_data=data,
        raw_text=raw_text,
        actions=actions,
    )
    dialog.doModal()
    del dialog
