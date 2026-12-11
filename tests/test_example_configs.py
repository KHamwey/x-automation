"""The starter config files load through the real loaders and agree. No network."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from x_automation.grok import category_voice_name, load_prompts, resolve_voice_name
from x_automation.ingest import get_daily_publish_cap, load_feeds_config, resolve_engagement

ROOT = Path(__file__).resolve().parents[1]
FEEDS_EXAMPLE = ROOT / "feeds.yaml.example"
PROMPTS_EXAMPLE = ROOT / "prompts.yaml.example"


def _env_none(name: str, default: str | None = None) -> str | None:
    return default


class ExampleConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feeds = load_feeds_config(FEEDS_EXAMPLE)
        self.prompts = load_prompts(PROMPTS_EXAMPLE)

    def test_categories_use_known_styles_and_voices(self) -> None:
        styles = self.prompts["styles"]
        voices = self.prompts["voices"]
        for name, category in self.feeds["categories"].items():
            with self.subTest(category=name):
                self.assertIn(category["grok_style"], styles)
                voice = resolve_voice_name(
                    self.prompts, category_voice_name(category), name
                )
                self.assertIn(voice, voices)
                self.assertTrue(category.get("tag"))
                resolve_engagement(category, self.feeds.get("defaults") or {})

    def test_every_category_lists_feeds(self) -> None:
        for name, category in self.feeds["categories"].items():
            with self.subTest(category=name):
                feeds = category.get("feeds") or []
                self.assertTrue(feeds, f"{name} has no feeds")
                for feed in feeds:
                    self.assertTrue(str(feed["url"]).startswith("https://"))

    def test_caps_resolve_for_every_category(self) -> None:
        caps = (self.feeds.get("defaults") or {}).get("category_caps") or {}
        self.assertEqual(set(caps), set(self.feeds["categories"]))
        with patch("x_automation.config.get_env", side_effect=_env_none):
            for name in self.feeds["categories"]:
                cap = get_daily_publish_cap(name, config=self.feeds)
                self.assertGreaterEqual(cap, 0)


if __name__ == "__main__":
    unittest.main()
