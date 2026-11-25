"""Unit tests for tests/run CLI, tests/common.py isolation, Stow packaging, and repo hygiene."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import tests.common as common
from tests.common import (
    ALACRITTY_BIN_DIR,
    BASH,
    IsolatedEnv,
    PYTHON,
    REPO_ROOT,
    TMUX_DIR,
    ZSH_CONFIG_DIR,
    ZSH_DIR,
    make_git_repo,
)

RUNNER_PATH = REPO_ROOT / "tests" / "run"
STOW = shutil.which("stow")
ZSH = shutil.which("zsh")


def _load_runner_module():
    loader = importlib.machinery.SourceFileLoader("dotfiles_test_runner", str(RUNNER_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestRunnerCli(unittest.TestCase):
    """Verify tests/run argument dispatch, verbosity flags, and invalid-target rejection."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = _load_runner_module()

    def test_build_command_valid_targets_and_verbosity_dedup(self) -> None:
        py = sys.executable

        # Default (no args)
        cmd, err = self.runner.build_command([])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"])

        # Leading flags: -q/--quiet/-v/--verbose must not duplicate -v
        for flag in ("-q", "--quiet", "-v", "--verbose"):
            cmd, err = self.runner.build_command([flag, "-k", "test_cli_usage_validation"])
            self.assertIsNone(err)
            self.assertEqual(
                cmd,
                [py, "-m", "unittest", "discover", "-s", "tests", "-t", ".", flag, "-k", "test_cli_usage_validation"],
            )

        # Leading non-verbosity flag adds single -v
        cmd, err = self.runner.build_command(["-k", "test_vcs"])
        self.assertIsNone(err)
        self.assertEqual(
            cmd,
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v", "-k", "test_vcs"],
        )

        # Direct child package dir shortcut (and trailing slash)
        for arg in ("tmux", "tmux/", "alacritty"):
            pkg = arg.rstrip("/")
            cmd, err = self.runner.build_command([arg, "-k", "test_foo"])
            self.assertIsNone(err)
            self.assertEqual(
                cmd,
                [py, "-m", "unittest", "discover", "-s", f"tests/{pkg}", "-t", ".", "-v", "-k", "test_foo"],
            )

        cmd, err = self.runner.build_command(["tmux", "-q"])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "discover", "-s", "tests/tmux", "-t", ".", "-q"])

        # Path-style package args
        for arg in ("tests/alacritty", "./tests/alacritty", "tests/alacritty/"):
            cmd, err = self.runner.build_command([arg])
            self.assertIsNone(err)
            self.assertEqual(
                cmd,
                [py, "-m", "unittest", "discover", "-s", "tests/alacritty", "-t", ".", "-v"],
            )

        cmd, err = self.runner.build_command(["tests"])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"])

        # File path under tests/
        cmd, err = self.runner.build_command(["tests/alacritty/test_links_script.py", "-q"])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "tests.alacritty.test_links_script", "-q"])

        # Dotted module path
        cmd, err = self.runner.build_command(["tests.tmux.test_layers"])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "-v", "tests.tmux.test_layers"])

        cmd, err = self.runner.build_command(["tests.tmux.test_layers", "--quiet"])
        self.assertIsNone(err)
        self.assertEqual(cmd, [py, "-m", "unittest", "tests.tmux.test_layers", "--quiet"])

    def test_rejects_invalid_paths_cleanly(self) -> None:
        invalid_targets = (
            "..",
            ".",
            "__pycache__",
            "/tmp",
            "tests/..",
            "tests/__pycache__",
            "tests/nonexistent_pkg",
            "tests/.hidden",
            "../tests/tmux",
            "alacritty/..",
            "foo/bar",
        )
        for target in invalid_targets:
            with self.subTest(target=target):
                res = subprocess.run(
                    [str(RUNNER_PATH), target],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                )
                self.assertEqual(res.returncode, 2, msg=f"target={target!r} stderr={res.stderr!r}")
                self.assertIn("invalid test target", res.stderr)

    def test_live_cli_dispatch_modes(self) -> None:
        # 1. Package dir + -k filter
        r_pkg = subprocess.run(
            [str(RUNNER_PATH), "alacritty", "-k", "test_cli_usage_validation"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        self.assertEqual(r_pkg.returncode, 0, msg=r_pkg.stderr)
        self.assertIn("Ran 1 test", r_pkg.stderr)
        self.assertIn("test_cli_usage_validation", r_pkg.stderr)

        # 2. Path-style package dir + -k filter
        r_path = subprocess.run(
            [str(RUNNER_PATH), "tests/alacritty", "-k", "test_cli_usage_validation"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        self.assertEqual(r_path.returncode, 0, msg=r_path.stderr)
        self.assertIn("Ran 1 test", r_path.stderr)

        # 3. Dotted module/method target
        r_mod = subprocess.run(
            [str(RUNNER_PATH), "tests.alacritty.test_links_script.TestLinksScript.test_cli_usage_validation"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        self.assertEqual(r_mod.returncode, 0, msg=r_mod.stderr)
        self.assertIn("Ran 1 test", r_mod.stderr)

        # 4. Leading -q suppresses verbose test listing (does not duplicate -v)
        r_quiet = subprocess.run(
            [str(RUNNER_PATH), "-q", "-k", "test_cli_usage_validation"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        self.assertEqual(r_quiet.returncode, 0, msg=r_quiet.stderr)
        self.assertIn("Ran 1 test", r_quiet.stderr)
        self.assertNotIn("test_cli_usage_validation (", r_quiet.stderr)


class TestIsolatedEnv(unittest.TestCase):
    """Verify IsolatedEnv host-leak scrubbing, PATH filtering, and dispatcher shims."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="harness_test_")

    def tearDown(self) -> None:
        self.iso.cleanup()

    def test_scrubs_bash_env_and_does_not_execute_host_script(self) -> None:
        marker = self.iso.root / "bash_env_ran.marker"
        evil = self.iso.root / "host_bash_env.sh"
        evil.write_text(f'echo leaked > "{marker}"\n', encoding="utf-8")

        with mock.patch.dict(os.environ, {"BASH_ENV": str(evil), "ENV": str(evil)}):
            env = self.iso.base_env()
            self.assertNotIn("BASH_ENV", env)
            self.assertNotIn("ENV", env)
            res = self.iso.run_bash("printf 'clean'", cmd_string=True)

        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertEqual(res.stdout, "clean")
        self.assertFalse(marker.exists(), "Host BASH_ENV script must never execute in run_bash")

    def test_scrubs_cdpath_so_relative_cd_prints_single_line(self) -> None:
        cdpath_root = self.iso.root / "cdpath_root"
        (cdpath_root / "sub").mkdir(parents=True)
        work = self.iso.root / "work"
        local_sub = work / "sub"
        local_sub.mkdir(parents=True)

        with mock.patch.dict(os.environ, {"CDPATH": str(cdpath_root)}):
            env = self.iso.base_env()
            self.assertNotIn("CDPATH", env)
            res = self.iso.run_bash("cd sub && pwd -P", cwd=work, cmd_string=True)

        self.assertEqual(res.returncode, 0, msg=res.stderr)
        lines = res.stdout.splitlines()
        self.assertEqual(lines, [str(local_sub.resolve())])

    def test_scrubs_git_config_and_misc_host_env_vars(self) -> None:
        leaked = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "user.name",
            "GIT_CONFIG_VALUE_0": "Leaked Host User",
            "GIT_CONFIG_KEY_42": "core.pager",
            "GIT_CONFIG_VALUE_42": "evil-pager",
            "GIT_CONFIG_PARAMETERS": "'user.name=Leaked'",
            "GIT_COMMON_DIR": "/nonexistent/git-common",
            "GIT_CONFIG": "/nonexistent/gitconfig",
            "GLOBIGNORE": "*.txt",
            "POSIXLY_CORRECT": "1",
            "TERMINFO": "/nonexistent/terminfo",
            "TERMINFO_DIRS": "/nonexistent/terminfo_dirs",
            "TMUX_PLUGIN_MANAGER_PATH": "/nonexistent/tpm",
            "LESS": "-FRX",
            "LESSOPEN": "|/bin/false %s",
            "PAGER": "evil-pager",
            "ZSH_TRACE_FILE": str(self.iso.root / "leaked_trace"),
            "TERM": "weird-host-term",
        }
        with mock.patch.dict(os.environ, leaked):
            env = self.iso.base_env()
            for key in leaked:
                if key == "TERM":
                    self.assertEqual(env.get("TERM"), "xterm-256color")
                else:
                    self.assertNotIn(key, env, msg=f"{key} leaked into base_env()")

            # Explicit override / unset via extra still works.
            self.assertEqual(self.iso.base_env({"TERM": "dumb"}).get("TERM"), "dumb")
            self.assertNotIn("TERM", self.iso.base_env({"TERM": None}))

            # Real git invocation inside isolated repo must not see leaked GIT_CONFIG_KEY_0.
            repo = make_git_repo(self.iso.root / "repo", self.iso)
            git_out = subprocess.run(
                ["git", "config", "--list"],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertNotIn("Leaked Host User", git_out.stdout)
            self.assertNotIn("evil-pager", git_out.stdout)

    def test_strips_host_local_bin_and_cargo_bin_from_default_path(self) -> None:
        fake_home = self.iso.root / "fake_host_home"
        local_bin = fake_home / ".local" / "bin"
        cargo_bin = fake_home / ".cargo" / "bin"
        for d, name in ((local_bin, "host_local_wrapper"), (cargo_bin, "host_cargo_wrapper")):
            d.mkdir(parents=True)
            exe = d / name
            exe.write_text("#!/bin/sh\necho leaked\n", encoding="utf-8")
            exe.chmod(0o755)

        host_path = os.pathsep.join([str(local_bin), f"{cargo_bin}/", "~/.local/bin", "/usr/bin", "/bin"])
        with mock.patch.dict(os.environ, {"HOME": str(fake_home), "PATH": host_path}):
            default_path = self.iso.base_env()["PATH"]
            sanitized_path = self.iso.sanitize_path()

        for label, checked_path in (("base_env", default_path), ("sanitize_path", sanitized_path)):
            entries = [os.path.realpath(p) for p in checked_path.split(os.pathsep) if p]
            self.assertEqual(entries[0], os.path.realpath(str(self.iso.bin_dir)), msg=label)
            self.assertNotIn(os.path.realpath(str(local_bin)), entries, msg=label)
            self.assertNotIn(os.path.realpath(str(cargo_bin)), entries, msg=label)
            self.assertIsNone(shutil.which("host_local_wrapper", path=checked_path), msg=label)
            self.assertIsNone(shutil.which("host_cargo_wrapper", path=checked_path), msg=label)

    def test_add_dispatcher_logging_rules_stdin_env_and_spaced_python(self) -> None:
        spaced_py_dir = self.iso.root / "python dir with spaces"
        spaced_py_dir.mkdir(parents=True)
        spaced_py = spaced_py_dir / "python3"
        spaced_py.symlink_to(PYTHON)

        with mock.patch.object(common, "PYTHON", str(spaced_py)):
            shim = self.iso.add_dispatcher(
                "mytool",
                rules=[
                    {"exact": ["ping", "with space"], "stdout": "pong\n", "rc": 0},
                    {"prefix": ["fail"], "stderr": "boom\n", "rc": 7},
                    {"contains": ["--flag"], "stdout": "flagged\n", "rc": 0},
                    {"regex": r"^re-\d+$", "stdout": "matched-re\n", "rc": 0},
                ],
                default={"stdout": "fallback\n", "rc": 3},
                log_env=("CUSTOM_FLAG", "ABSENT_FLAG"),
                log_stdin=True,
            )

        self.assertTrue(os.access(shim, os.X_OK))

        r1 = subprocess.run(
            [str(shim), "ping", "with space"],
            env=self.iso.base_env({"CUSTOM_FLAG": "yes"}),
            input="hello stdin\n",
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual((r1.returncode, r1.stdout, r1.stderr), (0, "pong\n", ""))

        r2 = subprocess.run(
            [str(shim), "fail", "now"],
            env=self.iso.base_env(),
            input="",
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual((r2.returncode, r2.stdout, r2.stderr), (7, "", "boom\n"))

        r3 = subprocess.run(
            [str(shim), "a", "--flag", "b"],
            env=self.iso.base_env(),
            input="",
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual((r3.returncode, r3.stdout), (0, "flagged\n"))

        r4 = subprocess.run(
            [str(shim), "re-42"],
            env=self.iso.base_env(),
            input="",
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual((r4.returncode, r4.stdout), (0, "matched-re\n"))

        r5 = subprocess.run(
            [str(shim), "unmatched"],
            env=self.iso.base_env(),
            input="",
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        self.assertEqual((r5.returncode, r5.stdout), (3, "fallback\n"))

        calls = self.iso.read_calls("mytool")
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0]["argv"], ["ping", "with space"])
        self.assertEqual(calls[0]["stdin"], "hello stdin\n")
        self.assertEqual(calls[0]["env"], {"CUSTOM_FLAG": "yes"})
        self.assertEqual(calls[1]["argv"], ["fail", "now"])
        self.assertEqual(calls[1]["env"], {})

        self.iso.clear_calls()
        self.assertEqual(self.iso.read_calls(), [])


class TestRepoStowAndHygiene(unittest.TestCase):
    """Verify GNU Stow packaging safety, executable bits, and non-dsoman24 script syntax."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="repo_hygiene_")

    def tearDown(self) -> None:
        self.iso.cleanup()

    @unittest.skipUnless(STOW, "stow not installed")
    def test_stow_tests_package_links_zero_files(self) -> None:
        assert STOW is not None
        target = self.iso.root / "stow_target_tests"
        target.mkdir()
        res = subprocess.run(
            [STOW, "-n", "-v", "-t", str(target), "-d", str(REPO_ROOT), "tests"],
            cwd=str(self.iso.root),
            env=self.iso.base_env(),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        combined = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, msg=combined)
        self.assertNotIn("LINK:", combined)

    @unittest.skipUnless(STOW, "stow not installed")
    def test_stow_all_packages_clean_in_fresh_and_preexisting_home(self) -> None:
        assert STOW is not None
        packages = ("alacritty", "nvim", "tmux", "zsh")

        # 1. Fresh empty $HOME
        fresh = self.iso.root / "fresh_home"
        fresh.mkdir()
        r_fresh = subprocess.run(
            [STOW, "-n", "-v", "-t", str(fresh), *packages],
            cwd=str(REPO_ROOT),
            env=self.iso.base_env({"HOME": str(fresh)}),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        out_fresh = r_fresh.stdout + r_fresh.stderr
        self.assertEqual(r_fresh.returncode, 0, msg=out_fresh)
        self.assertNotIn("CONFLICT", out_fresh)
        self.assertIn("LINK:", out_fresh)

        # 2. Pre-existing $HOME with existing ~/.config/{alacritty,tmux,zsh} and generated/local files
        pre = self.iso.root / "preexisting_home"
        existing_files = (
            ".config/alacritty/theme.toml",
            ".config/alacritty/links.toml",
            ".config/alacritty/local.toml",
            ".config/tmux/local.conf",
            ".config/zsh/local.zsh",
        )
        for rel in existing_files:
            p = pre / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# pre-existing machine file\n", encoding="utf-8")

        r_pre = subprocess.run(
            [STOW, "-n", "-v", "-t", str(pre), *packages],
            cwd=str(REPO_ROOT),
            env=self.iso.base_env({"HOME": str(pre)}),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        out_pre = r_pre.stdout + r_pre.stderr
        self.assertEqual(r_pre.returncode, 0, msg=out_pre)
        self.assertNotIn("CONFLICT", out_pre)
        self.assertIn("LINK:", out_pre)

    @unittest.skipUnless(STOW, "stow not installed")
    def test_stowrc_ignores_untracked_local_and_generated_files_in_worktree(self) -> None:
        """Prove .stowrc actively ignores untracked generated/local files even in a clean git worktree."""
        assert STOW is not None
        staged_repo = self.iso.root / "staged_repo"
        staged_repo.mkdir()
        shutil.copy2(REPO_ROOT / ".stowrc", staged_repo / ".stowrc")

        # Populate tracked + untracked generated/local files in the stow source tree
        src_files = (
            "alacritty/.config/alacritty/alacritty.toml",
            "alacritty/.config/alacritty/theme.toml",
            "alacritty/.config/alacritty/links.toml",
            "alacritty/.config/alacritty/local.toml",
            "tmux/.config/tmux/tmux.conf",
            "tmux/.config/tmux/local.conf",
            "zsh/.config/zsh/env.zsh",
            "zsh/.config/zsh/local.zsh",
        )
        for rel in src_files:
            p = staged_repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# source\n", encoding="utf-8")

        # Pre-existing conflicting files at target $HOME
        target = self.iso.root / "staged_home"
        for rel in (
            ".config/alacritty/theme.toml",
            ".config/alacritty/links.toml",
            ".config/alacritty/local.toml",
            ".config/tmux/local.conf",
            ".config/zsh/local.zsh",
        ):
            p = target / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# host local\n", encoding="utf-8")

        res = subprocess.run(
            [STOW, "-n", "-v", "-t", str(target), "alacritty", "tmux", "zsh"],
            cwd=str(staged_repo),
            env=self.iso.base_env({"HOME": str(target)}),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, msg=out)
        self.assertNotIn("CONFLICT", out)
        self.assertIn("LINK: .config/alacritty/alacritty.toml", out)
        self.assertIn("LINK: .config/tmux/tmux.conf", out)
        self.assertIn("LINK: .config/zsh/env.zsh", out)
        for ignored in ("theme.toml", "links.toml", "local.toml", "local.conf", "local.zsh"):
            self.assertNotIn(ignored, out)

    def test_executable_bits_on_entrypoints(self) -> None:
        for path in (
            RUNNER_PATH,
            ALACRITTY_BIN_DIR / "theme",
            ALACRITTY_BIN_DIR / "links",
        ):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                self.assertTrue(path.is_file(), f"Missing {path}")
                mode = path.stat().st_mode
                self.assertTrue(mode & stat.S_IXUSR, f"Expected owner +x on {path}")
                self.assertTrue(os.access(path, os.X_OK), f"Expected executable {path}")

    def test_static_syntax_checks_non_dsoman24_scripts(self) -> None:
        # POSIX sh scripts
        sh_scripts = [
            ALACRITTY_BIN_DIR / "theme",
            ALACRITTY_BIN_DIR / "links",
        ]
        for script in sh_scripts:
            with self.subTest(shell="sh", script=str(script.relative_to(REPO_ROOT))):
                res = subprocess.run(["/bin/sh", "-n", str(script)], capture_output=True, text=True, timeout=5.0)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

        # Bash scripts under tmux/.config/tmux/{scripts,scripts/lib,agents} (excluding dsoman24)
        bash_scripts = sorted(
            p
            for pattern in ("scripts/*.sh", "scripts/lib/*.sh", "agents/*.sh")
            for p in TMUX_DIR.glob(pattern)
            if p.is_file() and "dsoman24" not in p.parts
        )
        self.assertGreater(len(bash_scripts), 0, "Expected tracked tmux bash scripts")
        for script in bash_scripts:
            with self.subTest(shell="bash", script=str(script.relative_to(REPO_ROOT))):
                res = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True, timeout=5.0)
                self.assertEqual(res.returncode, 0, msg=res.stderr)

        # Zsh scripts (non-dsoman24 tracked files: zsh/.zshrc and top-level zsh/.config/zsh/*.zsh)
        if ZSH:
            zsh_scripts = [ZSH_DIR / ".zshrc"] + sorted(
                p
                for p in ZSH_CONFIG_DIR.glob("*.zsh")
                if p.is_file() and p.name != "local.zsh" and "dsoman24" not in p.parts
            )
            self.assertGreater(len(zsh_scripts), 1, "Expected tracked zsh scripts")
            for script in zsh_scripts:
                with self.subTest(shell="zsh", script=str(script.relative_to(REPO_ROOT))):
                    res = subprocess.run([ZSH, "-n", str(script)], capture_output=True, text=True, timeout=5.0)
                    self.assertEqual(res.returncode, 0, msg=res.stderr)


if __name__ == "__main__":
    unittest.main()
