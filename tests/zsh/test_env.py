"""Tests for zsh/.config/zsh/env.zsh (PATH deduplication, (N-/), VISUAL/EDITOR)."""

from __future__ import annotations

import unittest

from tests.common import ZSH_CONFIG_DIR
from tests.zsh.helpers import ZshHarness, requires_zsh

ENV_ZSH = ZSH_CONFIG_DIR / "env.zsh"


@requires_zsh
class TestEnvZsh(unittest.TestCase):
    def setUp(self) -> None:
        self.h = ZshHarness()
        self.addCleanup(self.h.cleanup)

    def test_prepends_existing_local_and_cargo_bin_in_order(self) -> None:
        local_bin = self.h.iso.home / ".local" / "bin"
        cargo_bin = self.h.iso.home / ".cargo" / "bin"
        local_bin.mkdir(parents=True)
        cargo_bin.mkdir(parents=True)

        proc = self.h.run(
            f'source "{ENV_ZSH}"\n'
            'print -rl -- $path\n',
            path="/usr/bin:/bin",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [str(local_bin), str(cargo_bin), "/usr/bin", "/bin"])

    def test_omits_missing_files_and_broken_symlinks_keeps_dir_symlinks(self) -> None:
        """(N-/) keeps Stow-folded dir symlinks and rejects missing paths, files, broken links."""
        # Case 1: neither exists -> omitted cleanly.
        proc = self.h.run(
            f'source "{ENV_ZSH}"\nprint -rl -- $path\n',
            path="/usr/bin:/bin",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["/usr/bin", "/bin"])

        # Case 2: .local/bin is a symlink to an existing dir (Stow folding); .cargo/bin is a broken symlink.
        real_bin = self.h.iso.root / "stowed_bin"
        real_bin.mkdir()
        (self.h.iso.home / ".local").mkdir(parents=True)
        (self.h.iso.home / ".local" / "bin").symlink_to(real_bin)
        (self.h.iso.home / ".cargo").mkdir(parents=True)
        (self.h.iso.home / ".cargo" / "bin").symlink_to(self.h.iso.root / "does_not_exist")

        proc2 = self.h.run(
            f'source "{ENV_ZSH}"\nprint -rl -- $path\n',
            path="/usr/bin:/bin",
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(
            proc2.stdout.splitlines(),
            [str(self.h.iso.home / ".local" / "bin"), "/usr/bin", "/bin"],
        )

        # Case 3: regular file at .cargo/bin is rejected by (N-/).
        (self.h.iso.home / ".cargo" / "bin").unlink()
        (self.h.iso.home / ".cargo" / "bin").write_text("not a dir\n", encoding="utf-8")
        proc3 = self.h.run(
            f'source "{ENV_ZSH}"\nprint -rl -- $path\n',
            path="/usr/bin:/bin",
        )
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(
            proc3.stdout.splitlines(),
            [str(self.h.iso.home / ".local" / "bin"), "/usr/bin", "/bin"],
        )

        # Case 4: symlink to a regular file at .cargo/bin is also rejected by (N-/).
        plain_file = self.h.iso.root / "plain_file"
        plain_file.write_text("not a dir\n", encoding="utf-8")
        (self.h.iso.home / ".cargo" / "bin").unlink()
        (self.h.iso.home / ".cargo" / "bin").symlink_to(plain_file)
        proc4 = self.h.run(
            f'source "{ENV_ZSH}"\nprint -rl -- $path\n',
            path="/usr/bin:/bin",
        )
        self.assertEqual(proc4.returncode, 0, proc4.stderr)
        self.assertEqual(
            proc4.stdout.splitlines(),
            [str(self.h.iso.home / ".local" / "bin"), "/usr/bin", "/bin"],
        )

    def test_deduplicates_and_promotes_to_front_and_is_idempotent(self) -> None:
        local_bin = self.h.iso.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        initial_path = f"/usr/bin:/bin:{local_bin}:/usr/bin"

        proc = self.h.run(
            f'source "{ENV_ZSH}"\n'
            f'source "{ENV_ZSH}"\n'
            'print -rl -- $path\n',
            path=initial_path,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [str(local_bin), "/usr/bin", "/bin"])

    def test_function_scope_and_spaced_home_with_sh_word_split(self) -> None:
        """typeset -gU path works inside a function and quoted HOME/path survive SH_WORD_SPLIT (Z8)."""
        spaced_home = self.h.iso.root / "home with spaces"
        local_bin = spaced_home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        spaced_existing = self.h.iso.root / "dir with space"
        spaced_existing.mkdir(parents=True)

        proc = self.h.run(
            'setopt SH_WORD_SPLIT\n'
            f'_load() {{ source "{ENV_ZSH}"; }}\n'
            '_load\n'
            'print -rl -- "${path[@]}"\n',
            extra_env={"HOME": str(spaced_home)},
            path=f"/usr/bin:{spaced_existing}:/bin:/usr/bin",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(),
            [str(local_bin), "/usr/bin", str(spaced_existing), "/bin"],
        )

    def test_exports_visual_and_editor_to_child_processes(self) -> None:
        proc = self.h.run(
            f'source "{ENV_ZSH}"\n'
            '/bin/sh -c \'printf "%s|%s\\n" "$VISUAL" "$EDITOR"\'\n',
            extra_env={"VISUAL": "nano", "EDITOR": "vi"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "nvim|nvim")


if __name__ == "__main__":
    unittest.main()
