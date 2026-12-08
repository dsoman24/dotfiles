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
        return subprocess.run([PYTHON, str(VCS_POPUP_PY)], cwd=str(cwd), env=self.iso.base_env({"PATH": path} if path is not None else None), capture_output=True, text=True, timeout=10.0)

    def test_ansi_wrapping_dividers_headers_filtering_scrolling_and_footer(self) -> None:
        styled = "\033[31mHello\033]8;;https://example.com\x07 World!\033[0m\x07"
        wrapped = self.vp.wrap_ansi_line(styled, 7)
        self.assertEqual([_plain(w) for w in wrapped], ["Hello W", "orld!"])
        self.assertTrue(all(w.startswith("\033[31m") and w.endswith("\033[0m") for w in wrapped))
        self.assertNotIn("https://", "".join(wrapped))
        self.assertNotIn("\x07", "".join(wrapped))

        plain_div = _plain(self.vp.format_divider("Status", 40))
        self.assertEqual(len(plain_div), 40)
        self.assertTrue(plain_div.startswith(" ─── Status ─") and plain_div.endswith(" "))

        git_meta = self.vp.parse_git_porcelain("# branch.oid 1234567890abcdef\n# branch.head feat/ui\n# branch.ab +2 -1\n1 M. N... 100644 100644 100644 a b staged.txt\n1 .M N... 100644 100644 100644 a b mod.txt\nu UU N... 100644 100644 100644 100644 a b c conflict.txt\n? untracked.txt\n")
        git_data = {"vcs": "git", "cwd": "/tmp/demo", "meta": git_meta, "sections": [{"title": "Status", "lines": ["On branch feat/ui", "modified: mod.txt"]}, {"title": "Recent Commits", "lines": [f"* abc{i:04d} commit message {i}" for i in range(1, 11)]}]}
        self.assertEqual(_plain(self.vp.format_header(git_data, 100)), " git · feat/ui · ↑2 ↓1 · 1 conflicted · 1 staged · 1 modified · 1 untracked")

        jj_meta = self.vp.parse_jj_status(["Working copy changes:", "A new.py", "M app.py", "Working copy  (@) : kqpwzmxy 1234abcd my-bm | (conflict) desc"])
        self.assertEqual(_plain(self.vp.format_header({"vcs": "jj", "cwd": "/tmp/j", "meta": jj_meta, "sections": []}, 100)), " jj · kqpwzmxy · my-bm · conflict · 1 added · 1 modified")

        frame, off, total, vrows = self.vp.render_frame(git_data, width=80, height=12, scroll_offset=0, filter_mode=False, filter_query="")
        self.assertEqual((len(frame), off, frame[1], frame[-2]), (12, 0, "", ""))
        self.assertGreater(total, vrows)
        self.assertIn("git · feat/ui", _plain(frame[0]))
        self.assertTrue(_plain(frame[2]).startswith(" ─── Status ─"))
        self.assertIn("q/Esc: close", _plain(frame[-1]))
        self.assertIn(f"1-{vrows}/{total}", _plain(frame[-1]))

        frame_bot, off_bot, _, _ = self.vp.render_frame(git_data, width=80, height=12, scroll_offset=999, filter_mode=False, filter_query="")
        self.assertEqual(off_bot, total - vrows)
        self.assertIn("commit message 10", "\n".join(_plain(ln) for ln in frame_bot))

        frame_flt, _, _, _ = self.vp.render_frame(git_data, width=80, height=14, scroll_offset=0, filter_mode=True, filter_query="message 7")
        joined_flt = "\n".join(_plain(ln) for ln in frame_flt)
        self.assertIn("─── Recent Commits ─", joined_flt)
        self.assertNotIn("─── Status ─", joined_flt)
        self.assertIn("commit message 7", joined_flt)
        self.assertIn("/ message 7█", _plain(frame_flt[-1]))

        frame_none, _, _, _ = self.vp.render_frame(git_data, width=80, height=12, scroll_offset=0, filter_mode=False, filter_query="nonexistent_xyz")
        self.assertIn("No lines match 'nonexistent_xyz'.", "\n".join(_plain(ln) for ln in frame_none))

        frame_nr, _, _, _ = self.vp.render_frame({"vcs": None, "cwd": "/tmp/plain", "meta": {}, "sections": []}, width=80, height=12, scroll_offset=0, filter_mode=False, filter_query="")
        self.assertEqual(frame_nr[0], "")
        self.assertIn("Not a jj or git repo: /tmp/plain", "\n".join(_plain(ln) for ln in frame_nr))

    def test_dispatch_jj_git_unborn_and_non_repo(self) -> None:
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=[f"popup-commit-{i:02d}" for i in range(1, 13)])
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        plain_git = _plain(self._run_popup(repo, path=path_no_jj).stdout)
        self.assertIn("git · main · clean", plain_git)
        for i in range(3, 13):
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

        self.iso.add_dispatcher("jj", rules=[{"exact": ["root"], "stdout": str(repo) + "\n", "rc": 0}, {"contains": ["status"], "stdout": "JJ_STATUS_OUT\n", "stderr": "JJ_STDERR_CAPTURED\n", "rc": 0}, {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0}])
        jj_plain = _plain(self._run_popup(repo).stdout)
        self.assertTrue(jj_plain.startswith(" jj"))
        for tok in ("JJ_STATUS_OUT", "JJ_STDERR_CAPTURED", "JJ_LOG_OUT"):
            self.assertIn(tok, jj_plain)

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_vcs_popup_real_jj_and_plain_git_with_real_jj_on_path(self) -> None:
        jj_repo = make_jj_repo(self.iso.root / "real_jj_popup", self.iso, colocate=False)
        subprocess.run(["jj", "describe", "-m", "real jj popup commit"], cwd=str(jj_repo), env=self.iso.base_env(), check=True, capture_output=True)
        jj_plain = _plain(self._run_popup(jj_repo).stdout)
        self.assertTrue(jj_plain.startswith(" jj · ") and "real jj popup commit" in jj_plain and " git · " not in jj_plain)

        git_repo = make_git_repo(self.iso.root / "plain_git_real_jj", self.iso, branch="main", commits=["real git msg"])
        git_plain = _plain(self._run_popup(git_repo).stdout)
        self.assertTrue("git · main · clean" in git_plain and "real git msg" in git_plain and " jj · " not in git_plain)


if __name__ == "__main__":
    unittest.main()
