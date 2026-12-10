import ast
import asyncio
import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestTorrentParserRobustness(unittest.TestCase):
    def test_single_vs_batch_and_codec_noise(self):
        from utils.torrent_parser import (
            episode_matches,
            is_single_episode,
            parse_torrent_title,
        )

        cases = [
            ("[桜都字幕组] 葬送的芙莉莲 [01][1080p][x265-10bit].mkv", 1, False, True),
            ("[ANi] Frieren S2 - 03 [1080P].mp4", 3, False, True),
            ("[LoliHouse] Mob Psycho 100 - 01 [WebRip 1080p].mkv", 1, False, True),
            ("[LoliHouse] 葬送的芙莉莲 [01-28 合集][1080p].mkv", 1, True, False),
            ("[字幕组] 某番剧特别篇 [01][1080p].mkv", 1, False, False),
        ]
        for title, exp_ep, exp_batch, exp_single in cases:
            ti = parse_torrent_title(title)
            self.assertEqual(ti.ep_start, exp_ep, title)
            self.assertEqual(ti.is_batch, exp_batch, title)
            self.assertEqual(is_single_episode(ti), exp_single, title)
            self.assertTrue(episode_matches(ti, exp_ep), title)

    def test_source_word_boundary(self):
        from utils.torrent_parser import parse_torrent_title

        ti = parse_torrent_title("[字幕组] Secret Garden [05][1080p].mkv")
        self.assertEqual(ti.source, "")


