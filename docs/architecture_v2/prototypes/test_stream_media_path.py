"""D1 媒体路径兼容反向校准测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stream_media_path import resolve_clip_path


class StreamMediaPathTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.bundles = Path(self._tmp.name)
        clip_dir = self.bundles / "v1" / "clips" / "final"
        clip_dir.mkdir(parents=True)
        (clip_dir / "c1.mp4").write_bytes(b"video")
        (clip_dir / "c2.mp4").write_bytes(b"video")
        (self.bundles / "outside.mp4").write_bytes(b"outside")
        self.active: dict[str, object] = {
            "bundle_version": "v1",
            "clips": {
                "c1": "clips/final/c1.mp4",
                "c2": {"path": "clips/final/c2.mp4"},
                "traversal": "../outside.mp4",
                "absolute": "/etc/passwd",
                "url": "http://example.com/c.mp4",
                "dict_alias": {"media_path": "clips/final/c1.mp4"},
            },
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_string_media(self) -> None:
        actual = resolve_clip_path(self.bundles, self.active, "c1")
        self.assertEqual(actual, self.bundles / "v1" / "clips" / "final" / "c1.mp4")

    def test_dict_media(self) -> None:
        actual = resolve_clip_path(self.bundles, self.active, "c2")
        self.assertEqual(actual, self.bundles / "v1" / "clips" / "final" / "c2.mp4")

    def test_dict_alias_media(self) -> None:
        actual = resolve_clip_path(self.bundles, self.active, "dict_alias")
        self.assertEqual(actual, self.bundles / "v1" / "clips" / "final" / "c1.mp4")

    def test_traversal_rejected(self) -> None:
        self.assertIsNone(resolve_clip_path(self.bundles, self.active, "traversal"))

    def test_absolute_rejected(self) -> None:
        self.assertIsNone(resolve_clip_path(self.bundles, self.active, "absolute"))

    def test_url_rejected(self) -> None:
        self.assertIsNone(resolve_clip_path(self.bundles, self.active, "url"))

    def test_missing_clip(self) -> None:
        self.assertIsNone(resolve_clip_path(self.bundles, self.active, "missing"))

    def test_no_active(self) -> None:
        self.assertIsNone(resolve_clip_path(self.bundles, None, "c1"))


if __name__ == "__main__":
    unittest.main()
