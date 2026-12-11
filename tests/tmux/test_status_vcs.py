"""Unit and integration tests for status_vcs.sh and vcs_popup.py."""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.common import PYTHON, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import TmuxIsoTestCase, load_module, make_git_repo, make_jj_repo

STATUS_VCS_SH = TMUX_SCRIPTS_DIR / "status_vcs.sh"
VCS_POPUP_PY = TMUX_SCRIPTS_DIR / "vcs_popup.py"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


class TestStatusVcsGitAndFallback(TmuxIsoTestCase):
    iso_prefix = "tmux_vcs_"

    def test_git_branch_subject_and_responsive_widths(self) -> None:
        repo = make_git_repo(self.iso.root / "repo", self.iso, branch="feat/sub-branch", commits=["12345678901234567890123456"])
        (repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        (repo / "file_0.txt").write_text("modified\n", encoding="utf-8")

        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "140"], cwd=repo).stdout, "feat/sub-branch (1234567890123456789012...)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "100"], cwd=repo).stdout, "feat/sub-branch (1234567890123...)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "99"], cwd=repo).stdout, "feat/sub-branch\n")

        sub25 = "a" * 25
        repo25 = make_git_repo(self.iso.root / "repo25", self.iso, branch="main", commits=[sub25])
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/r", "140"], cwd=repo25).stdout, f"main ({sub25})\n")
        sub16 = "b" * 16
        repo16 = make_git_repo(self.iso.root / "repo16", self.iso, branch="main", commits=[sub16])
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/r", "100"], cwd=repo16).stdout, f"main ({sub16})\n")

    def test_git_subdir_walkup_detached_unborn_empty_msg_and_worktree(self) -> None:
        repo = make_git_repo(self.iso.root / "empty_msg", self.iso, branch="main", commits=[""])
        sub = repo / "a" / "b" / "c"
        sub.mkdir(parents=True)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=sub).stdout, "main ()\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "90"], cwd=sub).stdout, "main\n")

        det = make_git_repo(self.iso.root / "det", self.iso, branch="main", commits=["12345678901234567"])
        subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=str(det), env=self.iso.base_env(), check=True, capture_output=True)
        short_hash = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=str(det), env=self.iso.base_env(), text=True).strip()
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=det).stdout, f"{short_hash} (12345678901234567)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "110"], cwd=det).stdout, f"{short_hash} (1234567890123...)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "80"], cwd=det).stdout, f"{short_hash}\n")

        unborn = make_git_repo(self.iso.root / "unborn", self.iso, branch="trunk", commits=[])
        for width in ("150", "110", "80"):
            self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", width], cwd=unborn).stdout, "trunk\n")

        base = make_git_repo(self.iso.root / "wt_base", self.iso, branch="main", commits=["wt commit"])
        wt_abs = self.iso.root / "wt_abs"
        subprocess.run(["git", "worktree", "add", "-b", "wt-branch", str(wt_abs)], cwd=str(base), env=self.iso.base_env(), check=True, capture_output=True)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=wt_abs).stdout, "wt-branch (wt commit)\n")

        gitfile = wt_abs / ".git"
        abs_target = Path(gitfile.read_text(encoding="utf-8").strip().removeprefix("gitdir: "))
        gitfile.write_text(f"gitdir: {Path('..') / abs_target.relative_to(self.iso.root)}\n", encoding="utf-8")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=wt_abs).stdout, "wt-branch (wt commit)\n")

    def test_git_narrow_branch_fast_path_skips_git_fork(self) -> None:
        repo = make_git_repo(self.iso.root / "fast", self.iso, branch="fastbranch", commits=["hi"])
        self.iso.add_dispatcher("git", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        res = self.iso.run_bash(STATUS_VCS_SH, ["~/fast", "99"], cwd=repo)
        self.assertEqual((res.returncode, res.stdout, self.iso.read_calls("git")), (0, "fastbranch\n", []))

    def test_sanitization_utf8_and_style_wrapping(self) -> None:
        repo = make_git_repo(self.iso.root / "sani", self.iso, branch="fix#1", commits=["bug #42 #[fg=red]\x1b\x07ok"])
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150", "bg=#1c5466,fg=#e8eeec"], cwd=repo).stdout,
            "#[bg=#1c5466,fg=#e8eeec] fix##1 (bug ##42 ##[fg=red]ok) #[default]\n",
        )
        utf8_subj = "日本語のコミットメッセージが長すぎるので切り詰めるテスト"
        repo_u = make_git_repo(self.iso.root / "utf8", self.iso, branch="main", commits=[utf8_subj])
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=repo_u).stdout, f"main ({utf8_subj[:22]}...)\n")

    def test_non_repo_fallback_widths_and_empty_suppression(self) -> None:
        plain = self.iso.root / "plain_dir"
        plain.mkdir()
        p25, p26 = "x" * 25, "abcd" + "1234567890123456789012"
        for path_arg, width, expected in (
            ("~/very/long/project/path/name", None, "~/very/long/project/path/name\n"),
            ("~/very/long/project/path/name", "140", "~/very/long/project/path/name\n"),
            ("~/a/b", "notanumber", "~/a/b\n"),
            ("~/a/b", "-5", "~/a/b\n"),
            (p25, "100", f"{p25}\n"),
            (p26, "139", "...1234567890123456789012\n"),
            ("~/a/b/myproj", "0", "myproj\n"),
            ("~", "99", "~\n"),
            ("/", "99", "/\n"),
            ("~/a/b/myproj/", "99", "myproj\n"),
            ("///", "99", "///\n"),
            ("~/proj/#1", "150", "~/proj/##1\n"),
            ("", "150", ""),
            ("\x1b\x07\x7f", "150", ""),
        ):
            args = [path_arg] + ([width, "bg=red"] if path_arg in ("", "\x1b\x07\x7f") else ([width] if width else []))
            self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, args, cwd=plain).stdout, expected)

    def test_git_missing_binary_corrupt_gitdir_missing_head_and_no_tr_fork(self) -> None:
        repo = make_git_repo(self.iso.root / "no_git_repo", self.iso, branch="main", commits=["msg"])
        no_git_path = self.iso.make_restricted_path(exclude={"git", "jj"}, prepend_shims=False)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "150"], cwd=repo, path=no_git_path).stdout, "~/no_git_repo\n")

        self.iso.add_dispatcher("git", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "0"], cwd=repo).stdout, "main\n")
        self.assertEqual(self.iso.read_calls("git"), [])

        path_real_git = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        for name, content in (("corrupt_git_file", "not a gitdir pointer\n"), ("dangling_git_file", "gitdir: /nonexistent/path/to/git\n")):
            d = self.iso.root / name
            d.mkdir()
            (d / ".git").write_text(content, encoding="utf-8")
            r = self.iso.run_bash(STATUS_VCS_SH, [f"~/{name}", "150"], cwd=d, path=path_real_git)
            self.assertEqual((r.returncode, r.stderr, r.stdout), (0, "", f"~/{name}\n"))

        missing_head = self.iso.root / "missing_head"
        (missing_head / ".git").mkdir(parents=True)
        r_mh = self.iso.run_bash(STATUS_VCS_SH, ["~/missing_head", "150"], cwd=missing_head, path=path_real_git)
        self.assertEqual((r_mh.returncode, r_mh.stderr, r_mh.stdout), (0, "", "~/missing_head\n"))

        plain = self.iso.root / "clean_plain"
        plain.mkdir()
        self.iso.clear_calls()
        self.iso.add_dispatcher("tr", default={"stdout": "SHOULD_NOT_RUN", "rc": 1})
        path_with_tr_shim = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=True)
        (self.iso.bin_dir / "git").unlink()
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/clean/path", "150"], cwd=plain, path=path_with_tr_shim).stdout, "~/clean/path\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "150"], cwd=repo, path=path_with_tr_shim).stdout, "main (msg)\n")
        self.assertEqual(self.iso.read_calls("tr"), [])


class TestStatusVcsJj(TmuxIsoTestCase):
    iso_prefix = "tmux_vcs_jj_"

    def test_jj_shimmed_edge_cases_and_non_colocated_isolation(self) -> None:
        parent = make_git_repo(self.iso.root / "parent_git", self.iso, branch="leaked-parent", commits=["parent msg"])
        nested_jj = parent / "sub_jj"
        (nested_jj / ".jj").mkdir(parents=True)

        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\nfix #9\x1b\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout, "abcd1234 (fix ##9)\n")

        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{'d' * 26}\np{'p' * 26}\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "140"], cwd=nested_jj).stdout, f"abcd1234 ({'d' * 22}...) [p: {'p' * 22}...]\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "100"], cwd=nested_jj).stdout, f"abcd1234 ({'d' * 13}...)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "99"], cwd=nested_jj).stdout, "abcd1234\n")

        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{'d' * 25}\np{'p' * 25}\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "140"], cwd=nested_jj).stdout, f"abcd1234 ({'d' * 25}) [p: {'p' * 25}]\n")
        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{'d' * 16}\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "100"], cwd=nested_jj).stdout, f"abcd1234 ({'d' * 16})\n")

        self.iso.add_dispatcher("jj", default={"stdout": "\ndesc\npfirst\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout, "~/sub_jj\n")

        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\nwork\nSTRAY_LINE\npfirst\nANOTHER_STRAY\npsecond\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout, "abcd1234 (work) [p: first +1]\n")

        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\nmerge work\np\npsecond\npthird\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout, "abcd1234 (merge work) [p: () +2]\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "110"], cwd=nested_jj).stdout, "abcd1234 (merge work)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "90"], cwd=nested_jj).stdout, "abcd1234\n")

        # Non-colocated .jj failure never leaks parent_git
        self.iso.add_dispatcher("jj", default={"stdout": "", "rc": 1})
        res_fail = self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj)
        self.assertEqual(res_fail.stdout, "~/sub_jj\n")
        self.assertNotIn("leaked-parent", res_fail.stdout)
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj, path=no_jj_path).stdout, "~/sub_jj\n")

        # Colocated .jj + .git fallback
        colo_shim = make_git_repo(self.iso.root / "colo_shim", self.iso, branch="colo-branch", commits=["git subj"])
        (colo_shim / ".jj").mkdir()
        self.iso.add_dispatcher("jj", default={"stdout": "jj123456\njj wins\npbase\n", "rc": 0})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/colo_shim", "150"], cwd=colo_shim).stdout, "jj123456 (jj wins) [p: base]\n")
        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "jj failed\n", "rc": 1})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/colo_shim", "150"], cwd=colo_shim).stdout, "colo-branch (git subj)\n")

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_jj_real_repo_single_and_multi_parent_and_colocated_fallback(self) -> None:
        repo = make_jj_repo(self.iso.root / "real_jj", self.iso, colocate=False)
        env = self.iso.base_env()

        def jj(*args: str) -> str:
            return subprocess.run(["jj", *args], cwd=str(repo), env=env, check=True, capture_output=True, text=True).stdout.strip()

        jj("describe", "-m", "parent one line1\nparent one line2")
        p1 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", "root()", "-m", "parent two")
        p2 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", "root()", "-m", "parent three")
        p3 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")

        jj("new", p1, "-m", "child desc\nsecond line")
        jj("bookmark", "create", "my-bm", "-r", "@")
        cid1 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout, f"{cid1} (child desc) [p: parent one line1]\n")

        jj("new", p1, p2, "-m", "merge2")
        cid2 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        self.assertRegex(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout, rf"^{cid2} \(merge2\) \[p: .+ \+1\]\n$")

        jj("new", p1, p2, p3, "-m", "merge3")
        cid3 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        self.assertRegex(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout, rf"^{cid3} \(merge3\) \[p: .+ \+2\]\n$")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "100"], cwd=repo).stdout, f"{cid3} (merge3)\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "99"], cwd=repo).stdout, f"{cid3}\n")

        colo = make_jj_repo(self.iso.root / "colo", self.iso, colocate=True)
        subprocess.run(["git", "checkout", "-b", "colo-main"], cwd=str(colo), env=env, check=True, capture_output=True)
        (colo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=str(colo), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "colo git msg"], cwd=str(colo), env=env, check=True, capture_output=True)
        subprocess.run(["jj", "describe", "-m", "colo jj msg"], cwd=str(colo), env=env, check=True, capture_output=True)
        colo_cid = subprocess.check_output(["jj", "log", "--no-graph", "-r", "@", "-T", "change_id.short(8)"], cwd=str(colo), env=env, text=True).strip()
        out_jj = self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo).stdout
        self.assertTrue(out_jj.startswith(f"{colo_cid} (colo jj msg)"), out_jj)
        self.assertNotIn("colo-main", out_jj)

        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "boom\n", "rc": 1})
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo).stdout, "colo-main (colo git msg)\n")
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo, path=no_jj_path).stdout, "colo-main (colo git msg)\n")


