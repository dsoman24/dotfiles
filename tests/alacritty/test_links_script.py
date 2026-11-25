"""Tests for alacritty/.local/bin/links (parsing, TOML escaping, atomic writes, sh_cmd safety)."""

from __future__ import annotations

import os
import stat
import subprocess
import unittest

from tests.alacritty.helpers import AlacrittyHarness, requires_tomllib, tomllib


class TestLinksScript(unittest.TestCase):
    def setUp(self) -> None:
        self.h = AlacrittyHarness()
        self.addCleanup(self.h.cleanup)
        self.links_dir = self.h.iso.config / "links"
        self.out_file = self.h.iso.config / "alacritty" / "links.toml"

    def test_cli_usage_validation(self) -> None:
        for bad_args in (["unknown"], ["list", "extra"], ["a", "b"]):
            with self.subTest(args=bad_args):
                r = self.h.run_links(bad_args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("usage: links [list]", r.stderr)

    @requires_tomllib
    def test_missing_and_empty_links_dir_produce_valid_zero_pattern_toml(self) -> None:
        assert tomllib is not None
        # Missing links dir AND missing alacritty/ output dir:
        r_list = self.h.run_links(["list"])
        self.assertEqual(r_list.returncode, 0, r_list.stderr)
        self.assertEqual(r_list.stdout, "")

        r_run = self.h.run_links()
        self.assertEqual(r_run.returncode, 0, r_run.stderr)
        self.assertIn("links: 0 pattern(s) ->", r_run.stdout)
        self.assertTrue(self.out_file.is_file())
        self.assertEqual(stat.S_IMODE(self.out_file.stat().st_mode), 0o644)
        self.assertEqual(tomllib.loads(self.out_file.read_text(encoding="utf-8")), {})

        # Empty links dir behaves identically.
        self.links_dir.mkdir(parents=True)
        r_empty = self.h.run_links()
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr)
        self.assertIn("links: 0 pattern(s) ->", r_empty.stdout)

    @requires_tomllib
    def test_parsing_rules_multiple_files_symlinks_and_awk_safe_filenames(self) -> None:
        """Comments, blanks, CRLF, no-EOF-newline, spaces/tabs, symlinks, subdirs, and =/- filenames (A2)."""
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)

        # File 1: comments, blanks, CRLF, templated, templateless, single-token with {}.
        (self.links_dir / "01_core").write_bytes(
            b"\n"
            b"   # indented comment\r\n"
            b"# regular comment\n"
            b"   \t  \r\n"
            b"  (?-u:\\b)(PROJ|OPS)-[0-9]+(?-u:\\b)    https://jira.example.com/browse/{}  \r\n"
            b"(?-u:\\b)src://[^ ]+\n"
            b"single_token_{}_no_template\n"
            b"regex with spaces   https://space.example.com/{}?a={}\n"
        )

        # File 2: Stow symlink with literal tab in regex and NO trailing newline.
        real_pat = self.h.iso.root / "stowed_patterns"
        real_pat.write_bytes(b"foo\tbar   https://tab.example.com/{}")
        (self.links_dir / "02_stowed").symlink_to(real_pat)

        # Non-regular entries skipped cleanly.
        (self.links_dir / "03_subdir").mkdir()
        (self.links_dir / "04_broken").symlink_to(self.h.iso.root / "nonexistent")

        # Verify `links list` matches exact parsed regex<TAB>template pairs.
        r_list = self.h.run_links(["list"])
        self.assertEqual(r_list.returncode, 0, r_list.stderr)
        self.assertEqual(
            r_list.stdout.splitlines(),
            [
                r"(?-u:\b)(PROJ|OPS)-[0-9]+(?-u:\b)" + "\thttps://jira.example.com/browse/{}",
                r"(?-u:\b)src://[^ ]+" + "\t",
                "single_token_{}_no_template\t",
                "regex with spaces\thttps://space.example.com/{}?a={}",
                "foo\tbar\thttps://tab.example.com/{}",
            ],
        )

        # Compile and parse resulting links.toml with tomllib.
        r_compile = self.h.run_links()
        self.assertEqual(r_compile.returncode, 0, r_compile.stderr)
        self.assertIn("links: 5 pattern(s) ->", r_compile.stdout)
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

        data = tomllib.loads(self.out_file.read_text(encoding="utf-8"))
        hints = data["hints"]["enabled"]
        self.assertEqual(len(hints), 5)

        for h in hints:
            self.assertTrue(h["post_processing"])
            self.assertEqual(h["mouse"], {"enabled": True, "mods": "Command"})

        self.assertEqual(hints[0]["regex"], r"(?-u:\b)(PROJ|OPS)-[0-9]+(?-u:\b)")
        self.assertEqual(hints[0]["command"]["program"], "/bin/sh")
        self.assertEqual(hints[0]["command"]["args"][0], "-c")
        self.assertEqual(hints[0]["command"]["args"][2], "https://jira.example.com/browse/{}")

        # Templateless patterns use direct "/usr/bin/open".
        self.assertEqual(hints[1]["regex"], r"(?-u:\b)src://[^ ]+")
        self.assertEqual(hints[1]["command"], "/usr/bin/open")
        self.assertEqual(hints[2]["regex"], "single_token_{}_no_template")
        self.assertEqual(hints[2]["command"], "/usr/bin/open")

        # Regex with spaces and regex with literal tab preserved intact.
        self.assertEqual(hints[3]["regex"], "regex with spaces")
        self.assertEqual(hints[3]["command"]["args"][2], "https://space.example.com/{}?a={}")
        self.assertEqual(hints[4]["regex"], "foo\tbar")
        self.assertEqual(hints[4]["command"]["args"][2], "https://tab.example.com/{}")

        # A2: Filenames with '=' or leading '-' work even under relative XDG_CONFIG_HOME.
        rel_cfg = self.h.iso.root / "rel_cfg"
        (rel_cfg / "links").mkdir(parents=True)
        (rel_cfg / "links" / "-dash").write_text("DASH-[0-9]+\n", encoding="utf-8")
        (rel_cfg / "links" / "k=v").write_text("EQ-[0-9]+  https://eq.example.com/{}\n", encoding="utf-8")
        r_rel = self.h.run_links(
            cwd=rel_cfg,
            extra_env={"XDG_CONFIG_HOME": "."},
        )
        self.assertEqual(r_rel.returncode, 0, r_rel.stderr)
        rel_hints = tomllib.loads((rel_cfg / "alacritty" / "links.toml").read_text(encoding="utf-8"))["hints"]["enabled"]
        self.assertEqual([h["regex"] for h in rel_hints], ["DASH-[0-9]+", "EQ-[0-9]+"])

    @requires_tomllib
    def test_toml_escaping_for_quotes_backslashes_control_chars_and_utf8(self) -> None:
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)
        # Quotes, backslashes, ASCII control chars (\x01, \x08, \x0c, \x1b, \x7f), and UTF-8.
        raw_pattern = 'a"b\\c\x01\x08\x0c\x1b\x7f⟨⟩é'
        raw_tmpl = 'https://ex.com/"q"/{}'
        (self.links_dir / "tricky").write_text(f"{raw_pattern}   {raw_tmpl}\n", encoding="utf-8")

        r = self.h.run_links()
        self.assertEqual(r.returncode, 0, r.stderr)
        data = tomllib.loads(self.out_file.read_text(encoding="utf-8"))
        hint = data["hints"]["enabled"][0]
        self.assertEqual(hint["regex"], raw_pattern)
        self.assertEqual(hint["command"]["args"][2], raw_tmpl)

    @requires_tomllib
    def test_generated_sh_cmd_substitutes_all_placeholders_without_shell_injection(self) -> None:
        """Execute the generated /bin/sh -c loop against adversarial matches (zero injection, no re-scan)."""
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)
        (self.links_dir / "work").write_text(
            "ID-[0-9]+  https://ex.com/{}?mirror={}&end=1\n",
            encoding="utf-8",
        )
        r = self.h.run_links()
        self.assertEqual(r.returncode, 0, r.stderr)
        hint = tomllib.loads(self.out_file.read_text(encoding="utf-8"))["hints"]["enabled"][0]
        sh_cmd = hint["command"]["args"][1]
        tmpl = hint["command"]["args"][2]
        self.assertIn('exec /usr/bin/open "$u"', sh_cmd)

        # Replace only the final `/usr/bin/open` call with `printf` so we test the exact sh loop safely.
        test_cmd = sh_cmd.replace('exec /usr/bin/open "$u"', 'printf "%s\\n" "$u"')
        adversarial = [
            "ID-123",
            "A&B=1",
            "$(touch /tmp/should_never_exist)",
            "`id`",
            "x{}y",  # {} inside match must NOT trigger infinite loop or re-expansion
            "a'b\"c\\d",
            "two words",
            "-n",
            "glob*?[a]",
        ]
        for match in adversarial:
            with self.subTest(match=match):
                res = subprocess.run(
                    ["/bin/sh", "-c", test_cmd, tmpl, match],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(res.stdout, tmpl.replace("{}", match) + "\n")

    def test_compile_failure_preserves_existing_links_toml_and_cleans_temp(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 is still readable as root")
        self.links_dir.mkdir(parents=True)
        self.out_file.parent.mkdir(parents=True, exist_ok=True)
        self.out_file.write_text("# PREVIOUS VALID CONFIG\n", encoding="utf-8")

        bad = self.links_dir / "unreadable"
        bad.write_text("BUG-[0-9]+\n", encoding="utf-8")
        bad.chmod(0o000)
        self.addCleanup(lambda: bad.chmod(0o644) if bad.exists() else None)

        r = self.h.run_links()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.out_file.read_text(encoding="utf-8"), "# PREVIOUS VALID CONFIG\n")
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

    @requires_tomllib
    def test_xdg_unset_and_spaced_config_dir(self) -> None:
        assert tomllib is not None
        spaced_home = self.h.iso.root / "home with spaces"
        (spaced_home / ".config" / "links").mkdir(parents=True)
        (spaced_home / ".config" / "links" / "p").write_text("GO/[a-z]+  http://{}\n", encoding="utf-8")

        r = self.h.run_links(
            extra_env={"HOME": str(spaced_home), "XDG_CONFIG_HOME": None},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        out = spaced_home / ".config" / "alacritty" / "links.toml"
        data = tomllib.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(data["hints"]["enabled"]), 1)
        self.assertEqual(data["hints"]["enabled"][0]["regex"], "GO/[a-z]+")


if __name__ == "__main__":
    unittest.main()
