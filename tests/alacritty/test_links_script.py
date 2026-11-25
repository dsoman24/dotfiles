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
        expected_header = f"# Written by `links` from {self.links_dir}/*; don't edit, rerun it."

        # Missing links dir AND missing alacritty/ output dir:
        r_list = self.h.run_links(["list"])
        self.assertEqual(r_list.returncode, 0, r_list.stderr)
        self.assertEqual(r_list.stdout, "")

        r_run = self.h.run_links()
        self.assertEqual(r_run.returncode, 0, r_run.stderr)
        self.assertIn("links: 0 pattern(s) ->", r_run.stdout)
        self.assertTrue(self.out_file.is_file())
        self.assertEqual(stat.S_IMODE(self.out_file.stat().st_mode), 0o644)
        out_text = self.out_file.read_text(encoding="utf-8")
        self.assertEqual(out_text.splitlines()[0], expected_header)
        self.assertEqual(tomllib.loads(out_text), {})

        # Empty links dir behaves identically for both `links list` and `links`.
        self.links_dir.mkdir(parents=True)
        r_empty_list = self.h.run_links(["list"])
        self.assertEqual(r_empty_list.returncode, 0, r_empty_list.stderr)
        self.assertEqual(r_empty_list.stdout, "")

        r_empty = self.h.run_links()
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr)
        self.assertIn("links: 0 pattern(s) ->", r_empty.stdout)
        self.assertEqual(self.out_file.read_text(encoding="utf-8").splitlines()[0], expected_header)

        # Hidden dotfiles (.DS_Store) and comment-only files yield zero patterns.
        (self.links_dir / ".DS_Store").write_text("HIDDEN-[0-9]+  https://hidden.example.com/{}\n", encoding="utf-8")
        (self.links_dir / "comments_only").write_bytes(b"# just comments\n   \t\r\n  # another\r\n")
        r_hidden_list = self.h.run_links(["list"])
        self.assertEqual(r_hidden_list.returncode, 0, r_hidden_list.stderr)
        self.assertEqual(r_hidden_list.stdout, "")

        r_hidden = self.h.run_links()
        self.assertEqual(r_hidden.returncode, 0, r_hidden.stderr)
        self.assertIn("links: 0 pattern(s) ->", r_hidden.stdout)
        self.assertEqual(tomllib.loads(self.out_file.read_text(encoding="utf-8")), {})

    @requires_tomllib
    def test_parsing_rules_multiple_files_symlinks_and_awk_safe_filenames(self) -> None:
        """Comments, blanks, CRLF, no-EOF-newline, spaces/tabs, NF>1 without {}, inline #, symlinks, A2."""
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)

        # File 1: comments, blanks, CRLF, templated, templateless, NF>1 without {}, tab sep, inline #.
        (self.links_dir / "01_core").write_bytes(
            b"\n"
            b"   # indented comment\r\n"
            b"# regular comment\n"
            b"   \t  \r\n"
            b"  (?-u:\\b)(PROJ|OPS)-[0-9]+(?-u:\\b)    https://jira.example.com/browse/{}  \r\n"
            b"(?-u:\\b)src://[^ ]+\n"
            b"single_token_{}_no_template\n"
            b"regex with spaces   https://space.example.com/{}?a={}\n"
            b"foo bar\n"
            b"a{}b bar\n"
            b"\tTAB-[0-9]+\thttps://tab.example.com/{}#anchor\t\n"
            b"(?-u:\\b)#[0-9]+   https://gh.example.com/{}#top\n"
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
                "foo bar\t",
                "a{}b bar\t",
                "TAB-[0-9]+\thttps://tab.example.com/{}#anchor",
                r"(?-u:\b)#[0-9]+" + "\thttps://gh.example.com/{}#top",
                "foo\tbar\thttps://tab.example.com/{}",
            ],
        )

        # Compile and parse resulting links.toml with tomllib.
        r_compile = self.h.run_links()
        self.assertEqual(r_compile.returncode, 0, r_compile.stderr)
        self.assertIn("links: 9 pattern(s) ->", r_compile.stdout)
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

        raw_out = self.out_file.read_text(encoding="utf-8")
        self.assertEqual(
            raw_out.splitlines()[0],
            f"# Written by `links` from {self.links_dir}/*; don't edit, rerun it.",
        )
        data = tomllib.loads(raw_out)
        hints = data["hints"]["enabled"]
        self.assertEqual(len(hints), 9)

        for h in hints:
            self.assertTrue(h["post_processing"])
            self.assertEqual(h["mouse"], {"enabled": True, "mods": "Command"})

        self.assertEqual(hints[0]["regex"], r"(?-u:\b)(PROJ|OPS)-[0-9]+(?-u:\b)")
        self.assertEqual(hints[0]["command"]["program"], "/bin/sh")
        self.assertEqual(hints[0]["command"]["args"][0], "-c")
        self.assertEqual(hints[0]["command"]["args"][2], "https://jira.example.com/browse/{}")

        # Templateless patterns (including NF > 1 without {} in $NF) use direct "/usr/bin/open".
        self.assertEqual(hints[1]["regex"], r"(?-u:\b)src://[^ ]+")
        self.assertEqual(hints[1]["command"], "/usr/bin/open")
        self.assertEqual(hints[2]["regex"], "single_token_{}_no_template")
        self.assertEqual(hints[2]["command"], "/usr/bin/open")

        # Regex with spaces, NF > 1 templateless, tab separator, inline # fragments, and literal tab.
        self.assertEqual(hints[3]["regex"], "regex with spaces")
        self.assertEqual(hints[3]["command"]["args"][2], "https://space.example.com/{}?a={}")
        self.assertEqual(hints[4]["regex"], "foo bar")
        self.assertEqual(hints[4]["command"], "/usr/bin/open")
        self.assertEqual(hints[5]["regex"], "a{}b bar")
        self.assertEqual(hints[5]["command"], "/usr/bin/open")
        self.assertEqual(hints[6]["regex"], "TAB-[0-9]+")
        self.assertEqual(hints[6]["command"]["args"][2], "https://tab.example.com/{}#anchor")
        self.assertEqual(hints[7]["regex"], r"(?-u:\b)#[0-9]+")
        self.assertEqual(hints[7]["command"]["args"][2], "https://gh.example.com/{}#top")
        self.assertEqual(hints[8]["regex"], "foo\tbar")
        self.assertEqual(hints[8]["command"]["args"][2], "https://tab.example.com/{}")

        # A2: Filenames with '=' or leading '-' work for both `links list` and `links` under relative XDG.
        rel_cfg = self.h.iso.root / "rel_cfg"
        (rel_cfg / "links").mkdir(parents=True)
        (rel_cfg / "links" / "-dash").write_text("DASH-[0-9]+\n", encoding="utf-8")
        (rel_cfg / "links" / "k=v").write_text("EQ-[0-9]+  https://eq.example.com/{}\n", encoding="utf-8")
        r_rel_list = self.h.run_links(
            ["list"],
            cwd=rel_cfg,
            extra_env={"XDG_CONFIG_HOME": "."},
        )
        self.assertEqual(r_rel_list.returncode, 0, r_rel_list.stderr)
        self.assertEqual(
            r_rel_list.stdout.splitlines(),
            ["DASH-[0-9]+\t", "EQ-[0-9]+\thttps://eq.example.com/{}"],
        )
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
        # Quotes, backslashes, ASCII control chars (\x01, \x08, \x0c, mid-line \r, \x1b, \x7f), and UTF-8.
        raw_pattern = 'a"b\\c\x01\x08\x0c\r\x1b\x7f⟨⟩é'
        raw_tmpl = 'https://ex.com/"q"/{}'
        (self.links_dir / "tricky").write_bytes(f"{raw_pattern}   {raw_tmpl}\n".encode("utf-8"))

        r = self.h.run_links()
        self.assertEqual(r.returncode, 0, r.stderr)
        raw_toml = self.out_file.read_text(encoding="utf-8")
        self.assertIn(r"\r", raw_toml)
        data = tomllib.loads(raw_toml)
        hint = data["hints"]["enabled"][0]
        self.assertEqual(hint["regex"], raw_pattern)
        self.assertEqual(hint["command"]["args"][2], raw_tmpl)

    @requires_tomllib
    def test_generated_sh_cmd_substitutes_all_placeholders_without_shell_injection(self) -> None:
        """Execute the generated /bin/sh -c loop across boundary/adversarial templates & matches."""
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)
        templates = [
            "https://ex.com/{}?mirror={}&end=1",
            "{}",
            "{}{}",
            "http://{}",
            "{}/tail",
            "https://ex.com/'$(id)'/{}?q={}",
        ]
        (self.links_dir / "work").write_text(
            "".join(f"ID{i}-[0-9]+  {t}\n" for i, t in enumerate(templates)),
            encoding="utf-8",
        )
        r = self.h.run_links()
        self.assertEqual(r.returncode, 0, r.stderr)
        hints = tomllib.loads(self.out_file.read_text(encoding="utf-8"))["hints"]["enabled"]
        self.assertEqual(len(hints), len(templates))

        adversarial = [
            "",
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
        for hint, expected_tmpl in zip(hints, templates):
            sh_cmd = hint["command"]["args"][1]
            tmpl = hint["command"]["args"][2]
            self.assertEqual(tmpl, expected_tmpl)
            self.assertIn('exec /usr/bin/open "$u"', sh_cmd)
            # Replace only the final `/usr/bin/open` call with `printf` so we test the exact sh loop safely.
            test_cmd = sh_cmd.replace('exec /usr/bin/open "$u"', 'printf "%s\\n" "$u"')
            for match in adversarial:
                with self.subTest(tmpl=tmpl, match=match):
                    res = subprocess.run(
                        ["/bin/sh", "-c", test_cmd, tmpl, match],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    self.assertEqual(res.stdout, tmpl.replace("{}", match) + "\n")

    @requires_tomllib
    def test_symlink_replacement_stale_hint_removal_and_post_compile_write_failure(self) -> None:
        """Atomic symlink replacement, rerun stale-hint removal, and post-compile write failure cleanup."""
        assert tomllib is not None
        self.links_dir.mkdir(parents=True)
        self.out_file.parent.mkdir(parents=True, exist_ok=True)

        # 1) Symlink at links.toml is replaced atomically without mutating its sentinel target.
        sentinel = self.h.iso.root / "links_sentinel.toml"
        sentinel.write_text("# ORIGINAL LINKS SENTINEL\n", encoding="utf-8")
        self.out_file.symlink_to(sentinel)

        pat_file = self.links_dir / "work"
        pat_file.write_text(
            "PROJ-[0-9]+  https://jira.example.com/{}\n"
            "OLD-[0-9]+   https://old.example.com/{}\n",
            encoding="utf-8",
        )
        r1 = self.h.run_links()
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("links: 2 pattern(s) ->", r1.stdout)
        self.assertFalse(self.out_file.is_symlink())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "# ORIGINAL LINKS SENTINEL\n")
        self.assertEqual(stat.S_IMODE(self.out_file.stat().st_mode), 0o644)
        self.assertEqual(
            [h["regex"] for h in tomllib.loads(self.out_file.read_text(encoding="utf-8"))["hints"]["enabled"]],
            ["PROJ-[0-9]+", "OLD-[0-9]+"],
        )

        # 2) Rerunning after shrinking/deleting pattern files removes stale hints cleanly.
        pat_file.write_text("PROJ-[0-9]+  https://jira.example.com/{}\n", encoding="utf-8")
        r2 = self.h.run_links()
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("links: 1 pattern(s) ->", r2.stdout)
        self.assertEqual(
            [h["regex"] for h in tomllib.loads(self.out_file.read_text(encoding="utf-8"))["hints"]["enabled"]],
            ["PROJ-[0-9]+"],
        )

        pat_file.unlink()
        r3 = self.h.run_links()
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertIn("links: 0 pattern(s) ->", r3.stdout)
        self.assertEqual(tomllib.loads(self.out_file.read_text(encoding="utf-8")), {})

        # 3) Directory at links.toml is rejected cleanly without moving temp files inside it.
        self.out_file.unlink()
        self.out_file.mkdir()
        (self.links_dir / "fresh").write_text("NEW-[0-9]+\n", encoding="utf-8")
        r_dir = self.h.run_links()
        self.assertNotEqual(r_dir.returncode, 0)
        self.assertIn("is a directory", r_dir.stderr)
        self.assertTrue(self.out_file.is_dir())
        self.assertEqual(list(self.out_file.iterdir()), [])
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

        # 4) Post-compile mv -f failure cleans up $tmp via EXIT trap and preserves existing links.toml.
        self.out_file.rmdir()
        self.out_file.write_text("# KEEP EXISTING\n", encoding="utf-8")
        mv_shim = self.h.iso.add_script_shim("mv", "#!/bin/sh\nexit 1\n")
        self.addCleanup(lambda: mv_shim.unlink() if mv_shim.exists() else None)
        r_mv = self.h.run_links()
        mv_shim.unlink()
        self.assertNotEqual(r_mv.returncode, 0)
        self.assertEqual(self.out_file.read_text(encoding="utf-8"), "# KEEP EXISTING\n")
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

        # 5) Read-only output dir (non-root) fails at mktemp, preserving existing links.toml.
        if os.geteuid() != 0:
            self.out_file.parent.chmod(0o555)
            self.addCleanup(
                lambda: self.out_file.parent.chmod(0o755) if self.out_file.parent.exists() else None
            )
            r_ro = self.h.run_links()
            self.out_file.parent.chmod(0o755)
            self.assertNotEqual(r_ro.returncode, 0)
            self.assertEqual(self.out_file.read_text(encoding="utf-8"), "# KEEP EXISTING\n")
            self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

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

        r_list = self.h.run_links(["list"])
        self.assertNotEqual(r_list.returncode, 0)

        r = self.h.run_links()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.out_file.read_text(encoding="utf-8"), "# PREVIOUS VALID CONFIG\n")
        self.assertEqual(list(self.out_file.parent.glob(".links.toml.*")), [])

    @requires_tomllib
    def test_xdg_unset_empty_and_spaced_config_dir(self) -> None:
        assert tomllib is not None
        for label, xdg_val in (("unset", None), ("empty", "")):
            with self.subTest(xdg=label):
                spaced_home = self.h.iso.root / f"home with spaces {label}"
                (spaced_home / ".config" / "links").mkdir(parents=True)
                (spaced_home / ".config" / "links" / "p").write_text("GO/[a-z]+  http://{}\n", encoding="utf-8")

                r = self.h.run_links(
                    extra_env={"HOME": str(spaced_home), "XDG_CONFIG_HOME": xdg_val},
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                out = spaced_home / ".config" / "alacritty" / "links.toml"
                data = tomllib.loads(out.read_text(encoding="utf-8"))
                self.assertEqual(len(data["hints"]["enabled"]), 1)
                self.assertEqual(data["hints"]["enabled"][0]["regex"], "GO/[a-z]+")


if __name__ == "__main__":
    unittest.main()
