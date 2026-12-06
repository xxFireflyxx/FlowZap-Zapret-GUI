import tempfile
import unittest
from pathlib import Path

from core.zapret.presets import parse_bat, read_youtube_ws, write_youtube_ws


class ZapretPresetTests(unittest.TestCase):
    def test_legacy_preset_keeps_its_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            preset = Path(folder) / "general.bat"
            preset.write_text(
                'start "zapret" /min "%BIN%winws.exe" --wf-tcp=443',
                encoding="utf-8",
            )
            self.assertEqual(parse_bat(preset), ["--wf-tcp=443"])

    def test_youtube_ws_modes_expand_in_a_zapret2_preset(self):
        with tempfile.TemporaryDirectory(prefix="FlowZap test ") as folder:
            root = Path(folder)
            preset = root / "general.bat"
            preset.write_text(
                'start "zapret" /min "%BIN%winws2.exe" --wf-tcp-out=443 %YoutubeWSOptions% ^\n'
                '--lua-init=@"%LUA%blobs.lua" ^\n'
                '%YoutubeWSProfile% ^\n'
                '--name="Domain TLS"',
                encoding="utf-8",
            )
            self.assertEqual(read_youtube_ws(root), "ws-disorder")
            self.assertIn("--lua-desync=multidisorder:pos=1,midsld-1:ip_id=zero", parse_bat(preset))
            for mode in ("disabled", "ws-fake", "ws-disorder", "ws-disorder2"):
                with self.subTest(mode=mode):
                    write_youtube_ws(root, mode)
                    args = parse_bat(preset)
                    self.assertIn(f"--lua-init=@{root / 'lua' / 'blobs.lua'}", args)
                    self.assertIn("--name=Domain TLS", args)
                    self.assertEqual("--name=GooglevideoWS" in args, mode != "disabled")
                    self.assertEqual("--blob=gz:0x00000000" in args, mode == "ws-fake")
