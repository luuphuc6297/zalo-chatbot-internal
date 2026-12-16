"""The thom house look of the rooms platform (docs/contracts.md 14.11): the theme that ships in
tools/openmausbot/theme passes the platform's own checks, and room_theme.install_theme() writes it into the
platform's data folder without ever overriding what the owner chose."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from runner import room_theme as rt
from runner.config import Config

WOFF2 = b"wOF2" + b"\x00" * 60
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


class ShippedThemeTest(unittest.TestCase):
    """The theme in the repo, as the platform will read it."""

    def test_the_shipped_theme_passes_the_platform_checks(self):
        theme_bytes, assets = rt.load_source()
        theme = json.loads(theme_bytes)
        self.assertEqual(theme["name"], "thom house")
        self.assertIsNone(rt.theme_problem(theme, set(assets)))
        self.assertEqual(theme_bytes, (json.dumps(theme, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        self.assertLessEqual(len(theme["css"]), rt.CSS_MAX_CHARS)
        self.assertLessEqual(len(assets), rt.ASSETS_MAX)
        self.assertLess(sum(len(d) for d in assets.values()), 3 * 1024 * 1024, "keep the theme small")

    def test_both_looks_are_set_and_follow_the_light_or_dark_choice(self):
        theme = json.loads(rt.load_source()[0])
        self.assertNotIn("skin", theme)                     # light and dark with no skin: Settings picks the mode
        for look in ("light", "dark"):
            self.assertRegex(theme[look]["canvas"], rt.HEX_RE)
            self.assertRegex(theme[look]["accent"], rt.HEX_RE)
            self.assertGreaterEqual(len(theme[look]["colors"]), 20)

    def test_every_file_the_stylesheet_loads_ships_and_every_shipped_file_is_used(self):
        theme_bytes, assets = rt.load_source()
        css = json.loads(theme_bytes)["css"]
        targets = rt._url_targets(css) or []
        used = {t[len(rt.ASSET_PREFIX):] for t in targets if t.startswith(rt.ASSET_PREFIX)}
        self.assertEqual(used, set(assets))

    def test_the_stylesheet_respects_reduced_motion_and_reduced_transparency(self):
        css = json.loads(rt.load_source()[0])["css"]
        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn("prefers-reduced-transparency: reduce", css)
        self.assertIn("@supports not", css)                # no backdrop-filter: opaque surfaces

    def test_font_licences_ship_beside_the_fonts(self):
        _, assets = rt.load_source()
        if any(name.endswith((".woff2", ".woff", ".ttf", ".otf")) for name in assets):
            self.assertTrue((rt.THEME_SOURCE / "OFL.txt").is_file())


class CssCheckTest(unittest.TestCase):
    """css_problem() refuses what the platform would refuse or strip."""

    def test_refusals(self):
        assets = {"a.woff2"}
        for css, fragment in (
            ('@import "x.css";', "@import"),
            ("a{content:\"\\x\"} b{c\\olor:red}", "backslash"),
            ("a{background:image-set(\"a.png\" 1x)}", "image-set"),
            ("a{background:url(https://example.com/a.png)}", "neither"),
            ("a{background:url(/api/theme-assets/other/a.woff2)}", "neither"),
            ("a{background:url(/api/theme-assets/thom-house/missing.png)}", "neither"),
            ("a{background:url(\"x)}", "cannot be read"),
            ("a{}" * (rt.CSS_MAX_CHARS // 3 + 1), "characters"),
            ('a{--q:"\\201C"}', "backslash"),
            ('a::before{content:"src(x)"}', "src()"),
            ('@counter-style th{system:cyclic;symbols:"*"}', "@counter-style"),
            ("@layer th{a{color:red}}", "@layer"),
        ):
            with self.subTest(css=css[:40]):
                self.assertIn(fragment, rt.css_problem(css, assets) or "")

    def test_allowed(self):
        css = ('/* url(https://ignored.example) */ @font-face{font-family:"X";src:url("/api/theme-assets/thom-house/a.woff2")'
               ' format("woff2")} a{background:url("data:image/svg+xml,%3Csvg%3E%3C/svg%3E"), url(#g)}'
               ' @media (prefers-reduced-motion: reduce){b{transition:none}}')
        self.assertIsNone(rt.css_problem(css, {"a.woff2"}))

    def test_theme_problems(self):
        good = {"name": "x", "light": {"canvas": "#ffffff", "colors": {"ink": "color-mix(in srgb, #000 80%, #fff)"}}}
        self.assertIsNone(rt.theme_problem(good, set()))
        for bad, fragment in (
            ({**good, "extra": 1}, "unknown keys"),
            ({**good, "name": ""}, "name"),
            ({**good, "skin": "neon"}, "skin"),
            ({**good, "canvas": "red"}, "hex"),
            ({**good, "colors": {"glow": "#fff"}}, "colour role"),
            ({**good, "colors": {"app": "url(x)"}}, "CSS colour"),
            ({**good, "dark": {"accent": "#12345"}}, "hex"),
            ({**good, "font": "Montserrat; x"}, "font"),
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, rt.theme_problem(bad, set()) or "")


class InstallThemeTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="thom-theme-test-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.data = self.tmp / "platform"
        self.data.mkdir()
        self.cfg = Config(server_url="http://127.0.0.1:1", runner_token="t", runner_id="r", home=self.home,
                          openmausbot_data_dir=self.data)
        self.source = self.tmp / "source"
        self.write_source(css='body{font-family:"M"} @font-face{font-family:"M";'
                              'src:url("/api/theme-assets/thom-house/m.woff2")} a{background:url("/api/theme-assets/thom-house/g.svg")}',
                          assets={"m.woff2": WOFF2, "g.svg": SVG})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_source(self, css: str, assets: dict[str, bytes], name: str = "thom house"):
        shutil.rmtree(self.source, ignore_errors=True)
        (self.source / "assets").mkdir(parents=True)
        (self.source / "theme.json").write_text(json.dumps({"name": name, "dark": {"canvas": "#13120e"}}))
        (self.source / "theme.css").write_text(css)
        for n, data in assets.items():
            (self.source / "assets" / n).write_bytes(data)

    @property
    def theme_dir(self) -> Path:
        return self.data / "themes" / "owner" / "thom-house"

    @property
    def active(self) -> Path:
        return self.data / "themes" / "owner" / "active.json"

    def install(self) -> dict:
        return rt.install_theme(self.cfg, self.source)

    def installed(self) -> dict:
        return json.loads(self.theme_dir.joinpath("theme.json").read_text(encoding="utf-8"))

    def test_first_install_writes_the_theme_and_wears_it(self):
        self.assertEqual(self.install(), {"id": "thom-house", "worn": True, "state": "installed"})
        theme = self.installed()
        self.assertEqual(theme["name"], "thom house")
        self.assertIn("/api/theme-assets/thom-house/m.woff2", theme["css"])
        self.assertEqual(sorted(p.name for p in (self.theme_dir / "assets").iterdir()), ["g.svg", "m.woff2"])
        self.assertEqual(json.loads(self.active.read_text()), {"id": "thom-house"})
        self.assertEqual({mode(self.theme_dir / "theme.json"), mode(self.active), mode(self.theme_dir / "assets" / "m.woff2")},
                         {0o600})
        self.assertEqual(mode(self.data / "themes"), 0o700)
        record = json.loads((self.home / "rooms" / "theme-installed.json").read_text())
        self.assertEqual(sorted(record["assets"]), ["g.svg", "m.woff2"])
        # nothing left behind by the atomic writes
        self.assertEqual(sorted(p.name for p in self.theme_dir.iterdir()), ["assets", "theme.json"])

    def test_a_second_run_changes_nothing(self):
        self.install()
        before = {p: p.stat().st_mtime_ns for p in self.theme_dir.rglob("*")}
        self.assertEqual(self.install(), {"id": "thom-house", "worn": True, "state": "unchanged"})
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.theme_dir.rglob("*")}, before)

    def test_a_new_release_updates_the_theme_it_wrote_and_drops_files_it_no_longer_ships(self):
        self.install()
        (self.theme_dir / "assets" / "owner.png").write_bytes(b"\x89PNG....")      # the owner's own file stays
        self.write_source(css='@font-face{font-family:"M";src:url("/api/theme-assets/thom-house/m.woff2")}',
                          assets={"m.woff2": WOFF2 + b"2"}, name="thom house")
        self.assertEqual(self.install()["state"], "updated")
        self.assertNotIn("g.svg", self.installed()["css"])
        self.assertEqual(sorted(p.name for p in (self.theme_dir / "assets").iterdir()), ["m.woff2", "owner.png"])
        self.assertEqual((self.theme_dir / "assets" / "m.woff2").read_bytes(), WOFF2 + b"2")

    def test_a_theme_the_owner_changed_is_kept(self):
        self.install()
        edited = {**self.installed(), "accent": "#ff00aa"}
        self.theme_dir.joinpath("theme.json").write_text(json.dumps(edited, indent=2) + "\n")
        self.write_source(css="a{color:red}", assets={})
        self.assertEqual(self.install(), {"id": "thom-house", "worn": True, "state": "kept"})
        self.assertEqual(self.installed()["accent"], "#ff00aa")

    def test_the_owners_choice_of_look_is_never_overridden(self):
        for choice in ({"id": None}, {"id": "my-own"}):
            with self.subTest(choice=choice):
                shutil.rmtree(self.data / "themes", ignore_errors=True)
                (self.home / "rooms" / rt.RECORD_FILE).unlink(missing_ok=True)
                (self.data / "themes" / "owner").mkdir(parents=True)
                self.active.write_text(json.dumps(choice))
                out = self.install()
                self.assertEqual((out["state"], out["worn"]), ("installed", False))
                self.assertEqual(json.loads(self.active.read_text()), choice)
                self.assertTrue((self.theme_dir / "theme.json").is_file())    # there to pick in Settings

    def test_a_bad_theme_is_reported_and_nothing_is_written(self):
        for css, assets in (('@import "x.css";', {}), ("a{}", {"bad name.woff2": WOFF2}), ("a{}", {"m.woff2": b"nope"})):
            with self.subTest(css=css, assets=list(assets)):
                self.write_source(css=css, assets=assets)
                out = self.install()
                self.assertEqual((out["state"], out["worn"]), ("error", False))
                self.assertTrue(out["reason"])
                self.assertFalse((self.data / "themes").exists())

    def test_symbolic_links_are_never_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.data / "themes").symlink_to(outside, target_is_directory=True)
        out = self.install()
        self.assertEqual(out["state"], "error")
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_symbolic_link_in_place_of_theme_json_is_refused(self):
        self.install()
        target = self.tmp / "elsewhere.json"
        target.write_text("{}")
        (self.theme_dir / "theme.json").unlink()
        (self.theme_dir / "theme.json").symlink_to(target)
        self.assertEqual(self.install()["state"], "error")
        self.assertEqual(target.read_text(), "{}")

    def test_the_data_folder_itself_may_be_a_link_the_owner_made(self):
        real = self.tmp / "real-platform"
        self.data.rename(real)
        self.data.symlink_to(real, target_is_directory=True)
        self.assertEqual(self.install()["state"], "installed")
        self.assertTrue((real / "themes" / "owner" / "thom-house" / "theme.json").is_file())

    def test_a_temp_file_left_by_an_interrupted_run_does_not_block_and_is_cleaned(self):
        self.install()
        (self.theme_dir / ".theme.json.abc12345").write_text("x")
        (self.theme_dir / ".theme.json.left-over").write_text("x")          # not a name _write makes: left alone
        self.write_source(css="a{color:red}", assets={})
        self.assertEqual(self.install()["state"], "updated")
        self.assertFalse((self.theme_dir / ".theme.json.abc12345").exists())
        self.assertTrue((self.theme_dir / ".theme.json.left-over").exists())

    def test_missing_source_is_an_error_not_an_exception(self):
        out = rt.install_theme(self.cfg, self.tmp / "nowhere")
        self.assertEqual(out["state"], "error")

    def test_an_undo_in_settings_restores_the_files_too(self):
        # Delete in Settings, then Undo: the platform writes theme.json again (keys in its schema's order), not assets/
        (self.source / "theme.json").write_text(json.dumps({"name": "thom house", "font": "M, serif",
                                                            "dark": {"canvas": "#13120e"}}))
        self.install()
        theme = self.installed()
        order = ("name", "skin", "canvas", "accent", "colors", "light", "dark", "font", "css")
        shutil.rmtree(self.theme_dir)
        self.theme_dir.mkdir()
        (self.theme_dir / "theme.json").write_text(
            json.dumps({k: theme[k] for k in order if k in theme}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.assertNotEqual(self.install()["state"], "kept")
        self.assertEqual(sorted(p.name for p in (self.theme_dir / "assets").iterdir()), ["g.svg", "m.woff2"])

    def test_a_theme_the_owner_deleted_stays_deleted(self):
        self.install()
        shutil.rmtree(self.theme_dir)
        self.active.write_text('{"id":null}')
        self.assertEqual(self.install(), {"id": "thom-house", "worn": False, "state": "kept"})
        self.assertFalse(self.theme_dir.exists())

    def test_a_file_the_owner_put_under_a_shipped_name_is_kept(self):
        self.install()
        mine = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
        (self.theme_dir / "assets" / "g.svg").write_bytes(mine)
        self.install()
        self.assertEqual((self.theme_dir / "assets" / "g.svg").read_bytes(), mine)

    def test_a_failed_update_leaves_the_old_theme_whole(self):
        self.install()
        self.write_source(css='@font-face{font-family:"M";src:url("/api/theme-assets/thom-house/m.woff2")}',
                          assets={"m.woff2": WOFF2})
        real = rt._write

        def failing(path, data):
            if path.name == "theme.json":
                raise OSError("disk full")
            return real(path, data)
        with mock.patch.object(rt, "_write", failing):
            self.assertEqual(self.install()["state"], "error")
        self.assertTrue((self.theme_dir / "assets" / "g.svg").is_file())      # the old theme.json still loads it


if __name__ == "__main__":
    unittest.main()