class TestRealFilenameResolution(unittest.TestCase):
    def setUp(self):
        src = (ROOT / "services" / "bangumi_service.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_resolve_real_filename":
                ns = {"os": os}
                exec(ast.get_source_segment(src, node), ns)
                self.resolve = ns["_resolve_real_filename"]
                break

    def test_preserves_original_cloud_name(self):
        self.assertEqual(
            self.resolve(
                "[Sakurato] Frieren [01].mkv",
                "/downloads/pikpak/[Sakurato] Frieren [01]_20261201_101500_ab12cd.mkv",
                "fallback title",
            ),
            "[Sakurato] Frieren [01].mkv",
        )

    def test_appends_missing_extension_from_path(self):
        self.assertEqual(
            self.resolve("[Sakurato] Frieren [01]", "/tmp/video.mkv", "title"),
            "[Sakurato] Frieren [01].mkv",
        )

    def test_falls_back_to_path_basename(self):
        self.assertEqual(
            self.resolve("", "/downloads/cache/[ANi] EP02.mp4", "fallback"),
            "[ANi] EP02.mp4",
        )


class TestDateValidation(unittest.TestCase):
    def setUp(self):
        src = (ROOT / "services" / "web" / "bangumi_info_extractor.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_extract_date_iso":
                import re
                from datetime import datetime

                from typing import Any
                ns = {"re": re, "datetime": datetime, "Any": Any}
                exec(ast.get_source_segment(src, node), ns)
                self.extract = ns["_extract_date_iso"]
                break

    def test_valid_and_invalid_dates(self):
        self.assertEqual(self.extract("2026年12月1日"), "2026-12-01")
        self.assertEqual(self.extract("2024-02-29"), "2024-02-29")
        self.assertEqual(self.extract("2024-02-30"), "")
        self.assertEqual(self.extract("2025/13/01"), "")


class TestChannelRebuildMerge(unittest.TestCase):
    def setUp(self):
        src = (ROOT / "services" / "channel_rebuild.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        ns = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in ("_pad_hashes", "merge"):
                exec(ast.get_source_segment(src, node), ns)
        self.merge = ns["merge"]

    def test_merge_does_not_mutate_existing_or_overwrite_meta(self):
        existing = {
            "100": {
                "mainname": "Test",
                "nowep": 1,
                "ep_message_ids": {"1": 11},
                "ep_message_meta": {"1": {"sub_tag": "#OldSub", "original_name": "orig.mkv"}},
                "sent_hashes": ["HASH1"],
                "last_sent_hash": "HASH1",
                "subs": ["OldSub"],
            }
        }
        rebuilt = {
            "100": {
                "mainname": "Test",
                "nowep": 2,
                "ep_message_ids": {"1": 11, "2": 12},
                "ep_message_meta": {
                    "1": {"sub_tag": "#NewSub", "original_name": "overwrite.mkv"},
                    "2": {"sub_tag": "#NewSub", "original_name": "ep2.mkv"},
                },
                "subs": ["NewSub"],
            }
        }
        merged, _ = self.merge(existing, rebuilt)
        # Original input dict not mutated
        self.assertEqual(existing["100"]["nowep"], 1)
        self.assertNotIn("2", existing["100"]["ep_message_ids"])
        # Existing ep 1 meta preserved; missing ep 2 meta backfilled
        self.assertEqual(merged["100"]["ep_message_meta"]["1"]["sub_tag"], "#OldSub")
        self.assertEqual(merged["100"]["ep_message_meta"]["2"]["sub_tag"], "#NewSub")


class TestLoggerArchiveRead(unittest.TestCase):
    def test_active_log_preferred_and_gz_supported(self):
        src = (ROOT / "utils" / "logger.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        ns = {"os": os, "glob": __import__("glob"), "gzip": gzip}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "read_recent_logs":
                exec(ast.get_source_segment(src, node), ns)
                break
        read_recent_logs = ns["read_recent_logs"]

        old_cwd = os.getcwd()
        try:
            with tempfile.TemporaryDirectory() as td:
                os.chdir(td)
                os.makedirs("logs", exist_ok=True)
                with gzip.open(
                    "logs/bot.log.2026-11-30_00-00-00.gz", "wt", encoding="utf-8"
                ) as gz:
                    gz.write("2026-11-30 | INFO | archived line\n")
                with open("logs/bot.log", "w", encoding="utf-8") as f:
                    f.write("2026-12-01 | INFO | active line\n")
                self.assertEqual(read_recent_logs(10), ["2026-12-01 | INFO | active line"])
                os.remove("logs/bot.log")
                self.assertEqual(
                    read_recent_logs(10), ["2026-11-30 | INFO | archived line"]
                )
        finally:
            os.chdir(old_cwd)


class TestUsabilityHelpers(unittest.TestCase):
    def setUp(self):
        handlers_src = (ROOT / "bot" / "handlers.py").read_text(encoding="utf-8")
        tree = ast.parse(handlers_src)
        import re

        ns = {"re": re}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in (
                "_extract_command_arg",
                "_extract_id_from_text",
                "_filter_bangumis",
            ):
                exec(ast.get_source_segment(handlers_src, node), ns)
        self.extract_arg = ns["_extract_command_arg"]
        self.extract_id = ns["_extract_id_from_text"]
        self.filter_bgm = ns["_filter_bangumis"]

    def test_extract_command_arg(self):
        self.assertEqual(self.extract_arg("/search 葬送的芙莉莲"), "葬送的芙莉莲")
        self.assertEqual(self.extract_arg("/add@MyBot 524707"), "524707")
        self.assertEqual(self.extract_arg("/list"), "")
        self.assertEqual(self.extract_arg("plain text"), "")

    def test_extract_id_from_text(self):
        self.assertEqual(self.extract_id("524707", "bgm"), "524707")
        self.assertEqual(
            self.extract_id("https://bgm.tv/subject/524707", "bgm"), "524707"
        )
        self.assertEqual(
            self.extract_id("https://bangumi.tv/subject/400602?foo=1", "bgm"), "400602"
        )
        self.assertEqual(
            self.extract_id("https://mikanani.me/Home/Bangumi/3456", "mikan"), "3456"
        )
        self.assertEqual(self.extract_id("0", "bgm"), "")
        self.assertEqual(self.extract_id("not-an-id", "bgm"), "")

    def test_filter_bangumis(self):
        sample = {
            "100": {
                "mainname": "葬送的芙莉莲",
                "active": True,
                "sub": "ANi",
                "aliases": ["Frieren"],
            },
            "200": {
                "mainname": "迷宫饭",
                "active": False,
                "sub": "LoliHouse",
                "aliases": [],
            },
        }
        active_res, label1 = self.filter_bgm(sample, "active")
        self.assertEqual(list(active_res.keys()), ["100"])
        self.assertEqual(label1, "运行中")

        paused_res, label2 = self.filter_bgm(sample, "paused")
        self.assertEqual(list(paused_res.keys()), ["200"])
        self.assertEqual(label2, "已暂停")

        kw_res, _ = self.filter_bgm(sample, "frieren")
        self.assertEqual(list(kw_res.keys()), ["100"])

    def test_render_start_text_grouped(self):
        cmd_src = (ROOT / "bot" / "commands.py").read_text(encoding="utf-8")
        tree = ast.parse(cmd_src)
        ns = {}
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id in (
                    "PUBLIC_COMMAND_SPECS",
                    "ADMIN_COMMAND_SPECS",
                    "_ADMIN_COMMAND_GROUPS",
                ):
                    exec(ast.get_source_segment(cmd_src, node), ns)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id in (
                        "PUBLIC_COMMAND_SPECS",
                        "ADMIN_COMMAND_SPECS",
                        "_ADMIN_COMMAND_GROUPS",
                    ):
                        exec(ast.get_source_segment(cmd_src, node), ns)
            elif isinstance(node, ast.FunctionDef) and node.name == "render_start_text":
                exec(ast.get_source_segment(cmd_src, node), ns)
        render = ns["render_start_text"]
        admin_text = render(True, 123)
        self.assertIn("🔍 常用查询", admin_text)
        self.assertIn("📺 订阅管理", admin_text)
        self.assertIn("/help - 查看使用说明", admin_text)
        pub_text = render(False, 123)
        self.assertNotIn("📺 订阅管理", pub_text)
        self.assertIn("/search - 搜索番剧并匹配订阅", pub_text)


if __name__ == "__main__":
    unittest.main()
