"""Unit tests for Batch 10: Skip overlay Plan A focus, Lite root menu, Login harden, Health i18n."""

from __future__ import annotations

import os
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDON_DIR = os.path.join(REPO_ROOT, "plugin.service.emby-next-gen")
SKIN_1080I = os.path.join(ADDON_DIR, "resources", "skins", "default", "1080i")
EN_PO = os.path.join(ADDON_DIR, "resources", "language", "resource.language.en_gb", "strings.po")
ZH_PO = os.path.join(ADDON_DIR, "resources", "language", "resource.language.zh_cn", "strings.po")

if ADDON_DIR not in sys.path:
    sys.path.insert(0, ADDON_DIR)

from ce_opt import config, lite, yoemby_health_dashboard


def _parse_po(path: str) -> dict[str, tuple[str, str]]:
    text = open(path, encoding="utf-8").read()
    blocks = re.split(r"\n(?=msgctxt )", text)
    out: dict[str, tuple[str, str]] = {}
    for blk in blocks:
        m_id = re.search(r'msgctxt "#(\d+)"', blk)
        if not m_id:
            continue
        cid = m_id.group(1)
        m_mid = re.search(r"msgid (.*?)\nmsgstr ", blk, re.S)
        m_str = re.search(r"\nmsgstr (.*)", blk, re.S)
        mid = "".join(re.findall(r'"(.*?)"', m_mid.group(1))) if m_mid else ""
        mstr = "".join(re.findall(r'"(.*?)"', m_str.group(1))) if m_str else ""
        out[cid] = (mid, mstr)
    return out


class TestBatch10HardenAuditDistill(unittest.TestCase):
    def setUp(self):
        config.reset_defaults()

    def tearDown(self):
        config.reset_defaults()

    def test_skip_overlays_preserve_translucent_glass_style(self):
        for fname in (
            "script-emby-skipintrodialog.xml",
            "script-emby-skipcreditsdialog.xml",
            "script-emby-skipintrodialogembuary.xml",
        ):
            path = os.path.join(SKIN_1080I, fname)
            tree = ET.parse(path)
            root = tree.getroot()
            self.assertEqual(root.attrib.get("id"), "3301")
            btn = root.find(".//control[@type='button'][@id='1']")
            self.assertIsNotNone(btn, f"{fname} missing button id=1")
            self.assertEqual(btn.findtext("focusedcolor"), "FFFFFFFF")
            tex_focus = btn.find("texturefocus")
            self.assertIsNotNone(tex_focus)
            self.assertEqual(tex_focus.attrib.get("colordiffuse"), "46FFFFFF")

    def test_lite_mode_prunes_plugin_menu_and_is_reversible(self):
        config.set_override(ce_enabled=True, ce_lite_mode=True)
        self.assertTrue(lite.should_prune_plugin_menu())

        config.set_override(ce_enabled=True, ce_lite_mode=False)
        self.assertFalse(lite.should_prune_plugin_menu())

        config.set_override(ce_enabled=False, ce_lite_mode=True)
        self.assertFalse(lite.should_prune_plugin_menu())

        pm_src = open(os.path.join(ADDON_DIR, "helper", "pluginmenu.py"), encoding="utf-8").read()
        self.assertIn("ce_lite.should_prune_plugin_menu()", pm_src)
        self.assertIn("mode=ce_maintenance_menu", pm_src)

        ws_src = open(os.path.join(ADDON_DIR, "hooks", "webservice.py"), encoding="utf-8").read()
        self.assertIn("if mode == 'ce_maintenance_menu':", ws_src)

    def test_login_manual_error_string_and_connect_login_standard_font(self):
        lm_src = open(os.path.join(ADDON_DIR, "dialogs", "loginmanual.py"), encoding="utf-8").read()
        self.assertNotIn("utils.Translate(30613)", lm_src)
        self.assertIn("utils.Translate(33954)", lm_src)

        cl_xml = open(os.path.join(SKIN_1080I, "script-emby-connect-login.xml"), encoding="utf-8").read()
        self.assertNotIn("font_flag", cl_xml)
        ET.fromstring(cl_xml)

    def test_strings_po_complete_zh_coverage_and_health_i18n(self):
        en = _parse_po(EN_PO)
        zh = _parse_po(ZH_PO)

        for required in ("30603", "30604", "33265", "33438", "33954", "33955", "33961", "33965", "33966"):
            self.assertIn(required, en, f"en_gb missing #{required}")
            self.assertIn(required, zh, f"zh_cn missing #{required}")
            self.assertTrue(zh[required][1].strip(), f"zh_cn empty for #{required}")

        missing_zh = [k for k in en if k not in zh or not zh[k][1].strip()]
        self.assertEqual(missing_zh, [], f"Untranslated zh_cn strings remain: {missing_zh}")

        health_xml = open(os.path.join(SKIN_1080I, "script-yoemby-health.xml"), encoding="utf-8").read()
        ET.fromstring(health_xml)
        for cid in ("33955", "33956", "33957", "33958", "33959", "33960", "33963", "33964"):
            self.assertIn(f"$ADDON[plugin.service.emby-next-gen {cid}]", health_xml)

        with patch.object(yoemby_health_dashboard, "xbmcaddon", None):
            self.assertEqual(yoemby_health_dashboard._tr(33955, "Fallback"), "Fallback")


if __name__ == "__main__":
    unittest.main()
