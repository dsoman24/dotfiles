"""Unit tests for tmux/.config/tmux/scripts/layers.sh."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_SCRIPTS_DIR

LAYERS_SH = TMUX_SCRIPTS_DIR / "layers.sh"


class TestLayersScript(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_layers_")
        self.addCleanup(self.iso.cleanup)
        self.iso.add_dispatcher("tmux", rules=[], default={"stdout": "", "stderr": "", "rc": 0})
        self.conf_dir = self.iso.root / "conf"
        self.conf_dir.mkdir()

    def _make_layer(self, name: str, content: str = "# init\n") -> Path:
        layer_dir = self.conf_dir / name
        layer_dir.mkdir(parents=True, exist_ok=True)
        init = layer_dir / "init.conf"
        init.write_text(content, encoding="utf-8")
        return init

    def _sourced_paths(self) -> list[str]:
        calls = self.iso.read_calls("tmux")
        return [c["argv"][1] for c in calls if len(c["argv"]) >= 2 and c["argv"][0] == "source-file"]

    def test_alphabetical_load_order(self) -> None:
        for name in ("20-beta", "10-alpha", "30-gamma"):
            self._make_layer(name)
        res = self.iso.run_bash(LAYERS_SH, [str(self.conf_dir)], extra_env={"LC_ALL": "C"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._sourced_paths(),
            [
                str(self.conf_dir / "10-alpha" / "init.conf"),
                str(self.conf_dir / "20-beta" / "init.conf"),
                str(self.conf_dir / "30-gamma" / "init.conf"),
            ],
        )

    def test_disable_layers_delimiters_and_token_boundaries(self) -> None:
        for name in ("foo", "foobar", "myfoo", "bar", "baz"):
            self._make_layer(name)

        cases = [
            ("", ["bar", "baz", "foo", "foobar", "myfoo"]),
            ("foo", ["bar", "baz", "foobar", "myfoo"]),
            ("foo bar", ["baz", "foobar", "myfoo"]),
            ("foo,bar", ["baz", "foobar", "myfoo"]),
            ("foo\tbar", ["baz", "foobar", "myfoo"]),
            ("foo\nbar", ["baz", "foobar", "myfoo"]),
            (",foo,, bar   baz,", ["foobar", "myfoo"]),
            ("\tfoo\n,bar\tbaz\n", ["foobar", "myfoo"]),
        ]
        for disable_val, expected_names in cases:
            with self.subTest(TMUX_DISABLE_LAYERS=disable_val):
                self.iso.clear_calls()
                res = self.iso.run_bash(
                    LAYERS_SH,
                    [str(self.conf_dir)],
                    extra_env={"LC_ALL": "C", "TMUX_DISABLE_LAYERS": disable_val},
                )
                self.assertEqual(res.returncode, 0)
                self.assertEqual(
                    self._sourced_paths(),
                    [str(self.conf_dir / n / "init.conf") for n in expected_names],
                )

    def test_directory_guards_and_empty_dir(self) -> None:
        reg_file = self.iso.root / "not_a_dir"
        reg_file.write_text("x", encoding="utf-8")

        for label, args in (
            ("missing_arg", []),
            ("empty_arg", [""]),
            ("nonexistent", [str(self.iso.root / "does_not_exist")]),
            ("regular_file", [str(reg_file)]),
            ("empty_dir", [str(self.conf_dir)]),
        ):
            with self.subTest(label=label):
                self.iso.clear_calls()
                res = self.iso.run_bash(LAYERS_SH, args)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(self.iso.read_calls("tmux"), [])

    def test_init_conf_edge_cases_and_spaces_in_dir(self) -> None:
        spaced_dir = self.iso.root / "dir with spaces"
        spaced_dir.mkdir()
        # Top-level init.conf (not in a subdir) -> ignored
        (spaced_dir / "init.conf").write_text("# top\n", encoding="utf-8")
        # Hidden dir -> ignored by default glob
        (spaced_dir / ".hidden").mkdir()
        (spaced_dir / ".hidden" / "init.conf").write_text("# hidden\n", encoding="utf-8")
        # Nested a/b/init.conf -> ignored
        (spaced_dir / "nested" / "sub").mkdir(parents=True)
        (spaced_dir / "nested" / "sub" / "init.conf").write_text("# deep\n", encoding="utf-8")
        # Dir without init.conf -> skipped
        (spaced_dir / "empty_layer").mkdir()
        # init.conf is a directory -> skipped
        (spaced_dir / "dir_init" / "init.conf").mkdir(parents=True)
        # Broken symlink init.conf -> skipped
        (spaced_dir / "broken_sym").mkdir()
        (spaced_dir / "broken_sym" / "init.conf").symlink_to(spaced_dir / "missing_target")
        # Valid symlink init.conf -> sourced
        target = self.iso.root / "real_init.conf"
        target.write_text("# target\n", encoding="utf-8")
        (spaced_dir / "good_sym").mkdir()
        (spaced_dir / "good_sym" / "init.conf").symlink_to(target)

        res = self.iso.run_bash(LAYERS_SH, [str(spaced_dir)], extra_env={"LC_ALL": "C"})
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self._sourced_paths(), [str(spaced_dir / "good_sym" / "init.conf")])

    def test_continues_after_source_file_failure(self) -> None:
        first = self._make_layer("10-bad")
        second = self._make_layer("20-good")
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"exact": ["source-file", str(first)], "stderr": "bad line\n", "rc": 1}],
            default={"stdout": "", "stderr": "", "rc": 0},
        )
        res = self.iso.run_bash(LAYERS_SH, [str(self.conf_dir)], extra_env={"LC_ALL": "C"})
        self.assertEqual(res.returncode, 0)
        self.assertIn("bad line", res.stderr)
        self.assertEqual(self._sourced_paths(), [str(first), str(second)])

    def test_disable_layers_tab_delimited_regression(self) -> None:
        for name in ("alpha", "beta", "gamma"):
            self._make_layer(name)
        res = self.iso.run_bash(
            LAYERS_SH,
            [str(self.conf_dir)],
            extra_env={"LC_ALL": "C", "TMUX_DISABLE_LAYERS": "alpha\tbeta"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self._sourced_paths(), [str(self.conf_dir / "gamma" / "init.conf")])

    def test_symlinked_layer_directory(self) -> None:
        ext_layer = self.iso.root / "external_layer"
        ext_layer.mkdir()
        (ext_layer / "init.conf").write_text("# external\n", encoding="utf-8")
        (self.conf_dir / "15-sym_layer").symlink_to(ext_layer)
        (self.conf_dir / "25-broken_dir").symlink_to(self.iso.root / "no_such_dir")
        normal = self._make_layer("10-normal")

        res = self.iso.run_bash(LAYERS_SH, [str(self.conf_dir)], extra_env={"LC_ALL": "C"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            self._sourced_paths(),
            [str(normal), str(self.conf_dir / "15-sym_layer" / "init.conf")],
        )

        # Symlinked layer directory can also be disabled by its link directory name
        self.iso.clear_calls()
        res_dis = self.iso.run_bash(
            LAYERS_SH,
            [str(self.conf_dir)],
            extra_env={"LC_ALL": "C", "TMUX_DISABLE_LAYERS": "15-sym_layer"},
        )
        self.assertEqual(res_dis.returncode, 0, res_dis.stderr)
        self.assertEqual(self._sourced_paths(), [str(normal)])


if __name__ == "__main__":
    unittest.main()
