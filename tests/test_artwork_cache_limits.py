"""Verify resize parameters through the production binary-image entry point."""
import ast
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ADDON = Path(__file__).resolve().parents[1] / 'plugin.service.emby-next-gen'
if str(ADDON) not in sys.path:
    sys.path.insert(0, str(ADDON))
from ce_opt import artwork, config


class ArtworkCacheLimitTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(config.reload)
        config.reload()
        self.params = []
        self.utils = SimpleNamespace(enableCoverArt=False, compressArt=False, ArtworkLimitations=False)
        self.payload = b'\x89PNG\r\n\x1a\n'
        self.content_type = 'image/png'
        self.handle = SimpleNamespace(http=SimpleNamespace(request=self.request))
        path = ADDON / 'emby' / 'api.py'
        module = ast.parse(path.read_text(encoding='utf-8-sig'))
        api = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == 'API')
        function = next(node for node in api.body if isinstance(node, ast.FunctionDef) and node.name == 'get_Image_Binary')
        namespace = {'utils': self.utils, 'ce_artwork': artwork}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
        self.get = namespace[function.name]

    def request(self, method, endpoint, params, *_):
        self.params.append((method, endpoint, params))
        return 200, {'content-type': self.content_type}, self.payload

    def fetch(self, image_type, *, user=False, cached=True):
        result = self.get(self.handle, '42', image_type, 0, 'demo-tag', user, CacheArtwork=cached)
        return self.params[-1], result

    def test_cached_image_uses_verified_widths_and_quality(self):
        for kind, width in [('Primary', 800), ('Backdrop', 1920), ('Banner', 1920), ('Chapter', 480)]:
            with self.subTest(image=kind):
                (method, path, params), _ = self.fetch(kind)
                self.assertEqual((method, path), ('GET', f'Items/42/Images/{kind}/0'))
                self.assertEqual(params, {'EnableImageEnhancers': False, 'tag': 'demo-tag', 'MaxWidth': width, 'Quality': 85})

    def test_png_and_webp_transparency_can_keep_original_format(self):
        for kind, content, ext in [('Logo', 'image/png', 'png'), ('Disc', 'image/webp', 'webp')]:
            with self.subTest(image=kind):
                self.content_type = content
                (_, _, params), payload = self.fetch(kind)
                self.assertFalse({'format', 'Format'} & params.keys())
                self.assertEqual(params['MaxWidth'], 800)
                self.assertEqual(payload, (self.payload, content, ext))

    def test_switches_preserve_upstream_and_unrelated_requests(self):
        for key in ('ce_enabled', 'ce_artwork_307_opt'):
            with self.subTest(switch=key):
                config.reload(SimpleNamespace(getSetting=lambda name: 'false' if name == key else ''))
                (_, _, params), _ = self.fetch('Primary')
                self.assertEqual(params, {'EnableImageEnhancers': False, 'tag': 'demo-tag'})
        config.reload()
        (_, _, params), _ = self.fetch('Primary', cached=False)
        self.assertEqual(params, {'EnableImageEnhancers': False, 'tag': 'demo-tag'})
        (_, path, params), _ = self.fetch('Primary', user=True)
        self.assertEqual(path, 'Users/42/Images/Primary')
        self.assertEqual(params, {'EnableImageEnhancers': False, 'Format': 'original'})

    def test_existing_stricter_user_limits_and_height_are_preserved(self):
        self.utils.ScreenResolution = (1920, 1080)
        self.utils.ArtworkLimitationPrimary = '30'
        self.utils.ArtworkLimitations = True
        self.utils.compressArt = True
        self.utils.compressArtLevel = 75
        (_, _, params), _ = self.fetch('Primary')
        self.assertEqual((params['MaxWidth'], params['MaxHeight'], params['Quality']), (576, 324, 75))
