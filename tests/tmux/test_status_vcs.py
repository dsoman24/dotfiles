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
        raw = (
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
        parsed = diff_mod.parse_unified_diff(raw)
        self.assertEqual(len(parsed.files), 2)
        self.assertEqual((parsed.files[0].additions, parsed.files[0].deletions), (2, 2))
        self.assertTrue(parsed.files[1].is_binary)

        u = diff_mod.render_diff(parsed, 88, mode="unified", wrap=True, search_query="jj")
        self.assertEqual(u.effective_mode, "unified")
        self.assertEqual(len(u.file_anchors), 2)
        self.assertEqual(len(u.hunk_anchors), 2)
        self.assertTrue(any("hello jj world" in u.plain_lines[r] for r in u.match_rows))
        self.assertIn(diff_mod.EMPH_ADD, "\n".join(u.lines))
        self.assertIn(diff_mod.MATCH_STYLE, "\n".join(u.lines))

        u_hscroll = diff_mod.render_diff(parsed, 40, mode="unified", wrap=False, hscroll=6)
        self.assertTrue(any("world" in pl for pl in u_hscroll.plain_lines))

        s = diff_mod.render_diff(parsed, 110, mode="split")
        self.assertEqual(s.effective_mode, "split")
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

    def test_interactive_state_machine_git_real_repo_and_utilities(self) -> None:
        repo = make_git_repo(self.iso.root / "int_git", self.iso, branch="feat/diff", commits=[f"commit-{i:02d}" for i in range(1, 36)])
        # Create staged, unstaged, and untracked files
        (repo / "file_0.txt").write_text("line 1\nstaged edit\n", encoding="utf-8")
        subprocess.run(["git", "add", "file_0.txt"], cwd=str(repo), env=self.iso.base_env(), check=True, capture_output=True)
        (repo / "file_0.txt").write_text("line 1\nstaged edit\nunstaged edit\n", encoding="utf-8")
        (repo / "brand_new.py").write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
        (repo / "raw.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")

        old_env = self.iso.base_env()
        # Run snapshot loader against real repo using isolated env
        orig_env = dict(__import__("os").environ)
        try:
            __import__("os").environ.update(old_env)
            snap = self.vp.load_vcs_data(repo)
            self.assertEqual(snap.vcs, "git")
            self.assertEqual(len(snap.commits), 30)
            self.assertTrue(snap.has_more_commits)

            copied: list[str] = []
            loader = self.vp.AsyncVcsLoader()
            try:
                st = self.vp.VcsPopupState(
                    snap,
                    loader,
                    cwd=repo,
                    yank_fn=lambda txt: (copied.append(txt) or True, f"Copied: {txt}"),
                )
                # Initial selection is All changes (dirty working tree)
                frame = st.render(130, 26)
                self.assertEqual(len(frame), 26)
                self._wait_loader(loader)
                frame = st.render(130, 26)
                joined = "\n".join(_plain(ln) for ln in frame)
                self.assertIn("All changes (4)", joined)
                self.assertIn("Staged (1)", joined)
                self.assertIn("Unstaged (1)", joined)
                self.assertIn("Untracked (2)", joined)
                self.assertIn("staged edit", joined)

                # Move to Staged file_0.txt -> diff shows staged edit only, not unstaged edit
                st.handle_key("j", 130, 26)
                st.render(130, 26)
                self._wait_loader(loader)
                staged_text = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("staged edit", staged_text)
                self.assertNotIn("unstaged edit", staged_text)

                # Yank path -> copies file_0.txt and shows toast
                st.handle_key("y", 130, 26)
                self.assertEqual(copied[-1], "file_0.txt")
                self.assertIn("Copied: file_0.txt", _plain(st.render(130, 26)[-1]))

                # Open in $EDITOR -> sets open_request with valid line number & quits
                st.handle_key("e", 130, 26)
                self.assertTrue(st.should_quit)
                self.assertIsNotNone(st.open_request)
                assert st.open_request is not None
                self.assertEqual(st.open_request.rel_path, "file_0.txt")
                ed_argv, ed_name, err = self.vp.build_editor_argv(str(repo), "file_0.txt", 2, editor="nvim")
                self.assertEqual((ed_name, err), ("nvim", ""))
                self.assertEqual(ed_argv, ["nvim", "+2", str(repo / "file_0.txt")])
                st.should_quit = False
                st.open_request = None

                # Move to untracked binary file (j: unstaged, j: brand_new.py, j: raw.bin)
                st.handle_key("j", 130, 26)
                st.handle_key("j", 130, 26)
                st.render(130, 26)
                self._wait_loader(loader)
                self.assertIn("alpha = 1", "\n".join(_plain(ln) for ln in st.render(130, 26)))
                st.handle_key("j", 130, 26)
                st.render(130, 26)
                self._wait_loader(loader)
                self.assertIn("Binary file differs", "\n".join(_plain(ln) for ln in st.render(130, 26)))

                # Move to top commit and expand its files inline via Enter
                st.handle_key("j", 130, 26)
                top_cid = snap.commits[0].commit_id
                self.assertEqual(st.selected_row_id, f"commit:{top_cid}")
                st.handle_key("\r", 130, 26)
                self.assertIn(top_cid, st.expanded_commits)
                self._wait_loader(loader)
                exp_frame = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("file_34.txt", exp_frame)

                # Step into expanded commit file -> diff shows just that file
                st.handle_key("j", 130, 26)
                self.assertTrue(st.selected_row_id.startswith(f"cf:{top_cid}:"))
                st.render(130, 26)
                self._wait_loader(loader)
                self.assertIn("content 34", "\n".join(_plain(ln) for ln in st.render(130, 26)))

                # Switch focus to diff, search with /, toggle split + zoom + wrap + context + help
                st.handle_key("\t", 130, 26)
                self.assertEqual(st.focus, "diff")
                st.handle_key("/", 130, 26)
                for ch in "content":
                    st.handle_key(ch, 130, 26)
                st.handle_key("\r", 130, 26)
                self.assertEqual(st.diff_search, "content")
                st.handle_key("s", 130, 26)
                self.assertEqual(st.diff_mode, "split")
                st.handle_key("z", 130, 26)
                self.assertTrue(st.zoomed)
                self.assertIn("ZOOM", _plain(st.render(130, 26)[2]))
                st.handle_key("+", 130, 26)
                self.assertEqual(st.context_lines, 6)
                st.handle_key("0", 130, 26)
                self.assertEqual(st.context_lines, 3)
                st.handle_key("?", 130, 26)
                self.assertIn("Keybindings", "\n".join(_plain(ln) for ln in st.render(130, 26)))
                st.handle_key("\x1b", 130, 26)  # closes help
                self.assertFalse(st.show_help)
                st.handle_key("\x1b", 130, 26)  # clears diff search
                self.assertEqual(st.diff_search, "")
                st.handle_key("\x1b", 130, 26)  # unzooms
                self.assertFalse(st.zoomed)

                # Narrow single-pane fallback (< 100 cols)
                narrow_sb = st.render(80, 20)
                self.assertEqual(len(narrow_sb), 20)
                self.assertIn("Files & Commits", _plain(narrow_sb[2]))
                st.handle_key("l", 80, 20)
                self.assertEqual(st.narrow_screen, "diff")
                self.assertNotIn("Files & Commits", _plain(st.render(80, 20)[2]))
                st.handle_key("\x1b", 80, 20)
                self.assertEqual(st.narrow_screen, "sidebar")

                # Jump to Load more... and trigger pagination -> loads remaining 5 commits (35 total)
                st.focus = "sidebar"
                st.handle_key("G", 130, 26)
                self.assertEqual(st.selected_row_id, "log:more")
                st.handle_key("\r", 130, 26)
                self.assertEqual(len(st.snapshot.commits), 35)
                self.assertFalse(st.snapshot.has_more_commits)

                # Sidebar filter narrows list live
                st.handle_key("/", 130, 26)
                for ch in "brand_new":
                    st.handle_key(ch, 130, 26)
                st.handle_key("\r", 130, 26)
                flt_text = "\n".join(_plain(ln) for ln in st.render(130, 26))
                self.assertIn("brand_new.py", flt_text)
                self.assertNotIn("commit-35", flt_text)

                # Mouse wheel on diff pane scrolls diff; click on sidebar focuses sidebar
                st.handle_mouse(65, 100, 10, "M", 130, 26)
                st.handle_mouse(0, 10, 5, "M", 130, 26)
                self.assertEqual(st.focus, "sidebar")
            finally:
                loader.close()
        finally:
            __import__("os").environ.clear()
            __import__("os").environ.update(orig_env)

    def test_dispatch_jj_git_unborn_and_non_repo(self) -> None:
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=[f"popup-commit-{i:02d}" for i in range(1, 34)])
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        plain_git = _plain(self._run_popup(repo, path=path_no_jj).stdout)
        self.assertIn("git · main · clean", plain_git)
        for i in range(4, 34):
            self.assertIn(f"popup-commit-{i:02d}", plain_git)
        self.assertNotIn("popup-commit-01", plain_git)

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

        self.iso.add_dispatcher(
            "jj",
            rules=[
                {"exact": ["root"], "stdout": str(repo) + "\n", "rc": 0},
                {"contains": ["status"], "stdout": "JJ_STATUS_OUT\n", "stderr": "JJ_STDERR_CAPTURED\n", "rc": 0},
                {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0},
            ],
        )
        jj_plain = _plain(self._run_popup(repo).stdout)
        self.assertTrue(jj_plain.startswith(" jj"))
        for tok in ("JJ_STATUS_OUT", "JJ_STDERR_CAPTURED", "JJ_LOG_OUT"):
            self.assertIn(tok, jj_plain)
        # Verify jj status ran without --ignore-working-copy while log ran with --ignore-working-copy
        jj_calls = [c["argv"] for c in self.iso.read_calls("jj")]
        status_calls = [a for a in jj_calls if "status" in a]
        log_calls = [a for a in jj_calls if "log" in a]
        self.assertTrue(status_calls and "--ignore-working-copy" not in status_calls[0])
        self.assertTrue(log_calls and all("--ignore-working-copy" in a for a in log_calls))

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


if __name__ == "__main__":
    unittest.main()