class TestVcsPopup(TmuxIsoTestCase):
    iso_prefix = "tmux_popup_"

    @classmethod
    def setUpClass(cls) -> None:
        cls.vp = load_module("vcs_popup_mod", VCS_POPUP_PY)

    def _run_popup(self, cwd: Path, *, path: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [PYTHON, str(VCS_POPUP_PY)],
            cwd=str(cwd),
            env=self.iso.base_env({"PATH": path} if path is not None else None),
            capture_output=True,
            text=True,
            timeout=10.0,
        )

    def _wait_loader(self, loader: object, timeout: float = 2.0) -> None:
        import select

        rlist, _, _ = select.select([loader.wake_fd], [], [], timeout)  # type: ignore[attr-defined]
        if rlist:
            loader.drain_wake()  # type: ignore[attr-defined]

    def test_ansi_helpers_headers_path_truncation_and_parsers(self) -> None:
        tui = self.vp.tui
        styled = "\033[31mHello\033]8;;https://example.com\x07 World!\033[0m\x07"
        wrapped = self.vp.wrap_ansi_line(styled, 7)
        self.assertEqual([_plain(w) for w in wrapped], ["Hello W", "orld!"])
        self.assertTrue(all(w.startswith("\033[31m") and w.endswith("\033[0m") for w in wrapped))
        self.assertNotIn("https://", "".join(wrapped))
        self.assertNotIn("\x07", "".join(wrapped))

        sliced = tui.slice_ansi_line("\033[32mabcdef\033[0m", 2, 3)
        self.assertEqual(_plain(sliced), "cde")
        self.assertTrue(sliced.startswith("\033[32m") and sliced.endswith("\033[0m"))
        self.assertEqual(tui.display_width(_plain(tui.pad_ansi_line("\033[31mhi\033[0m", 6))), 6)

        plain_div = _plain(self.vp.format_divider("Status", 40))
        self.assertEqual(len(plain_div), 40)
        self.assertTrue(plain_div.startswith(" ─── Status ─") and plain_div.endswith(" "))

        self.assertEqual(self.vp._truncate_path("a/b/c/d/very_important.py", 22), ".../very_important.py")
        self.assertIn("target.py", self.vp._truncate_path("long/dir/src.py -> long/dir/target.py", 26))
        self.assertEqual(self.vp._compact_refs("HEAD -> main, origin/main, origin/HEAD"), "main")

        # Porcelain v2 (newline & NUL-delimited with MM dual staged+unstaged & rename)
        git_meta, git_changes = self.vp.vcs_lib.parse_git_porcelain_full(
            "# branch.oid 1234567890abcdef\n"
            "# branch.head feat/ui\n"
            "# branch.ab +2 -1\n"
            "1 MM N... 100644 100644 100644 a b dual.txt\n"
            "2 R. N... 100644 100644 100644 a b R100 new.txt\told.txt\n"
            "u UU N... 100644 100644 100644 100644 a b c conflict.txt\n"
            "? untracked.txt\n"
        )
        self.assertEqual(
            _plain(self.vp.format_header({"vcs": "git", "meta": git_meta, "other_vcs": "jj"}, 120)),
            " git · feat/ui · ↑2 ↓1 · 1 conflicted · 2 staged · 1 modified · 1 untracked · V: jj",
        )
        self.assertEqual([(c.section, c.path, c.old_path) for c in git_changes], [
            ("conflicted", "conflict.txt", None),
            ("staged", "dual.txt", None),
            ("staged", "new.txt", "old.txt"),
            ("unstaged", "dual.txt", None),
            ("untracked", "untracked.txt", None),
        ])

        nul_meta, nul_changes = self.vp.vcs_lib.parse_git_porcelain_full(
            "# branch.head main\x002 R. N... 100644 100644 100644 a b R100 dir/new name.txt\x00dir/old name.txt\x00? spaced file.txt\x00"
        )
        self.assertEqual(nul_meta["branch"], "main")
        self.assertEqual(nul_changes[0].path, "dir/new name.txt")
        self.assertEqual(nul_changes[0].old_path, "dir/old name.txt")
        self.assertEqual(nul_changes[1].path, "spaced file.txt")

        jj_meta, jj_changes = self.vp.vcs_lib.parse_jj_status_full([
            "Working copy changes:",
            "A new.py",
            "R dir/{a.py => b.py}",
            "Working copy  (@) : kqpwzmxy 1234abcd my-bm | (conflict) desc",
            "Warning: There are unresolved conflicts at these paths:",
            "merge.py    2-sided conflict",
        ])
        self.assertEqual(
            _plain(self.vp.format_header({"vcs": "jj", "meta": jj_meta}, 100)),
            " jj · kqpwzmxy · my-bm · conflict · 1 added · 1 renamed",
        )
        self.assertEqual([(c.path, c.old_path, c.conflict) for c in jj_changes], [
            ("merge.py", None, True),
            ("new.py", None, False),
            ("dir/b.py", "dir/a.py", False),
        ])

    def test_diff_parser_unified_split_word_diff_hscroll_and_search(self) -> None:
        diff_mod = self.vp.diff_lib
        tui = self.vp.tui
        git_raw = (
            "commit abc1234\n"
            "Author: Test <t@e>\n\n"
            "    update greeting\n\n"
            " a.py | 2 +-\n"
            " 1 file changed, 1 insertion(+), 1 deletion(-)\n\n"
            "diff --git a/a.py b/a.py\n"
            "index 111..222 100644\n"
            "--- a/a.py\n"
            "+++ b/a.py\n"
            "@@ -1,3 +1,3 @@ def greet():\n"
            " def greet():\n"
            '-    return "hello world"\n'
            '+    return "hello jj world"\n'
            "@@ -20,2 +20,2 @@ def bye():\n"
            "-    return 1\n"
            "+    return 2\n"
            "diff --git a/img.bin b/img.bin\n"
            "new file mode 100644\n"
            "Binary files /dev/null and b/img.bin differ\n"
        )
        jj_raw = (
            "Commit ID: 96209263ed1a1204b193a060aef04e4c7c223c3f\n"
            "Change ID: ulmxlzwwrylqrsymrxlptlurknpsxsyl\n"
            "Bookmarks: main\n"
            "Author   : Test <t@e> (2026-12-10 18:33:34)\n"
            "Committer: Test <t@e> (2026-12-10 18:33:34)\n\n"
            "    update greeting\n\n"
            "a.py | 2 +-\n"
            "1 file changed, 1 insertion(+), 1 deletion(-)\n"
            "diff --git a/a.py b/a.py\n"
            "index 111..222 100644\n"
            "--- a/a.py\n"
            "+++ b/a.py\n"
            "@@ -1,3 +1,3 @@ def greet():\n"
            " def greet():\n"
            '-    return "hello world"\n'
            '+    return "hello jj world"\n'
        )
        for vcs_label, raw, expect_header_tok, expect_files in (
            ("git", git_raw, "commit abc1234", 2),
            ("jj", jj_raw, "Change ID: ulmxlzww", 1),
        ):
            with self.subTest(vcs=vcs_label):
                parsed = diff_mod.parse_unified_diff(raw)
                self.assertEqual(len(parsed.files), expect_files)

                u = diff_mod.render_diff(parsed, 88, mode="unified", wrap=True, search_query="jj")
                self.assertEqual(u.effective_mode, "unified")
                self.assertEqual(len(u.file_anchors), expect_files)
                self.assertIn(expect_header_tok, "\n".join(u.plain_lines))
                self.assertTrue(any("hello jj world" in u.plain_lines[r] for r in u.match_rows))
                self.assertIn(diff_mod.EMPH_ADD, "\n".join(u.lines))
                self.assertIn(diff_mod.MATCH_STYLE, "\n".join(u.lines))
                if vcs_label == "jj":
                    self.assertIn(tui.BOLD_BLUE, "\n".join(u.lines))
                    self.assertIn(tui.MAGENTA, "\n".join(u.lines))

                u_hscroll = diff_mod.render_diff(parsed, 40, mode="unified", wrap=False, hscroll=6)
                self.assertTrue(any("world" in pl for pl in u_hscroll.plain_lines))

                s = diff_mod.render_diff(parsed, 110, mode="split")
                self.assertEqual(s.effective_mode, "split")
                self.assertIn(expect_header_tok, "\n".join(s.plain_lines))
                hunk_row = s.hunk_anchors[0]
                self.assertEqual(tui.display_width(_plain(s.lines[hunk_row + 1])), 110)
                self.assertIn("hello world", s.plain_lines[hunk_row + 2])
                self.assertIn("hello jj world", s.plain_lines[hunk_row + 2])

                # Narrow width gracefully falls back to unified
                s_narrow = diff_mod.render_diff(parsed, 60, mode="split")
                self.assertEqual(s_narrow.effective_mode, "unified")

        # Plain conflict preview highlights conflict markers
        c_parsed = diff_mod.parse_unified_diff("<<<<<<< Conflict\nleft\n=======\nright\n>>>>>>> End\n", is_plain_preview=True)
        c_rend = diff_mod.render_diff(c_parsed, 60)
        self.assertIn(tui.BOLD_YELLOW, c_rend.lines[0])

    def test_git_staged_unstaged_separation_and_untracked_dir(self) -> None:
        import os

        repo = make_git_repo(self.iso.root / "git_stage", self.iso, branch="feat/stage", commits=["init"])
        (repo / "file_0.txt").write_text("line 1\nstaged edit\n", encoding="utf-8")
        subprocess.run(["git", "add", "file_0.txt"], cwd=str(repo), env=self.iso.base_env(), check=True, capture_output=True)
        (repo / "file_0.txt").write_text("line 1\nstaged edit\nunstaged edit\n", encoding="utf-8")

        orig_env = dict(os.environ)
        try:
            os.environ.update(self.iso.base_env())
            snap = self.vp.load_vcs_data(repo)
            loader = self.vp.AsyncVcsLoader()
            try:
                st = self.vp.VcsPopupState(snap, loader, cwd=repo)
                st.render(130, 26)
                self._wait_loader(loader)
                joined = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("Staged (1)", joined)
                self.assertIn("Unstaged (1)", joined)

                # Staged row shows only staged edit; Unstaged row shows unstaged edit
                st.handle_key("j", 130, 26)
                st.render(130, 26)
                self._wait_loader(loader)
                staged_text = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("staged edit", staged_text)
                self.assertNotIn("unstaged edit", staged_text)

                st.handle_key("j", 130, 26)
                st.render(130, 26)
                self._wait_loader(loader)
                unstaged_text = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("unstaged edit", unstaged_text)
            finally:
                loader.close()
        finally:
            os.environ.clear()
            os.environ.update(orig_env)

    def test_dispatch_jj_git_unborn_and_non_repo(self) -> None:
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=[f"popup-commit-{i:02d}" for i in range(1, 20)])
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        plain_git = _plain(self._run_popup(repo, path=path_no_jj).stdout)
        self.assertIn("git · main · clean", plain_git)
        for i in range(5, 20):
            self.assertIn(f"popup-commit-{i:02d}", plain_git)
        self.assertNotIn("popup-commit-04", plain_git)

        (repo / "file_0.txt").write_text("changed\n", encoding="utf-8")
        (repo / "new_untracked.txt").write_text("new\n", encoding="utf-8")
        self.assertIn("1 modified · 1 untracked", _plain(self._run_popup(repo, path=path_no_jj).stdout))

        unborn = make_git_repo(self.iso.root / "unborn", self.iso, branch="main", commits=[])
        plain_unborn = _plain(self._run_popup(unborn, path=path_no_jj).stdout)
        self.assertIn("git · main · unborn", plain_unborn)
        self.assertIn("(no commits yet)", plain_unborn)

        plain = self.iso.root / "plain"
        plain.mkdir()
        bare = self.iso.root / "bare.git"
        subprocess.run(["git", "init", "--bare", str(bare)], env=self.iso.base_env(), check=True, capture_output=True)
        for target_dir in (plain, repo / ".git", bare):
            r_nt = self._run_popup(target_dir, path=path_no_jj)
            self.assertEqual((r_nt.returncode, r_nt.stderr), (0, ""))
            out_p = _plain(r_nt.stdout)
            self.assertIn(f"Not a jj or git repo: {target_dir}", out_p)
            self.assertNotIn("fatal:", out_p.lower())

        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "Error: There is no jj repo\n", "rc": 1})
        fall_plain = _plain(self._run_popup(repo).stdout)
        self.assertIn("git · main", fall_plain)
        self.assertNotIn("There is no jj repo", fall_plain)
        self.assertEqual(self.iso.read_calls("jj"), [])

        jj_mock_repo = self.iso.root / "jj_mock_repo"
        (jj_mock_repo / ".jj").mkdir(parents=True)
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "jj",
            rules=[
                {"contains": ["-r", "@"], "stdout": "JJ_STATUS_OUT\n", "stderr": "JJ_STDERR_CAPTURED\n", "rc": 0},
                {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0},
            ],
        )
        jj_plain = _plain(self._run_popup(jj_mock_repo).stdout)
        self.assertTrue(jj_plain.startswith(" jj"))
        for tok in ("JJ_STATUS_OUT", "JJ_STDERR_CAPTURED", "JJ_LOG_OUT"):
            self.assertIn(tok, jj_plain)
        # Verify zero `jj root` calls, snapshot `@` query runs without --ignore-working-copy, and history log uses --ignore-working-copy
        jj_calls = [c["argv"] for c in self.iso.read_calls("jj")]
        self.assertFalse(any("root" in a for a in jj_calls))
        wc_calls = [a for a in jj_calls if "-r" in a and "@" in a]
        hist_calls = [a for a in jj_calls if "--limit" in a]
        self.assertTrue(wc_calls and "--ignore-working-copy" not in wc_calls[0])
        self.assertTrue(hist_calls and all("--ignore-working-copy" in a for a in hist_calls))

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_vcs_popup_real_jj_colocated_toggle_and_conflict_preview(self) -> None:
        # 1. Non-colocated jj repo inside parent git repo -> must NOT expose colocated git toggle
        parent_git = make_git_repo(self.iso.root / "outer_git", self.iso, branch="outer", commits=["outer"])
        jj_repo = parent_git / "nested_jj"
        jj_repo.mkdir()
        env = self.iso.base_env()
        r_nc = subprocess.run(["jj", "git", "init", "--no-colocate"], cwd=str(jj_repo), env=env, capture_output=True, text=True)
        if r_nc.returncode != 0:
            subprocess.run(["jj", "git", "init"], cwd=str(jj_repo), env=env, check=True, capture_output=True)
        subprocess.run(["jj", "config", "set", "--repo", "user.name", "Test User"], cwd=str(jj_repo), env=env, check=True, capture_output=True)
        subprocess.run(["jj", "config", "set", "--repo", "user.email", "test@example.com"], cwd=str(jj_repo), env=env, check=True, capture_output=True)

        def jj(*args: str, cwd: Path = jj_repo) -> str:
            return subprocess.run(["jj", *args], cwd=str(cwd), env=env, check=True, capture_output=True, text=True).stdout.strip()

        (jj_repo / "app.py").write_text("v = 1\n", encoding="utf-8")
        jj("describe", "-m", "base jj")
        base_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", base_id, "-m", "left branch")
        (jj_repo / "app.py").write_text("v = 'left'\n", encoding="utf-8")
        left_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", base_id, "-m", "right branch")
        (jj_repo / "app.py").write_text("v = 'right'\n", encoding="utf-8")
        right_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", left_id, right_id, "-m", "merge conflict")

        jj_plain = _plain(self._run_popup(jj_repo).stdout)
        self.assertTrue(jj_plain.startswith(" jj · ") and "merge conflict" in jj_plain and " git · " not in jj_plain)

        orig_env = dict(__import__("os").environ)
        try:
            __import__("os").environ.update(env)
            snap_nested = self.vp.load_vcs_data(jj_repo)
            self.assertEqual(snap_nested.vcs, "jj")
            self.assertFalse(snap_nested.colocated)
            self.assertTrue(any(c.path == "app.py" and c.conflict for c in snap_nested.changes))
            c_diff = self.vp.vcs_lib.fetch_diff(
                snap_nested.repo_root,
                self.vp.DiffTarget(kind="file", vcs="jj", path="app.py", conflict=True),
            )
            self.assertTrue(c_diff.is_plain_preview and "<<<<<<<" in c_diff.raw)

            # 2. Colocated jj + git repo -> defaults to jj, V toggles cleanly to git and back
            colo = make_jj_repo(self.iso.root / "colo_popup", self.iso, colocate=True)
            (colo / "hello.txt").write_text("one\n", encoding="utf-8")
            jj("describe", "-m", "colo base", cwd=colo)
            jj("new", "-m", "colo edit", cwd=colo)
            (colo / "hello.txt").write_text("two\n", encoding="utf-8")

            snap_colo = self.vp.load_vcs_data(colo)
            self.assertEqual(snap_colo.vcs, "jj")
            self.assertTrue(snap_colo.colocated)
            self.assertEqual(snap_colo.other_vcs, "git")
            loader = self.vp.AsyncVcsLoader()
            try:
                st = self.vp.VcsPopupState(snap_colo, loader, cwd=colo)
                st.render(130, 24)
                self._wait_loader(loader)
                jj_view = "\n".join(_plain(ln) for ln in st.render(130, 24))
                self.assertIn("V: git", jj_view)
                self.assertIn("-one", jj_view)
                self.assertIn("+two", jj_view)

                # Toggle V -> switches to git view
                st.handle_key("V", 130, 24)
                self.assertEqual(st.snapshot.vcs, "git")
                self.assertIn("V: jj", _plain(st.render(130, 24)[0]))

                # Toggle V back -> switches back to jj
                st.handle_key("V", 130, 24)
                self.assertEqual(st.snapshot.vcs, "jj")
            finally:
                loader.close()
        finally:
            __import__("os").environ.clear()
            __import__("os").environ.update(orig_env)

        git_repo = make_git_repo(self.iso.root / "plain_git_real_jj", self.iso, branch="main", commits=["real git msg"])
        git_plain = _plain(self._run_popup(git_repo).stdout)
        self.assertTrue("git · main · clean" in git_plain and "real git msg" in git_plain and " jj · " not in git_plain)

    def test_edit_in_current_window_reuses_editor_pane_or_splits(self) -> None:
        import os
        import socket

        repo = self.iso.root / "ed_repo"
        repo.mkdir()
        target_file = repo / "sub" / "weird 'name.py"
        target_file.parent.mkdir()
        target_file.write_text("l1\nl2\nl3\nl4\nl5\n", encoding="utf-8")

        # 1. Pane selection priority: active editor > same-repo editor > other editor; deeper PID first
        panes = [
            {"pane_id": "%1", "active": True, "pid": 100, "cmd": "zsh", "width": 140, "height": 40, "path": str(repo), "is_vim": ""},
            {"pane_id": "%2", "active": False, "pid": 200, "cmd": "nvim", "width": 80, "height": 40, "path": "/other", "is_vim": ""},
            {"pane_id": "%3", "active": False, "pid": 300, "cmd": "zsh", "width": 80, "height": 40, "path": str(repo / "sub"), "is_vim": "302"},
        ]
        ps_rows = [(100, 1, "zsh"), (200, 1, "zsh"), (201, 200, "nvim"), (300, 1, "zsh"), (301, 300, "nvim"), (302, 301, "nvim")]
        best, pids = self.vp.find_editor_pane(panes, "nvim", repo_root=str(repo), ps_rows=ps_rows)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best["pane_id"], "%3")
        self.assertEqual(pids, [302, 301])

        # Active pane running editor wins over repo-matching inactive pane
        panes[1]["active"] = True
        panes[0]["active"] = False
        best2, pids2 = self.vp.find_editor_pane(panes, "nvim", repo_root=str(repo), ps_rows=ps_rows)
        assert best2 is not None
        self.assertEqual((best2["pane_id"], pids2), ("%2", [201]))

        # 2. Socket discovery locates real Unix socket and ignores plain files
        sock_dir = Path("/tmp") / f"nv_sock_{os.getpid()}"
        sock_sub = sock_dir / "nvim.testuser" / "abc"
        sock_sub.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(sock_dir, ignore_errors=True))
        fake_plain = sock_dir / "nvim.77777.0"
        fake_plain.write_text("not a socket", encoding="utf-8")
        sock_path = sock_sub / "nvim.77777.0"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            srv.bind(str(sock_path))
            found = self.vp.find_nvim_socket([77777], search_dirs=[str(sock_dir)], use_lsof=False)
            self.assertEqual(found, str(sock_path))
        finally:
            srv.close()

        # 3. Verify build_nvim_remote_expr actually opens file at exact line inside real nvim
        if shutil.which("nvim"):
            expr = self.vp.build_nvim_remote_expr(str(target_file), 4)
            r_nv = subprocess.run(
                [
                    "nvim", "--headless", "-u", "NONE", "-i", "NONE",
                    "-c", f"call {expr}",
                    "-c", 'lua vim.wait(200, function() return vim.fn.line(".") == 4 end); print("OK:" .. vim.fn.expand("%:p") .. ":" .. vim.fn.line("."))',
                    "-c", "qa!",
                ],
                env=self.iso.base_env(),
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            self.assertEqual(r_nv.returncode, 0, r_nv.stderr)
            self.assertIn(f"OK:{target_file}:4", r_nv.stdout + r_nv.stderr)

        # 4. Orchestration: reuse nvim pane via RPC -> select-pane; never new-window or split-window
        sep = "\x1f"
        srv2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        rpc_sock = sock_dir / "nvim.55555.0"
        try:
            srv2.bind(str(rpc_sock))
            list_out_nvim = (
                sep.join(["%1", "1", "100", "zsh", "140", "40", str(repo), ""]) + "\n"
                + sep.join(["%2", "0", "200", "nvim", "100", "40", str(repo), "55555"]) + "\n"
            )
            self.iso.add_dispatcher(
                "tmux",
                rules=[{"prefix": ["list-panes"], "stdout": list_out_nvim, "rc": 0}],
                default={"stdout": "", "rc": 0},
            )
            self.iso.add_dispatcher("nvim", default={"stdout": "", "rc": 0})
            self.iso.add_dispatcher("ps", default={"stdout": "100 1 zsh\n200 1 zsh\n55555 200 nvim\n", "rc": 0})

            orig_env = dict(os.environ)
            try:
                os.environ.update(
                    self.iso.base_env({"TMUX": "/tmp/fake,1,0", "TMUX_PANE": "%1", "XDG_RUNTIME_DIR": str(sock_dir), "EDITOR": "nvim"})
                )
                ok = self.vp.open_file_in_editor(str(repo), "sub/weird 'name.py", 4)
                self.assertTrue(ok)
                nv_calls = [c["argv"] for c in self.iso.read_calls("nvim")]
                self.assertEqual(len(nv_calls), 1)
                self.assertEqual(nv_calls[0][:3], ["--server", str(rpc_sock), "--remote-expr"])
                tm_calls = [c["argv"] for c in self.iso.read_calls("tmux")]
                self.assertIn(["select-pane", "-t", "%2"], tm_calls)
                self.assertFalse(any(a[0] in ("new-window", "split-window") for a in tm_calls))

                # 5. Existing vim pane -> select-pane + send-keys :e
                self.iso.clear_calls()
                list_out_vim = (
                    sep.join(["%1", "1", "100", "zsh", "140", "40", str(repo), ""]) + "\n"
                    + sep.join(["%4", "0", "400", "vim", "100", "40", str(repo), ""]) + "\n"
                )
                self.iso.add_dispatcher(
                    "tmux",
                    rules=[{"prefix": ["list-panes"], "stdout": list_out_vim, "rc": 0}],
                    default={"stdout": "", "rc": 0},
                )
                self.iso.add_dispatcher("ps", default={"stdout": "100 1 zsh\n400 1 vim\n", "rc": 0})
                self.assertTrue(self.vp.open_file_in_editor(str(repo), "sub/weird 'name.py", 4, editor="vim"))
                tm_vim = [c["argv"] for c in self.iso.read_calls("tmux")]
                self.assertIn(["select-pane", "-t", "%4"], tm_vim)
                self.assertTrue(any(a[:4] == ["send-keys", "-t", "%4", "-l"] and ":e +4 " in a[4] for a in tm_vim))
                self.assertFalse(any(a[0] in ("new-window", "split-window") for a in tm_vim))

                # 6. No editor pane -> splits in current window (-h when wide, -v when narrow/tall)
                for width_s, height_s, exp_flag in (("160", "40", "-h"), ("70", "50", "-v")):
                    self.iso.clear_calls()
                    list_out_none = sep.join(["%1", "1", "100", "zsh", width_s, height_s, str(repo), ""]) + "\n"
                    self.iso.add_dispatcher(
                        "tmux",
                        rules=[{"prefix": ["list-panes"], "stdout": list_out_none, "rc": 0}],
                        default={"stdout": "", "rc": 0},
                    )
                    self.iso.add_dispatcher("ps", default={"stdout": "100 1 zsh\n", "rc": 0})
                    self.assertTrue(self.vp.open_file_in_editor(str(repo), "sub/weird 'name.py", 4, editor="nvim"))
                    tm_split = [c["argv"] for c in self.iso.read_calls("tmux")]
                    self.assertIn(
                        ["split-window", exp_flag, "-t", "%1", "-c", str(repo), "--", "nvim", "+4", str(target_file)],
                        tm_split,
                    )
                    self.assertFalse(any(a[0] == "new-window" for a in tm_split))
            finally:
                os.environ.clear()
                os.environ.update(orig_env)
        finally:
            srv2.close()

    def test_commit_tree_parsers_age_formatting_and_graph_helpers(self) -> None:
        vcs_lib = self.vp.vcs_lib
        tui = self.vp.tui
        now = 1_800_000_000

        # 1. Relative age formatting across all units, styles, and edge values
        self.assertEqual(vcs_lib.format_relative_age(None, now=now), "")
        self.assertEqual(vcs_lib.format_relative_age(0, now=now), "")
        self.assertEqual(vcs_lib.format_relative_age(-10, now=now), "")
        age_cases = [
            (now + 10, "(just now)", "(now)", "(now)"),
            (now - 35, "(just now)", "(now)", "(now)"),
            (now - 60, "(1 minute ago)", "(1 min ago)", "(1m ago)"),
            (now - 5 * 60, "(5 minutes ago)", "(5 mins ago)", "(5m ago)"),
            (now - 3600, "(1 hour ago)", "(1 hr ago)", "(1h ago)"),
            (now - 4 * 3600, "(4 hours ago)", "(4 hrs ago)", "(4h ago)"),
            (now - 86400, "(1 day ago)", "(1 day ago)", "(1d ago)"),
            (now - 6 * 86400, "(6 days ago)", "(6 days ago)", "(6d ago)"),
            (now - 7 * 86400, "(1 week ago)", "(1 wk ago)", "(1w ago)"),
            (now - 21 * 86400, "(3 weeks ago)", "(3 wks ago)", "(3w ago)"),
            (now - 35 * 86400, "(1 month ago)", "(1 mo ago)", "(1mo ago)"),
            (now - 180 * 86400, "(6 months ago)", "(6 mos ago)", "(6mo ago)"),
            (now - 360 * 86400, "(1 year ago)", "(1 yr ago)", "(1y ago)"),
            (now - 800 * 86400, "(2 years ago)", "(2 yrs ago)", "(2y ago)"),
        ]
        for ts, exp_full, exp_short, exp_compact in age_cases:
            self.assertEqual(vcs_lib.format_relative_age(ts, now=now, style="full"), exp_full)
            self.assertEqual(vcs_lib.format_relative_age(ts, now=now, style="short"), exp_short)
            self.assertEqual(vcs_lib.format_relative_age(ts, now=now, style="compact"), exp_compact)

        # 2. Structured 2-line jj log parser preserves graph edges, elided trails, timestamps, and omits root age
        sep, sub = vcs_lib._SEP, vcs_lib._SUB_SEP
        jj_raw = (
            f"@  {sep}aaa11111{sep}111111111111{sep}1{sep}0{sep}0{sep}0{sep}0{sep}{now - 120}{sep}main{sep}tip work\n"
            f"│  {sub}\n"
            f"│ ○    {sep}bbb22222{sep}222222222222{sep}0{sep}1{sep}0{sep}0{sep}0{sep}{now - 7200}{sep}feat{sep}merge ab\n"
            f"│ ├─╮  {sub}\n"
            f"~  (elided revisions)\n"
            f"◆  {sep}zzzzzzzz{sep}000000000000{sep}0{sep}0{sep}1{sep}1{sep}1{sep}0{sep}{sep}\n"
            f"   {sub}\n"
        )
        jj_commits = vcs_lib.parse_jj_log(jj_raw)
        self.assertEqual(len(jj_commits), 3)
        self.assertEqual((jj_commits[0].graph, jj_commits[0].graph_edge, jj_commits[0].timestamp), ("@  ", "│  ", now - 120))
        self.assertEqual((jj_commits[1].graph, jj_commits[1].graph_edge, jj_commits[1].graph_trail), ("│ ○    ", "│ ├─╮  ", ("~  (elided revisions)",)))
        self.assertTrue(jj_commits[1].is_conflict)
        self.assertTrue(jj_commits[2].is_root and jj_commits[2].is_immutable and jj_commits[2].timestamp is None)

        # 3. Git 2-line log parser translates ASCII graph to Unicode curves, detects HEAD, and parses %ct
        git_raw = (
            f"*   {sep}aaaa1111{sep}aaaa111{sep}{now - 300}{sep}HEAD -> main, origin/main{sep}merge feat\n"
            f"|\\  {sub}\n"
            f"| * {sep}bbbb2222{sep}bbbb222{sep}{now - 3 * 86400}{sep}feat{sep}feat work\n"
            f"|/  {sub}\n"
        )
        git_commits = vcs_lib.parse_git_log(git_raw)
        self.assertEqual(len(git_commits), 2)
        self.assertEqual((git_commits[0].graph, git_commits[0].graph_edge, git_commits[0].is_working_copy), ("●   ", "├─╮ ", True))
        self.assertEqual((git_commits[1].graph, git_commits[1].graph_edge, git_commits[1].is_working_copy), ("│ ○ ", "├─╯ ", False))
        self.assertEqual(git_commits[1].timestamp, now - 3 * 86400)

        # 4. Downward rail preserves crossing vertical rails under horizontal bridges
        self.assertEqual(self.vp._downward_rail("├───╯  ", "│ │ ○  "), "│ │    ")
        self.assertEqual(self.vp._downward_rail("│ ├─╮  ", "│ ○    "), "│ │ │  ")
        self.assertEqual(self.vp._downward_rail("   ", "◆  "), "")

        # 5. Per-lane graph colorizer paints semantic nodes and distinct lane colors
        col_g = self.vp._colorize_graph("@  ", use_rev=False)
        self.assertIn(tui.BOLD_GREEN, col_g)
        col_branch = self.vp._colorize_graph("│ ├─╮  ", use_rev=False)
        self.assertIn(tui.CYAN, col_branch)
        self.assertIn(tui.YELLOW, col_branch)
        self.assertIn(tui.MAGENTA, col_branch)
        self.assertEqual(self.vp._colorize_graph("│ ├─╮  ", use_rev=True), "│ ├─╮  ")

        # 6. Age + ref compaction steps down cleanly without clipping age
        c_bm = vcs_lib.CommitEntry(commit_id="c1", display_id="qwxkkvom", refs="feat/auth", timestamp=now - 14 * 60)
        self.assertEqual(self.vp._fit_commit_age_and_refs(c_bm, 28, now=now), ("feat/auth", "(14 minutes ago)"))
        self.assertEqual(self.vp._fit_commit_age_and_refs(c_bm, 22, now=now), ("feat...", "(14 mins ago)"))
        self.assertEqual(self.vp._fit_commit_age_and_refs(c_bm, 18, now=now), ("feat...", "(14m ago)"))
        c_root = vcs_lib.CommitEntry(commit_id="r", display_id="zzzzzzzz", is_root=True, timestamp=0)
        self.assertEqual(self.vp._fit_commit_age_and_refs(c_root, 28, now=now), ("", ""))

        # 7. Wide sidebar ceiling raised to 54 cols (35%) while narrow fallback stays unchanged
        self.assertEqual(self.vp.compute_layout(160, 30, zoomed=False, narrow_screen="sidebar")["sidebar_w"], 54)
        self.assertTrue(self.vp.compute_layout(90, 30, zoomed=False, narrow_screen="sidebar")["is_narrow"])

    def test_branching_tree_two_line_selection_scroll_click_expand_and_filter(self) -> None:
        import os
        import time as _time

        tui = self.vp.tui
        vcs_lib = self.vp.vcs_lib
        env = self.iso.base_env()
        now = int(_time.time())

        # --- Branching git repo (always runs) ---
        gp = self.iso.root / "branch_git"
        gp.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=str(gp), env=env, check=True, capture_output=True)
        (gp / "a.txt").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "base commit"], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-b", "feat"], cwd=str(gp), env=env, check=True, capture_output=True)
        (gp / "b.txt").write_text("feat\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "feat work"], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "checkout", "main"], cwd=str(gp), env=env, check=True, capture_output=True)
        (gp / "c.txt").write_text("main\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "main work"], cwd=str(gp), env=env, check=True, capture_output=True)
        subprocess.run(["git", "merge", "--no-ff", "feat", "-m", "merge feat"], cwd=str(gp), env=env, check=True, capture_output=True)

        orig_env = dict(os.environ)
        try:
            os.environ.update(env)
            gsnap = self.vp.load_vcs_data(gp, prefer_vcs="git")
            g_ages = [5 * 60, 5 * 3600, 4 * 86400, 21 * 86400]
            gsnap.commits = [
                vcs_lib.CommitEntry(**{**c.__dict__, "timestamp": now - g_ages[i]})
                for i, c in enumerate(gsnap.commits)
            ]
            gloader = self.vp.AsyncVcsLoader()
            try:
                gst = self.vp.VcsPopupState(gsnap, gloader, cwd=gp)
                gframe = gst.render(150, 22)
                gplain = "\n".join(_plain(ln) for ln in gframe)
                self.assertIn("├─╮", gplain)
                self.assertIn("├─╯", gplain)
                self.assertIn("(5 minutes ago)", gplain)
                self.assertIn("(5 hours ago)", gplain)
                self.assertIn("(4 days ago)", gplain)
                self.assertIn("(3 weeks ago)", gplain)
                # Non-selected commit age renders in crisp non-dim YELLOW
                self.assertTrue(any(tui.YELLOW in ln and "(5 hours ago)" in _plain(ln) for ln in gframe))

                # Selected top commit highlights BOTH Line 1 (●) and Line 2 (merge feat) in REVERSE
                rev_lines = [_plain(ln[:52]) for ln in gframe[3:-1] if tui.REVERSE in ln[:60]]
                self.assertEqual(len(rev_lines), 2)
                self.assertIn("●", rev_lines[0])
                self.assertIn("merge feat", rev_lines[1])

                # One `j` press jumps directly to commit 2 (skipping Line 2 of commit 1)
                gst.handle_key("j", 150, 22)
                self.assertEqual(gst.selected_row_id, f"commit:{gsnap.commits[1].commit_id}")
                gframe2 = gst.render(150, 22)
                rev2 = [_plain(ln[:52]) for ln in gframe2[3:-1] if tui.REVERSE in ln[:60]]
                self.assertEqual(len(rev2), 2)
                self.assertIn("main work", rev2[1])

                # Expanding commit 2 keeps vertical │ │ rails on its expanded file row
                gst.handle_key("\r", 150, 22)
                gframe_exp = gst.render(150, 22)
                deadline = _time.monotonic() + 3.0
                while _time.monotonic() < deadline and any("Loading files..." in _plain(ln) for ln in gframe_exp):
                    self._wait_loader(gloader, timeout=0.5)
                    gframe_exp = gst.render(150, 22)
                self.assertTrue(any("│ │   A c.txt" in _plain(ln) for ln in gframe_exp))

                # Clicking Line 2 (commit_sub) of commit 3 selects commit 3, and second click expands it
                rows_g = gst._rebuild_rows()
                c3_sub_idx = next(i for i, r in enumerate(rows_g) if r.kind == "commit_sub" and r.commit and r.commit.subject == "feat work")
                body_start_1 = 4  # header(2) + pane_bar(1) + 1-based
                gst.handle_mouse(0, 10, body_start_1 + (c3_sub_idx - gst.sidebar_scroll), "M", 150, 22)
                self.assertEqual(gst.selected_row_id, f"commit:{gsnap.commits[2].commit_id}")
                gst.handle_mouse(0, 10, body_start_1 + (c3_sub_idx - gst.sidebar_scroll), "M", 150, 22)
                self.assertIn(gsnap.commits[2].commit_id, gst.expanded_commits)

                # Short viewport scroll keeps Line 2 of the bottom-most selected commit visible
                gst.expanded_commits.clear()
                gst.handle_key("G", 150, 11)
                short_frame = gst.render(150, 11)
                short_rev = [_plain(ln[:52]) for ln in short_frame[3:-1] if tui.REVERSE in ln[:60]]
                self.assertEqual(len(short_rev), 2)
                self.assertIn("base commit", short_rev[1])
            finally:
                gloader.close()

            # --- Branching jj repo (curved graph, crossing rails, root suppression, `/` filter) ---
            if shutil.which("jj"):
                jp = self.iso.root / "branch_jj"
                jp.mkdir()
                r_nc = subprocess.run(["jj", "git", "init", "--no-colocate"], cwd=str(jp), env=env, capture_output=True, text=True)
                if r_nc.returncode != 0:
                    subprocess.run(["jj", "git", "init"], cwd=str(jp), env=env, check=True, capture_output=True)
                subprocess.run(["jj", "config", "set", "--repo", "user.name", "Test"], cwd=str(jp), env=env, check=True, capture_output=True)
                subprocess.run(["jj", "config", "set", "--repo", "user.email", "t@e"], cwd=str(jp), env=env, check=True, capture_output=True)

                def jj(*args: str) -> str:
                    return subprocess.run(["jj", *args], cwd=str(jp), env=env, check=True, capture_output=True, text=True).stdout.strip()

                (jp / "a.txt").write_text("1\n", encoding="utf-8")
                jj("describe", "-m", "base commit")
                base_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
                jj("new", "-m", "branch A step 1")
                (jp / "a.txt").write_text("2\n", encoding="utf-8")
                a1_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
                jj("new", base_id, "-m", "branch B work")
                (jp / "b.txt").write_text("b\n", encoding="utf-8")
                b1_id = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
                jj("new", a1_id, b1_id, "-m", "merge A and B")
                jj("new", base_id, "-m", "branch C side")
                (jp / "c.txt").write_text("c\n", encoding="utf-8")

                jsnap = self.vp.load_vcs_data(jp, prefer_vcs="jj")
                j_ages = [2 * 60, 14 * 60, 2 * 3600, 2 * 86400, 14 * 86400]
                jsnap.commits = [
                    vcs_lib.CommitEntry(**{**c.__dict__, "timestamp": None if c.is_root else (now - j_ages[min(i, len(j_ages) - 1)])})
                    for i, c in enumerate(jsnap.commits)
                ]
                jloader = self.vp.AsyncVcsLoader()
                try:
                    jst = self.vp.VcsPopupState(jsnap, jloader, cwd=jp)
                    jrows = jst._rebuild_rows()
                    b_idx = next(i for i, r in enumerate(jrows) if r.kind == "commit" and r.commit and r.commit.subject == "branch B work")
                    jst._select_row_by_index(jrows, b_idx)
                    jst._toggle_commit_expand(jrows[b_idx].commit)
                    jframe = jst.render(150, 28)
                    j_deadline = _time.monotonic() + 3.0
                    while _time.monotonic() < j_deadline and any("Loading files..." in _plain(ln) for ln in jframe):
                        self._wait_loader(jloader, timeout=0.5)
                        jframe = jst.render(150, 28)
                    jplain = "\n".join(_plain(ln) for ln in jframe)
                    self.assertIn("│ ├─╮", jplain)
                    self.assertIn("├───╯", jplain)
                    self.assertIn("├─╯", jplain)
                    self.assertIn("(2 minutes ago)", jplain)
                    self.assertIn("(14 minutes ago)", jplain)
                    self.assertIn("(2 hours ago)", jplain)
                    self.assertIn("(2 days ago)", jplain)
                    self.assertIn("(2 weeks ago)", jplain)
                    # Crossing vertical rail preserved for expanded file under ├───╯
                    self.assertTrue(any("│ │      A b.txt" in _plain(ln) for ln in jframe))
                    # root() omits age indicator cleanly
                    root_line = next(_plain(ln[:54]) for ln in jframe if "zzzzzzzz" in _plain(ln))
                    self.assertNotIn("ago)", root_line)
                    self.assertIn("root()", jplain)

                    # Active `/` filter removes dangling multi-lane connectors cleanly
                    jst.sidebar_filter = "branch B"
                    flt_frame = jst.render(150, 28)
                    flt_sb = "\n".join(_plain(ln[:54]) for ln in flt_frame[3:-1])
                    self.assertIn("branch B work", flt_sb)
                    self.assertNotIn("├───╯", flt_sb)
                    self.assertNotIn("│ ├─╮", flt_sb)
                finally:
                    jloader.close()
        finally:
            os.environ.clear()
            os.environ.update(orig_env)

    def test_fast_detection_streaming_two_phase_sync_revset_timeouts_and_instant_close(self) -> None:
        import os
        import threading
        import time as _time

        vcs_lib = self.vp.vcs_lib
        tui = self.vp.tui

        # 1. Zero-subprocess detect_repos across jj, colocated, plain git, worktree, metadata subdirs, and bare repo
        self.iso.add_dispatcher("jj", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        self.iso.add_dispatcher("git", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        orig_env = dict(os.environ)
        try:
            os.environ.clear()
            os.environ.update(self.iso.base_env({"GIT_DIR": None, "GIT_WORK_TREE": None}))

            jj_only = self.iso.root / "fast_jj"
            (jj_only / ".jj").mkdir(parents=True)
            (jj_only / "sub" / "deep").mkdir(parents=True)
            self.assertEqual(vcs_lib.detect_repos(jj_only / "sub" / "deep")[:2], (str(jj_only), None))

            colo = self.iso.root / "fast_colo"
            (colo / ".jj").mkdir(parents=True)
            (colo / ".git").mkdir(parents=True)
            self.assertEqual(vcs_lib.detect_repos(colo)[:2], (str(colo), str(colo)))

            git_wt = self.iso.root / "fast_wt"
            git_wt.mkdir()
            (git_wt / ".git").write_text("gitdir: /tmp/somewhere\n", encoding="utf-8")
            self.assertEqual(vcs_lib.detect_repos(git_wt)[:2], (None, str(git_wt)))

            # Nested non-colocated jj inside outer git must NOT leak outer git
            nested = colo / "inner_jj"
            (nested / ".jj").mkdir(parents=True)
            self.assertEqual(vcs_lib.detect_repos(nested)[:2], (str(nested), None))

            # Inside .git / .jj metadata dirs and bare repos -> (None, None)
            self.assertEqual(vcs_lib.detect_repos(colo / ".git")[:2], (None, None))
            self.assertEqual(vcs_lib.detect_repos(jj_only / ".jj")[:2], (None, None))
            bare = self.iso.root / "fast_bare.git"
            for sub in ("objects", "refs"):
                (bare / sub).mkdir(parents=True)
            (bare / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            self.assertEqual(vcs_lib.detect_repos(bare)[:2], (None, None))

            self.assertEqual(self.iso.read_calls("jj"), [])
            self.assertEqual(self.iso.read_calls("git"), [])

            # 2. Batched read_popup_options + revset forwarding to jj log
            self.iso.add_dispatcher(
                "tmux",
                rules=[{"prefix": ["display-message"], "stdout": "split\x1fancestors(@, 8)\n", "rc": 0}],
            )
            os.environ["TMUX"] = "/tmp/fake,1,0"
            self.assertEqual(self.vp.read_popup_options(), ("split", "ancestors(@, 8)"))
            self.assertEqual(len(self.iso.read_calls("tmux")), 1)

            self.iso.clear_calls()
            self.iso.add_dispatcher("jj", default={"stdout": "", "rc": 0})
            vcs_lib.load_jj_log(str(jj_only), commit_limit=10, revset="ancestors(@, 8)")
            jj_argv = self.iso.read_calls("jj")[0]["argv"]
            self.assertIn("-r", jj_argv)
            self.assertEqual(jj_argv[jj_argv.index("-r") + 1], "ancestors(@, 8)")
            self.assertEqual(jj_argv[jj_argv.index("--limit") + 1], "11")

            # 3. Progressive two-phase streaming: instant Frame 1 -> WC streams -> Log streams -> Phase-2 snapshot reconciles
            g_wc_fast = threading.Event()
            g_log = threading.Event()
            g_wc_sync = threading.Event()
            now_ts = int(_time.time())

            wc_file1 = vcs_lib.FileChange(path="a.py", status="M", section="changes")
            wc_file2 = vcs_lib.FileChange(path="b.py", status="A", section="changes")
            meta_p1 = {
                "change_id": "aaa11111", "commit_id": "oldcommit111", "bookmarks": "main",
                "subject": "wip", "timestamp": now_ts - 60,
                "added": 0, "modified": 1, "deleted": 0, "renamed": 0, "copied": 0,
                "conflict": False, "empty": False, "clean": False,
            }
            meta_p2 = {**meta_p1, "commit_id": "newcommit222", "added": 1}

            def fake_jj_wc(_root: str, *, snapshot_wc: bool = False):
                if not snapshot_wc:
                    g_wc_fast.wait(timeout=3.0)
                    return meta_p1, [wc_file1], [], ""
                g_wc_sync.wait(timeout=3.0)
                return meta_p2, [wc_file1, wc_file2], [], ""

            def fake_jj_log(_root: str, *, commit_limit: int = 15, revset: str = ""):
                g_log.wait(timeout=3.0)
                c1 = vcs_lib.CommitEntry(
                    commit_id="oldcommit111", display_id="aaa11111", graph="@  ", graph_edge="│  ",
                    refs="main", subject="wip", timestamp=now_ts - 60, is_working_copy=True,
                )
                c2 = vcs_lib.CommitEntry(
                    commit_id="base00000000", display_id="bbb22222", graph="○  ", graph_edge="│  ",
                    subject="base", timestamp=now_ts - 3600,
                )
                return [c1, c2], False, [], ""

            diff_calls: list[str] = []

            def fake_diff(_root: str, target, **_kw):
                diff_calls.append(f"{target.kind}:{target.commit_id}:{target.path}")
                return vcs_lib.DiffPayload(raw="diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n")

            init_snap = vcs_lib.make_initial_snapshot(jj_only)
            self.assertTrue(init_snap.wc_loading and init_snap.commits_loading and init_snap.syncing_wc)
            loader = self.vp.AsyncVcsLoader(
                diff_fetcher=fake_diff,
                jj_wc_fetcher=fake_jj_wc,
                jj_log_fetcher=fake_jj_log,
            )
            try:
                st = self.vp.VcsPopupState(init_snap, loader, cwd=jj_only, auto_load=True)
                # Frame 1 paints immediately with loading placeholders
                f1 = "\n".join(_plain(ln) for ln in st.render(130, 24))
                self.assertIn("loading...", f1)
                self.assertIn("Loading changes...", f1)
                self.assertIn("Loading history...", f1)

                # Phase 1a: WC returns while log and Phase-2 snapshot are still running
                g_wc_fast.set()
                deadline = _time.monotonic() + 2.0
                while _time.monotonic() < deadline and st.snapshot.wc_loading:
                    self._wait_loader(loader, timeout=0.2)
                    st.render(130, 24)
                f2 = "\n".join(_plain(ln) for ln in st.render(130, 24))
                self.assertIn("a.py", f2)
                self.assertIn("Loading history...", f2)
                self.assertIn("syncing...", f2)

                # Phase 1b: Log returns while Phase-2 snapshot is still running
                g_log.set()
                deadline = _time.monotonic() + 2.0
                while _time.monotonic() < deadline and st.snapshot.commits_loading:
                    self._wait_loader(loader, timeout=0.2)
                    st.render(130, 24)
                f3 = "\n".join(_plain(ln) for ln in st.render(130, 24))
                self.assertIn("aaa11111", f3)
                self.assertIn("syncing...", f3)
                self.assertEqual(st.snapshot.commits[0].commit_id, "oldcommit111")

                # Phase 2: Background snapshot finishes with new file b.py -> updates WC & patches @ commit in place
                g_wc_sync.set()
                deadline = _time.monotonic() + 2.0
                while _time.monotonic() < deadline and st.snapshot.syncing_wc:
                    self._wait_loader(loader, timeout=0.2)
                    st.render(130, 24)
                f4 = "\n".join(_plain(ln) for ln in st.render(130, 24))
                self.assertNotIn("syncing...", f4)
                self.assertIn("b.py", f4)
                self.assertEqual(st.snapshot.commits[0].commit_id, "newcommit222")
            finally:
                loader.close()

            # 4. Timeout notice surfaces cleanly instead of silent "(no commits yet)"
            to_snap = vcs_lib.RepoSnapshot(
                vcs="jj", cwd=str(jj_only), repo_root=str(jj_only), available_vcs=("jj",),
                meta={"change_id": "aaa11111", "clean": True}, changes=[], commits=[],
                commits_error="Timed out loading jj history (press r to retry)",
            )
            to_loader = self.vp.AsyncVcsLoader()
            try:
                to_st = self.vp.VcsPopupState(to_snap, to_loader, cwd=jj_only)
                to_txt = "\n".join(_plain(ln) for ln in to_st.render(130, 20))
                self.assertIn("Timed out loading jj history", to_txt)
                self.assertNotIn("(no commits yet)", to_txt)
            finally:
                to_loader.close()

            # 5. Instant close (<0.2s) cancels killable read-only procs immediately and spares non-killable snapshots
            close_loader = self.vp.AsyncVcsLoader()
            ro_done = threading.Event()
            ro_rc: list[int] = []
            snap_proc_holder: list[object] = []
            snap_started = threading.Event()

            def _run_slow_ro() -> None:
                rc, _ = tui.run_cmd(
                    [PYTHON, "-c", "import time; time.sleep(30)"],
                    registry=close_loader._procs,
                    killable=True,
                    timeout=35.0,
                )
                ro_rc.append(rc)
                ro_done.set()

            def _run_slow_snap() -> None:
                p = subprocess.Popen(
                    [PYTHON, "-c", "import time; time.sleep(30)"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                snap_proc_holder.append(p)
                close_loader._procs.register(p, killable=False)
                snap_started.set()

            t_ro = threading.Thread(target=_run_slow_ro, daemon=True)
            t_sn = threading.Thread(target=_run_slow_snap, daemon=True)
            t_ro.start()
            t_sn.start()
            self.assertTrue(snap_started.wait(timeout=2.0))
            # Wait briefly for read-only subprocess to register
            deadline = _time.monotonic() + 2.0
            while _time.monotonic() < deadline and len(close_loader._procs._procs) < 2:
                _time.sleep(0.01)

            t0 = _time.monotonic()
            close_loader.close()
            elapsed = _time.monotonic() - t0
            self.assertLess(elapsed, 0.25, f"close() took too long: {elapsed:.3f}s")
            self.assertTrue(ro_done.wait(timeout=1.5), "Read-only child was not terminated on close()")
            self.assertNotEqual(ro_rc[0], 0)
            snap_p = snap_proc_holder[0]
            try:
                self.assertIsNone(snap_p.poll(), "Non-killable snapshot proc should not be killed on close()")  # type: ignore[attr-defined]
            finally:
                snap_p.terminate()  # type: ignore[attr-defined]
                snap_p.wait(timeout=2.0)  # type: ignore[attr-defined]
                for strm in (snap_p.stdout, snap_p.stderr):  # type: ignore[attr-defined]
                    if strm is not None:
                        strm.close()
        finally:
            os.environ.clear()
            os.environ.update(orig_env)


class _VcsPopupProviderTestsMixin:
    """Parameterized end-to-end VCS popup scenarios shared across real `git` and `jj` repos."""

    vcs_provider: str = ""
    iso: object
    vp: object

    @classmethod
    def setUpClass(cls) -> None:
        cls.vp = load_module("vcs_popup_mod", VCS_POPUP_PY)

    def _with_isolated_env(self) -> tuple[dict[str, str], dict[str, str]]:
        import os

        orig = dict(os.environ)
        env = self.iso.base_env()  # type: ignore[attr-defined]
        os.environ.clear()
        os.environ.update(env)
        return orig, env

    def _restore_env(self, orig: dict[str, str]) -> None:
        import os

        os.environ.clear()
        os.environ.update(orig)

    def _wait_loader(self, loader: object, timeout: float = 2.0) -> None:
        import select

        rlist, _, _ = select.select([loader.wake_fd], [], [], timeout)  # type: ignore[attr-defined]
        if rlist:
            loader.drain_wake()  # type: ignore[attr-defined]

    def _render_loaded(self, st: object, loader: object, width: int = 130, height: int = 26) -> list[str]:
        import time

        deadline = time.monotonic() + 3.0
        frame = st.render(width, height)  # type: ignore[attr-defined]
        while time.monotonic() < deadline and any(
            tok in _plain(ln)
            for ln in frame
            for tok in ("Loading diff...", "Loading files...", "Loading changes...", "Loading history...", "Loading more...")
        ):
            self._wait_loader(loader, timeout=max(0.05, deadline - time.monotonic()))
            frame = st.render(width, height)  # type: ignore[attr-defined]
        return frame

    def _init_provider_repo(
        self,
        name: str,
        commits: list[tuple[dict[str, str], str]],
    ) -> Path:
        """Create a real clean repo for `self.vcs_provider` with the given commits."""
        dest = self.iso.root / f"{self.vcs_provider}_{name}"  # type: ignore[attr-defined]
        dest.mkdir(parents=True, exist_ok=True)
        env = self.iso.base_env()  # type: ignore[attr-defined]

        if self.vcs_provider == "git":
            subprocess.run(["git", "init", "-b", "main"], cwd=str(dest), env=env, check=True, capture_output=True)
            for files, msg in commits:
                for rel, content in files.items():
                    p = dest / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")
                    subprocess.run(["git", "add", rel], cwd=str(dest), env=env, check=True, capture_output=True)
                subprocess.run(["git", "commit", "-m", msg], cwd=str(dest), env=env, check=True, capture_output=True)
            return dest

        if self.vcs_provider == "jj":
            r_nc = subprocess.run(["jj", "git", "init", "--no-colocate"], cwd=str(dest), env=env, capture_output=True, text=True)
            if r_nc.returncode != 0:
                subprocess.run(["jj", "git", "init"], cwd=str(dest), env=env, check=True, capture_output=True)
            subprocess.run(["jj", "config", "set", "--repo", "user.name", "Test User"], cwd=str(dest), env=env, check=True, capture_output=True)
            subprocess.run(["jj", "config", "set", "--repo", "user.email", "test@example.com"], cwd=str(dest), env=env, check=True, capture_output=True)
            for files, msg in commits:
                for rel, content in files.items():
                    p = dest / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")
                subprocess.run(["jj", "commit", "-m", msg], cwd=str(dest), env=env, check=True, capture_output=True)
            return dest

        raise AssertionError(f"Unknown vcs_provider: {self.vcs_provider}")

    def _run_popup_non_tty(self, cwd: Path) -> subprocess.CompletedProcess[str]:
        path = None
        if self.vcs_provider == "git":
            path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})  # type: ignore[attr-defined]
        return subprocess.run(
            [PYTHON, str(VCS_POPUP_PY)],
            cwd=str(cwd),
            env=self.iso.base_env({"PATH": path} if path is not None else None),  # type: ignore[attr-defined]
            capture_output=True,
            text=True,
            timeout=10.0,
        )

    def test_clean_workspace_wide_and_narrow_commit_show_unified_split_expand_and_yank(self) -> None:
        repo = self._init_provider_repo(
            "clean",
            [
                ({"alpha.py": "def alpha():\n    return 1\n"}, "first change"),
                ({"beta.py": "def beta():\n    return 'hello world'\n"}, "second change"),
            ],
        )
        orig, _ = self._with_isolated_env()
        try:
            snap = self.vp.load_vcs_data(repo)  # type: ignore[attr-defined]
            self.assertEqual(snap.vcs, self.vcs_provider)  # type: ignore[attr-defined]
            self.assertEqual(snap.changes, [])  # type: ignore[attr-defined]

            copied: list[str] = []
            loader = self.vp.AsyncVcsLoader()  # type: ignore[attr-defined]
            try:
                st = self.vp.VcsPopupState(  # type: ignore[attr-defined]
                    snap,
                    loader,
                    cwd=repo,
                    yank_fn=lambda txt: (copied.append(txt) or True, f"Copied: {txt}"),
                )
                # Clean workspace starts directly on the top commit (NOT All changes)
                self.assertTrue(st.selected_row_id.startswith("commit:"))  # type: ignore[attr-defined]
                frame_u = self._render_loaded(st, loader, 130, 26)
                plain_u = "\n".join(_plain(ln) for ln in frame_u)
                self.assertIn("(working copy clean)", plain_u)  # type: ignore[attr-defined]
                self.assertNotIn("All changes", plain_u)  # type: ignore[attr-defined]
                if self.vcs_provider == "jj":
                    self.assertIn("Change ID:", plain_u)  # type: ignore[attr-defined]
                    self.assertIn("Commit ID:", plain_u)  # type: ignore[attr-defined]
                else:
                    self.assertIn("commit ", plain_u)  # type: ignore[attr-defined]

                # Split mode on clean top commit must also render cleanly without error
                st.handle_key("s", 130, 26)
                frame_s = self._render_loaded(st, loader, 130, 26)
                self.assertEqual(len(frame_s), 26)  # type: ignore[attr-defined]
                st.handle_key("s", 130, 26)  # back to unified

                # In jj, top commit is empty @ so move down to @- ("second change"); in git, HEAD is "second change"
                if self.vcs_provider == "jj":
                    st.handle_key("j", 130, 26)
                commit_frame = self._render_loaded(st, loader, 130, 26)
                commit_plain = "\n".join(_plain(ln) for ln in commit_frame)
                self.assertIn("second change", commit_plain)  # type: ignore[attr-defined]
                self.assertIn("beta.py", commit_plain)  # type: ignore[attr-defined]
                self.assertIn("hello world", commit_plain)  # type: ignore[attr-defined]

                # Render non-empty commit in zoomed side-by-side split view
                st.handle_key("s", 130, 26)
                st.handle_key("z", 130, 26)
                zoom_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertIn("ZOOM", zoom_plain)  # type: ignore[attr-defined]
                self.assertIn("split", zoom_plain)  # type: ignore[attr-defined]
                self.assertIn("hello world", zoom_plain)  # type: ignore[attr-defined]
                st.handle_key("\x1b", 130, 26)  # unzoom
                st.handle_key("s", 130, 26)  # unified

                # Yank commit ID / jj change ID
                st.handle_key("y", 130, 26)
                self.assertTrue(copied and len(copied[-1]) >= 7)  # type: ignore[attr-defined]

                # Inline expand commit via Enter -> child file appears -> select child file -> diff shows beta.py
                st.handle_key("\r", 130, 26)
                exp_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertIn("beta.py", exp_plain)  # type: ignore[attr-defined]
                st.handle_key("j", 130, 26)
                self.assertTrue(st.selected_row_id.startswith("cf:"))  # type: ignore[attr-defined]
                cf_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertIn("def beta():", cf_plain)  # type: ignore[attr-defined]

                # Yank file path on expanded commit file
                st.handle_key("y", 130, 26)
                self.assertEqual(copied[-1], "beta.py")  # type: ignore[attr-defined]

                # Collapse commit back via Enter
                st.handle_key("k", 130, 26)
                st.handle_key("\r", 130, 26)
                self.assertEqual(st.expanded_commits, set())  # type: ignore[attr-defined]

                # Narrow-terminal (<100 cols) drill-down flow
                narrow_sb = st.render(80, 20)
                self.assertIn("Files & Commits", _plain(narrow_sb[2]))  # type: ignore[attr-defined]
                st.handle_key("l", 80, 20)
                self.assertEqual(st.narrow_screen, "diff")  # type: ignore[attr-defined]
                narrow_df = self._render_loaded(st, loader, 80, 20)
                self.assertNotIn("Files & Commits", _plain(narrow_df[2]))  # type: ignore[attr-defined]
                st.handle_key("\x1b", 80, 20)
                self.assertEqual(st.narrow_screen, "sidebar")  # type: ignore[attr-defined]
            finally:
                loader.close()
        finally:
            self._restore_env(orig)

        # Non-TTY stdout fallback works cleanly on clean workspace
        r_nt = self._run_popup_non_tty(repo)
        self.assertEqual((r_nt.returncode, r_nt.stderr), (0, ""))  # type: ignore[attr-defined]
        out_p = _plain(r_nt.stdout)
        self.assertIn(f" {self.vcs_provider} · ", out_p)  # type: ignore[attr-defined]
        self.assertIn("clean", out_p)  # type: ignore[attr-defined]
        self.assertIn("second change", out_p)  # type: ignore[attr-defined]

    def test_dirty_workspace_diffs_navigation_search_filter_context_edit_and_mouse(self) -> None:
        base_lines = [f"line_{i:02d} = {i}" for i in range(1, 26)]
        repo = self._init_provider_repo(
            "dirty",
            [
                (
                    {
                        "multi.py": "\n".join(base_lines) + "\n",
                        "to_delete.txt": "bye bye\n",
                        "rename_src.txt": "staying content\nline two\nline three\n",
                    },
                    "base files",
                ),
            ],
        )
        # Apply multi-hunk edit, add, delete, rename, and binary file
        edited_lines = list(base_lines)
        edited_lines[1] = "line_02 = 'HUNK_ONE_MARKER'"
        edited_lines[21] = "line_22 = 'HUNK_TWO_MARKER'"
        (repo / "multi.py").write_text("\n".join(edited_lines) + "\n", encoding="utf-8")
        (repo / "added_new.py").write_text("added_val = 42\n", encoding="utf-8")
        (repo / "to_delete.txt").unlink()
        (repo / "rename_src.txt").rename(repo / "rename_dst.txt")
        (repo / "raw.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")

        if self.vcs_provider == "git":
            # Stage the rename so git porcelain detects R cleanly (leaving other edits unstaged/untracked)
            subprocess.run(
                ["git", "add", "rename_src.txt", "rename_dst.txt"],
                cwd=str(repo),
                env=self.iso.base_env(),  # type: ignore[attr-defined]
                check=True,
                capture_output=True,
            )

        orig, _ = self._with_isolated_env()
        try:
            snap = self.vp.load_vcs_data(repo)  # type: ignore[attr-defined]
            self.assertEqual(snap.vcs, self.vcs_provider)  # type: ignore[attr-defined]
            self.assertGreaterEqual(len(snap.changes), 5)  # type: ignore[attr-defined]

            copied: list[str] = []
            loader = self.vp.AsyncVcsLoader()  # type: ignore[attr-defined]
            try:
                st = self.vp.VcsPopupState(  # type: ignore[attr-defined]
                    snap,
                    loader,
                    cwd=repo,
                    yank_fn=lambda txt: (copied.append(txt) or True, f"Copied: {txt}"),
                )
                # Dirty repo starts on All changes
                self.assertEqual(st.selected_row_id, "wc:all")  # type: ignore[attr-defined]
                all_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertIn("All changes", all_plain)  # type: ignore[attr-defined]

                # File jump (`}` / `{`) and hunk jump (`]` / `[`) move diff_scroll
                self.assertEqual(st.diff_scroll, 0)  # type: ignore[attr-defined]
                st.handle_key("}", 130, 26)
                self.assertGreater(st.diff_scroll, 0)  # type: ignore[attr-defined]
                st.handle_key("{", 130, 26)
                st.handle_key("]", 130, 26)
                hunk1_scroll = st.diff_scroll
                st.handle_key("]", 130, 26)
                self.assertNotEqual(st.diff_scroll, hunk1_scroll)  # type: ignore[attr-defined]

                # Helper to jump sidebar directly onto a specific working-copy file
                def select_file(name: str) -> str:
                    st.focus = "sidebar"
                    rows = st._rebuild_rows()
                    idx = next(i for i, r in enumerate(rows) if r.kind == "file" and r.change and r.change.path == name)
                    st._select_row_by_index(rows, idx)
                    return "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))

                # Multi-hunk file: verify context growth (+ fetches more context lines!) and 0 reset
                multi_ctx3 = select_file("multi.py")
                self.assertIn("HUNK_ONE_MARKER", multi_ctx3)  # type: ignore[attr-defined]
                lines_ctx3 = len(st._last_rendered_diff.lines)
                st.handle_key("+", 130, 26)
                self.assertEqual(st.context_lines, 6)  # type: ignore[attr-defined]
                self._render_loaded(st, loader, 130, 26)
                self.assertGreater(len(st._last_rendered_diff.lines), lines_ctx3)  # type: ignore[attr-defined]
                st.handle_key("0", 130, 26)
                self.assertEqual(st.context_lines, 3)  # type: ignore[attr-defined]

                # Diff focus: search `/`, jump match `n`/`N`, toggle wrap `w` + horizontal scroll `L`/`H`, split `s`
                st.handle_key("\t", 130, 26)
                self.assertEqual(st.focus, "diff")  # type: ignore[attr-defined]
                st.handle_key("/", 130, 26)
                for ch in "HUNK_TWO":
                    st.handle_key(ch, 130, 26)
                st.handle_key("\r", 130, 26)
                self.assertEqual(st.diff_search, "HUNK_TWO")  # type: ignore[attr-defined]
                self.assertGreaterEqual(st.active_match_idx, 0)  # type: ignore[attr-defined]
                st.handle_key("n", 130, 26)
                st.handle_key("N", 130, 26)
                st.handle_key("\x1b", 130, 26)
                self.assertEqual(st.diff_search, "")  # type: ignore[attr-defined]

                st.handle_key("w", 130, 26)
                self.assertFalse(st.wrap_diff)  # type: ignore[attr-defined]
                st.handle_key("L", 130, 26)
                self.assertGreater(st.hscroll, 0)  # type: ignore[attr-defined]
                st.handle_key("H", 130, 26)
                self.assertEqual(st.hscroll, 0)  # type: ignore[attr-defined]
                st.handle_key("s", 130, 26)
                self.assertEqual(st.diff_mode, "split")  # type: ignore[attr-defined]
                self._render_loaded(st, loader, 130, 26)
                st.handle_key("s", 130, 26)

                # Yank & edit on existing modified file
                st.handle_key("y", 130, 26)
                self.assertEqual(copied[-1], "multi.py")  # type: ignore[attr-defined]
                st.handle_key("e", 130, 26)
                self.assertTrue(st.should_quit and st.open_request is not None)  # type: ignore[attr-defined]
                self.assertEqual(st.open_request.rel_path, "multi.py")  # type: ignore[attr-defined]
                st.should_quit = False
                st.open_request = None

                # Binary file shows Binary file differs
                bin_plain = select_file("raw.bin")
                self.assertIn("Binary file differs", bin_plain)  # type: ignore[attr-defined]

                # Renamed file renders cleanly
                ren_plain = select_file("rename_dst.txt")
                self.assertIn("rename_dst.txt", ren_plain)  # type: ignore[attr-defined]

                # Deleted file refuses `e` with toast and does NOT quit
                select_file("to_delete.txt")
                st.handle_key("e", 130, 26)
                self.assertFalse(st.should_quit)  # type: ignore[attr-defined]
                self.assertIn("Deleted file", _plain(st.render(130, 26)[-1]))  # type: ignore[attr-defined]

                # Sidebar `/` filter narrows rows live
                st.focus = "sidebar"
                st.handle_key("/", 130, 26)
                for ch in "added_new":
                    st.handle_key(ch, 130, 26)
                st.handle_key("\r", 130, 26)
                flt_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertIn("added_new.py", flt_plain)  # type: ignore[attr-defined]
                self.assertNotIn("base files", flt_plain)  # type: ignore[attr-defined]
                st.handle_key("\x1b", 130, 26)
                self.assertEqual(st.sidebar_filter, "")  # type: ignore[attr-defined]

                # Help overlay, refresh, and mouse interaction
                st.handle_key("?", 130, 26)
                self.assertIn("Keybindings", "\n".join(_plain(ln) for ln in st.render(130, 26)))  # type: ignore[attr-defined]
                st.handle_key("\x1b", 130, 26)
                self.assertFalse(st.show_help)  # type: ignore[attr-defined]

                gen_before = loader.generation
                st.handle_key("r", 130, 26)
                self.assertGreater(loader.generation, gen_before)  # type: ignore[attr-defined]

                st.handle_mouse(65, 100, 10, "M", 130, 26)
                st.handle_mouse(0, 10, 5, "M", 130, 26)
                self.assertEqual(st.focus, "sidebar")  # type: ignore[attr-defined]
            finally:
                loader.close()
        finally:
            self._restore_env(orig)

        # Non-TTY stdout fallback on dirty workspace
        r_nt = self._run_popup_non_tty(repo)
        self.assertEqual((r_nt.returncode, r_nt.stderr), (0, ""))  # type: ignore[attr-defined]
        self.assertIn(f" {self.vcs_provider} · ", _plain(r_nt.stdout))  # type: ignore[attr-defined]

    def test_commit_history_pagination_load_more(self) -> None:
        repo = self._init_provider_repo(
            "page",
            [({f"f_{i}.txt": f"val {i}\n"}, f"page-commit-{i:02d}") for i in range(1, 9)],
        )
        orig, _ = self._with_isolated_env()
        try:
            snap = self.vp.load_vcs_data(repo, commit_limit=5)  # type: ignore[attr-defined]
            self.assertEqual(snap.vcs, self.vcs_provider)  # type: ignore[attr-defined]
            self.assertEqual(len(snap.commits), 5)  # type: ignore[attr-defined]
            self.assertTrue(snap.has_more_commits)  # type: ignore[attr-defined]

            loader = self.vp.AsyncVcsLoader()  # type: ignore[attr-defined]
            try:
                st = self.vp.VcsPopupState(snap, loader, cwd=repo)  # type: ignore[attr-defined]
                st.render(130, 26)
                st.handle_key("G", 130, 26)
                self.assertEqual(st.selected_row_id, "log:more")  # type: ignore[attr-defined]
                st.handle_key("\r", 130, 26)
                self.assertTrue(st.snapshot.commits_loading)  # type: ignore[attr-defined]
                loaded_plain = "\n".join(_plain(ln) for ln in self._render_loaded(st, loader, 130, 26))
                self.assertGreaterEqual(len(st.snapshot.commits), 8)  # type: ignore[attr-defined]
                self.assertFalse(st.snapshot.has_more_commits)  # type: ignore[attr-defined]
                # Render the newly selected commit cleanly in both git and jj
                self.assertTrue("commit " in loaded_plain or "Change ID:" in loaded_plain)  # type: ignore[attr-defined]
            finally:
                loader.close()
        finally:
            self._restore_env(orig)


class TestVcsPopupGit(_VcsPopupProviderTestsMixin, TmuxIsoTestCase):
    iso_prefix = "tmux_popup_git_"
    vcs_provider = "git"


@unittest.skipUnless(shutil.which("jj"), "jj not installed")
class TestVcsPopupJj(_VcsPopupProviderTestsMixin, TmuxIsoTestCase):
    iso_prefix = "tmux_popup_jj_"
    vcs_provider = "jj"


if __name__ == "__main__":
    unittest.main()
