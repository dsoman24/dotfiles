"""Unit and integration tests for status_vcs.sh and vcs_popup.sh."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import make_git_repo, make_jj_repo

STATUS_VCS_SH = TMUX_SCRIPTS_DIR / "status_vcs.sh"
VCS_POPUP_SH = TMUX_SCRIPTS_DIR / "vcs_popup.sh"


class TestStatusVcsGitAndFallback(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_vcs_")
        self.addCleanup(self.iso.cleanup)

    def test_git_branch_subject_and_responsive_widths(self) -> None:
        subject_26 = "12345678901234567890123456"
        repo = make_git_repo(self.iso.root / "repo", self.iso, branch="feat/sub-branch", commits=[subject_26])
        # Dirty working tree should not break or alter status output
        (repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        (repo / "file_0.txt").write_text("modified\n", encoding="utf-8")

        r140 = self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "140"], cwd=repo)
        self.assertEqual(r140.returncode, 0)
        self.assertEqual(r140.stdout, "feat/sub-branch (1234567890123456789012...)\n")

        r100 = self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "100"], cwd=repo)
        self.assertEqual(r100.stdout, "feat/sub-branch (1234567890123...)\n")

        r99 = self.iso.run_bash(STATUS_VCS_SH, ["~/repo", "99"], cwd=repo)
        self.assertEqual(r99.stdout, "feat/sub-branch\n")

        # Exact boundary lengths: 25 not cut at 140, 16 not cut at 100
        sub25 = "a" * 25
        repo25 = make_git_repo(self.iso.root / "repo25", self.iso, branch="main", commits=[sub25])
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/r", "140"], cwd=repo25).stdout,
            f"main ({sub25})\n",
        )
        sub16 = "b" * 16
        repo16 = make_git_repo(self.iso.root / "repo16", self.iso, branch="main", commits=[sub16])
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/r", "100"], cwd=repo16).stdout,
            f"main ({sub16})\n",
        )

    def test_git_subdir_walkup_detached_unborn_empty_msg_and_worktree(self) -> None:
        # Subdirectory walk-up + empty commit subject
        repo = make_git_repo(self.iso.root / "empty_msg", self.iso, branch="main", commits=[""])
        sub = repo / "a" / "b" / "c"
        sub.mkdir(parents=True)
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=sub).stdout, "main ()\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "90"], cwd=sub).stdout, "main\n")

        # Detached HEAD (runs git log even when width < 100; tests width 140, 110, 80)
        det = make_git_repo(self.iso.root / "det", self.iso, branch="main", commits=["12345678901234567"])
        subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=str(det), env=self.iso.base_env(), check=True, capture_output=True)
        short_hash = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(det), env=self.iso.base_env(), text=True
        ).strip()
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=det).stdout,
            f"{short_hash} (12345678901234567)\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "110"], cwd=det).stdout,
            f"{short_hash} (1234567890123...)\n",
        )
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "80"], cwd=det).stdout, f"{short_hash}\n")

        # Unborn HEAD (0 commits) -> branch only, no ()
        unborn = make_git_repo(self.iso.root / "unborn", self.iso, branch="trunk", commits=[])
        for width in ("150", "110", "80"):
            self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", width], cwd=unborn).stdout, "trunk\n")

        # Worktree (.git file with absolute and relative gitdir:)
        base = make_git_repo(self.iso.root / "wt_base", self.iso, branch="main", commits=["wt commit"])
        wt_abs = self.iso.root / "wt_abs"
        subprocess.run(
            ["git", "worktree", "add", "-b", "wt-branch", str(wt_abs)],
            cwd=str(base),
            env=self.iso.base_env(),
            check=True,
            capture_output=True,
        )
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=wt_abs).stdout, "wt-branch (wt commit)\n")

        # Convert .git file to relative gitdir:
        gitfile = wt_abs / ".git"
        abs_target = Path(gitfile.read_text(encoding="utf-8").strip().removeprefix("gitdir: "))
        rel_target = Path("..") / abs_target.relative_to(self.iso.root)
        gitfile.write_text(f"gitdir: {rel_target}\n", encoding="utf-8")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=wt_abs).stdout, "wt-branch (wt commit)\n")

    def test_git_narrow_branch_fast_path_skips_git_fork(self) -> None:
        repo = make_git_repo(self.iso.root / "fast", self.iso, branch="fastbranch", commits=["hi"])
        # Install recording git shim; width < 100 with ref read from .git/HEAD must NOT call git
        self.iso.add_dispatcher("git", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        res = self.iso.run_bash(STATUS_VCS_SH, ["~/fast", "99"], cwd=repo)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "fastbranch\n")
        self.assertEqual(self.iso.read_calls("git"), [])

    def test_sanitization_utf8_and_style_wrapping(self) -> None:
        # Commit subject with #, tmux style syntax, and control characters
        repo = make_git_repo(
            self.iso.root / "sani",
            self.iso,
            branch="fix#1",
            commits=["bug #42 #[fg=red]\x1b\x07ok"],
        )
        res = self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150", "bg=#1c5466,fg=#e8eeec"], cwd=repo)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(
            res.stdout,
            "#[bg=#1c5466,fg=#e8eeec] fix##1 (bug ##42 ##[fg=red]ok) #[default]\n",
        )

        # UTF-8 multi-byte subject truncated cleanly by characters without byte corruption
        utf8_subj = "日本語のコミットメッセージが長すぎるので切り詰めるテスト"
        repo_u = make_git_repo(self.iso.root / "utf8", self.iso, branch="main", commits=[utf8_subj])
        res_u = self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=repo_u)
        self.assertEqual(res_u.returncode, 0)
        self.assertEqual(res_u.stdout, f"main ({utf8_subj[:22]}...)\n")

    def test_non_repo_fallback_widths_and_empty_suppression(self) -> None:
        plain = self.iso.root / "plain_dir"
        plain.mkdir()

        # >=140 and invalid/missing/omitted width default to 150
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/very/long/project/path/name"], cwd=plain).stdout, "~/very/long/project/path/name\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/very/long/project/path/name", "140"], cwd=plain).stdout, "~/very/long/project/path/name\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b", "notanumber"], cwd=plain).stdout, "~/a/b\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b", "-5"], cwd=plain).stdout, "~/a/b\n")

        # 100..139: <=25 unchanged, >25 -> ... + last 22 chars
        p25 = "x" * 25
        p26 = "abcd" + "1234567890123456789012"
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, [p25, "100"], cwd=plain).stdout, f"{p25}\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, [p26, "139"], cwd=plain).stdout, "...1234567890123456789012\n")

        # <100 (including width 0): ~ and / verbatim; trailing slash stripped; /// fallback
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b/myproj", "0"], cwd=plain).stdout, "myproj\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~", "99"], cwd=plain).stdout, "~\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["/", "99"], cwd=plain).stdout, "/\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b/myproj", "99"], cwd=plain).stdout, "myproj\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b/myproj/", "99"], cwd=plain).stdout, "myproj\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["///", "99"], cwd=plain).stdout, "///\n")

        # # escaping in fallback
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/proj/#1", "150"], cwd=plain).stdout, "~/proj/##1\n")

        # Empty or ctrl-only fallback prints 0 bytes even when style is set
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["", "150", "bg=red"], cwd=plain).stdout, "")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["\x1b\x07\x7f", "150", "bg=red"], cwd=plain).stdout, "")

    def test_git_missing_binary_corrupt_gitdir_missing_head_width_zero_and_no_tr_fork(self) -> None:
        # Missing git binary falls back cleanly to fallback text
        repo = make_git_repo(self.iso.root / "no_git_repo", self.iso, branch="main", commits=["msg"])
        no_git_path = self.iso.make_restricted_path(exclude={"git", "jj"}, prepend_shims=False)
        res_nogit = self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "150"], cwd=repo, path=no_git_path)
        self.assertEqual(res_nogit.returncode, 0)
        self.assertEqual(res_nogit.stdout, "~/no_git_repo\n")

        # Width 0 in git repo takes narrow branch fast path (no git fork)
        self.iso.clear_calls()
        self.iso.add_dispatcher("git", default={"stdout": "SHOULD_NOT_RUN\n", "rc": 1})
        res_w0 = self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "0"], cwd=repo)
        self.assertEqual(res_w0.returncode, 0)
        self.assertEqual(res_w0.stdout, "main\n")
        self.assertEqual(self.iso.read_calls("git"), [])

        # Corrupt .git file (non-gitdir content and missing target) falls back cleanly
        for name, content in (
            ("corrupt_git_file", "not a gitdir pointer\n"),
            ("dangling_git_file", "gitdir: /nonexistent/path/to/git\n"),
        ):
            with self.subTest(name=name):
                d = self.iso.root / name
                d.mkdir()
                (d / ".git").write_text(content, encoding="utf-8")
                path_real_git = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
                r = self.iso.run_bash(STATUS_VCS_SH, [f"~/{name}", "150"], cwd=d, path=path_real_git)
                self.assertEqual(r.returncode, 0)
                self.assertEqual(r.stderr, "")
                self.assertEqual(r.stdout, f"~/{name}\n")

        # Missing .git/HEAD directory falls back cleanly
        missing_head = self.iso.root / "missing_head"
        (missing_head / ".git").mkdir(parents=True)
        path_real_git = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        r_mh = self.iso.run_bash(STATUS_VCS_SH, ["~/missing_head", "150"], cwd=missing_head, path=path_real_git)
        self.assertEqual(r_mh.returncode, 0)
        self.assertEqual(r_mh.stderr, "")
        self.assertEqual(r_mh.stdout, "~/missing_head\n")

        # 0-tr-fork fast path on clean strings (both non-repo fallback and clean git repo)
        plain = self.iso.root / "clean_plain"
        plain.mkdir()
        self.iso.clear_calls()
        self.iso.add_dispatcher("tr", default={"stdout": "SHOULD_NOT_RUN", "rc": 1})
        path_with_tr_shim = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=True)
        # Remove git shim from bin_dir so real git runs while tr shim intercepts tr
        (self.iso.bin_dir / "git").unlink()
        r_clean_fb = self.iso.run_bash(STATUS_VCS_SH, ["~/clean/path", "150"], cwd=plain, path=path_with_tr_shim)
        self.assertEqual(r_clean_fb.returncode, 0)
        self.assertEqual(r_clean_fb.stdout, "~/clean/path\n")
        r_clean_git = self.iso.run_bash(STATUS_VCS_SH, ["~/no_git_repo", "150"], cwd=repo, path=path_with_tr_shim)
        self.assertEqual(r_clean_git.returncode, 0)
        self.assertEqual(r_clean_git.stdout, "main (msg)\n")
        self.assertEqual(self.iso.read_calls("tr"), [])


class TestStatusVcsJj(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_vcs_jj_")
        self.addCleanup(self.iso.cleanup)

    def test_jj_shimmed_edge_cases_and_non_colocated_isolation(self) -> None:
        # Parent git repo with nested non-colocated .jj repo (NO nested .git)
        parent = make_git_repo(self.iso.root / "parent_git", self.iso, branch="leaked-parent", commits=["parent msg"])
        nested_jj = parent / "sub_jj"
        (nested_jj / ".jj").mkdir(parents=True)

        # 0 parents + # / control chars in description
        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\nfix #9\x1b\n", "rc": 0})
        res0 = self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj)
        self.assertEqual(res0.stdout, "abcd1234 (fix ##9)\n")

        # Description & parent truncation (>25 at 140, >16 at 100, exact boundaries)
        desc26 = "d" * 26
        parent26 = "p" * 26
        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{desc26}\np{parent26}\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "140"], cwd=nested_jj).stdout,
            f"abcd1234 ({'d' * 22}...) [p: {'p' * 22}...]\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "100"], cwd=nested_jj).stdout,
            f"abcd1234 ({'d' * 13}...)\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "99"], cwd=nested_jj).stdout,
            "abcd1234\n",
        )
        # Exact boundary lengths: 25 not cut at 140, 16 not cut at 100
        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{'d' * 25}\np{'p' * 25}\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "140"], cwd=nested_jj).stdout,
            f"abcd1234 ({'d' * 25}) [p: {'p' * 25}]\n",
        )
        self.iso.add_dispatcher("jj", default={"stdout": f"abcd1234\n{'d' * 16}\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "100"], cwd=nested_jj).stdout,
            f"abcd1234 ({'d' * 16})\n",
        )

        # Empty description -> "()"
        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\n\npfirst parent\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "140"], cwd=nested_jj).stdout,
            "abcd1234 () [p: first parent]\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "100"], cwd=nested_jj).stdout,
            "abcd1234 ()\n",
        )

        # Empty lines[0] (empty change_id) -> falls back to fallback text (never emits empty change id)
        self.iso.add_dispatcher("jj", default={"stdout": "\ndesc\npfirst\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout,
            "~/sub_jj\n",
        )

        # Stray non-'p' lines among parents are ignored
        self.iso.add_dispatcher(
            "jj",
            default={"stdout": "abcd1234\nwork\nSTRAY_LINE\npfirst\nANOTHER_STRAY\npsecond\n", "rc": 0},
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout,
            "abcd1234 (work) [p: first +1]\n",
        )

        # Multi-parent merge (+2) and empty parent description ()
        self.iso.add_dispatcher("jj", default={"stdout": "abcd1234\nmerge work\np\npsecond\npthird\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj).stdout,
            "abcd1234 (merge work) [p: () +2]\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "110"], cwd=nested_jj).stdout,
            "abcd1234 (merge work)\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "90"], cwd=nested_jj).stdout,
            "abcd1234\n",
        )

        # Non-colocated .jj when jj fails MUST fall back to fallback-text, NEVER leak parent_git!
        self.iso.add_dispatcher("jj", default={"stdout": "", "rc": 1})
        res_fail = self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj)
        self.assertEqual(res_fail.stdout, "~/sub_jj\n")
        self.assertNotIn("leaked-parent", res_fail.stdout)

        # Also when jj is absent from PATH completely
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        res_nojj = self.iso.run_bash(STATUS_VCS_SH, ["~/sub_jj", "150"], cwd=nested_jj, path=no_jj_path)
        self.assertEqual(res_nojj.stdout, "~/sub_jj\n")

        # Colocated .jj + .git: jj wins when working, failing jj (rc=1) falls back to git
        colo_shim = make_git_repo(self.iso.root / "colo_shim", self.iso, branch="colo-branch", commits=["git subj"])
        (colo_shim / ".jj").mkdir()
        self.iso.add_dispatcher("jj", default={"stdout": "jj123456\njj wins\npbase\n", "rc": 0})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/colo_shim", "150"], cwd=colo_shim).stdout,
            "jj123456 (jj wins) [p: base]\n",
        )
        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "jj failed\n", "rc": 1})
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/colo_shim", "150"], cwd=colo_shim).stdout,
            "colo-branch (git subj)\n",
        )

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_jj_real_repo_single_and_multi_parent_and_colocated_fallback(self) -> None:
        repo = make_jj_repo(self.iso.root / "real_jj", self.iso, colocate=False)
        env = self.iso.base_env()

        def jj(*args: str) -> str:
            r = subprocess.run(["jj", *args], cwd=str(repo), env=env, check=True, capture_output=True, text=True)
            return r.stdout.strip()

        # Create 3 parent commits off root
        jj("describe", "-m", "parent one line1\nparent one line2")
        p1 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", "root()", "-m", "parent two")
        p2 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        jj("new", "root()", "-m", "parent three")
        p3 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")

        # Single-parent commit with bookmark (must still render 8-char change_id)
        jj("new", p1, "-m", "child desc\nsecond line")
        jj("bookmark", "create", "my-bm", "-r", "@")
        cid1 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        out1 = self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout
        self.assertEqual(out1, f"{cid1} (child desc) [p: parent one line1]\n")

        # 2-parent merge -> +1
        jj("new", p1, p2, "-m", "merge2")
        cid2 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        out2 = self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout
        self.assertRegex(out2, rf"^{cid2} \(merge2\) \[p: .+ \+1\]\n$")

        # 3-parent merge -> +2 at 150, omitted at 100 and 99
        jj("new", p1, p2, p3, "-m", "merge3")
        cid3 = jj("log", "--no-graph", "-r", "@", "-T", "change_id.short(8)")
        self.assertRegex(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "150"], cwd=repo).stdout,
            rf"^{cid3} \(merge3\) \[p: .+ \+2\]\n$",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "100"], cwd=repo).stdout,
            f"{cid3} (merge3)\n",
        )
        self.assertEqual(
            self.iso.run_bash(STATUS_VCS_SH, ["~/x", "99"], cwd=repo).stdout,
            f"{cid3}\n",
        )

        # Colocated repo: jj wins when present, falls back to git when jj fails (rc=1) or is absent
        colo = make_jj_repo(self.iso.root / "colo", self.iso, colocate=True)
        subprocess.run(["git", "checkout", "-b", "colo-main"], cwd=str(colo), env=env, check=True, capture_output=True)
        (colo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=str(colo), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "colo git msg"], cwd=str(colo), env=env, check=True, capture_output=True)
        subprocess.run(["jj", "describe", "-m", "colo jj msg"], cwd=str(colo), env=env, check=True, capture_output=True)
        colo_cid = subprocess.check_output(
            ["jj", "log", "--no-graph", "-r", "@", "-T", "change_id.short(8)"],
            cwd=str(colo),
            env=env,
            text=True,
        ).strip()
        out_jj = self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo).stdout
        self.assertTrue(out_jj.startswith(f"{colo_cid} (colo jj msg)"), out_jj)
        self.assertNotIn("colo-main", out_jj)

        # Failing jj (rc=1) falls back to git
        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "boom\n", "rc": 1})
        out_jj_fail = self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo).stdout
        self.assertEqual(out_jj_fail, "colo-main (colo git msg)\n")

        # Absent jj falls back to git
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        out_fb = self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo, path=no_jj_path).stdout
        self.assertEqual(out_fb, "colo-main (colo git msg)\n")


class TestVcsPopup(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_popup_")
        self.addCleanup(self.iso.cleanup)

    def test_dispatch_jj_git_unborn_and_non_repo_with_less_mouse_probe(self) -> None:
        # Fake less supporting --mouse that records stdin
        self.iso.add_dispatcher(
            "less",
            rules=[{"exact": ["--help"], "stdout": "Usage: less [--mouse]\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
            log_stdin=True,
        )

        # 1. Git repo with 12 commits -> verifies base less opts (-RX, -P) and cap at 10 commits
        commits_12 = [f"popup-commit-{i:02d}" for i in range(1, 13)]
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=commits_12)
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        r_git = self.iso.run_bash(VCS_POPUP_SH, cwd=repo, path=path_no_jj)
        self.assertEqual(r_git.returncode, 0)
        less_calls = self.iso.read_calls("less")
        self.assertEqual(less_calls[0]["argv"], ["--help"])
        self.assertEqual(
            less_calls[1]["argv"][:3],
            ["-RX", "-P", r" q\: close · j/k/arrows/wheel\: scroll "],
        )
        self.assertIn("--mouse", less_calls[1]["argv"])
        self.assertIn("--wheel-lines=3", less_calls[1]["argv"])
        stdin_git = less_calls[1]["stdin"]
        self.assertIn("=== Git Status ===", stdin_git)
        self.assertIn("=== Recent Commits ===", stdin_git)
        for i in range(3, 13):
            self.assertIn(f"popup-commit-{i:02d}", stdin_git)
        self.assertNotIn("popup-commit-01", stdin_git)
        self.assertNotIn("popup-commit-02", stdin_git)

        # 2. Unborn git repo -> (no commits yet)
        self.iso.clear_calls()
        unborn = make_git_repo(self.iso.root / "unborn", self.iso, branch="main", commits=[])
        self.iso.run_bash(VCS_POPUP_SH, cwd=unborn, path=path_no_jj)
        self.assertIn("(no commits yet)", self.iso.read_calls("less")[1]["stdin"])

        # 3. Non-repo -> Not a jj or git repo
        self.iso.clear_calls()
        plain = self.iso.root / "plain"
        plain.mkdir()
        self.iso.run_bash(VCS_POPUP_SH, cwd=plain, path=path_no_jj)
        self.assertIn(f"Not a jj or git repo: {plain}", self.iso.read_calls("less")[1]["stdin"])

        # 4. Inside repo/.git and inside a bare git repo -> Not a jj or git repo & no git fatal error
        for label, target_dir in (
            ("dot_git_dir", repo / ".git"),
            ("bare_repo", self.iso.root / "bare.git"),
        ):
            if label == "bare_repo":
                subprocess.run(
                    ["git", "init", "--bare", str(target_dir)],
                    env=self.iso.base_env(),
                    check=True,
                    capture_output=True,
                )
            with self.subTest(label=label):
                self.iso.clear_calls()
                r_non_wt = self.iso.run_bash(VCS_POPUP_SH, cwd=target_dir, path=path_no_jj)
                self.assertEqual(r_non_wt.returncode, 0)
                self.assertEqual(r_non_wt.stderr, "")
                out_stdin = self.iso.read_calls("less")[1]["stdin"]
                self.assertIn(f"Not a jj or git repo: {target_dir}", out_stdin)
                self.assertNotIn("=== Git Status ===", out_stdin)
                self.assertNotIn("fatal:", out_stdin.lower())

        # 5. Plain git repo with failing jj on PATH falls through to git cleanly
        self.iso.clear_calls()
        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "Error: There is no jj repo\n", "rc": 1})
        r_fall = self.iso.run_bash(VCS_POPUP_SH, cwd=repo)
        self.assertEqual(r_fall.returncode, 0)
        fall_stdin = self.iso.read_calls("less")[1]["stdin"]
        self.assertIn("=== Git Status ===", fall_stdin)
        self.assertIn("popup-commit-12", fall_stdin)
        self.assertNotIn("There is no jj repo", fall_stdin)

        # 6. Colocated jj + git -> jj wins over git, and less WITHOUT --mouse omits --mouse flag
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "less",
            rules=[{"exact": ["--help"], "stdout": "Usage: basic less\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
            log_stdin=True,
        )
        self.iso.add_dispatcher(
            "jj",
            rules=[
                {"exact": ["root"], "stdout": str(repo) + "\n", "rc": 0},
                {"contains": ["status"], "stdout": "JJ_STATUS_OUT\n", "stderr": "JJ_STDERR_CAPTURED\n", "rc": 0},
                {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0},
            ],
        )
        r_jj = self.iso.run_bash(VCS_POPUP_SH, cwd=repo)
        self.assertEqual(r_jj.returncode, 0)
        self.assertEqual(r_jj.stderr, "")
        lcalls = self.iso.read_calls("less")
        self.assertEqual(
            lcalls[1]["argv"],
            ["-RX", "-P", r" q\: close · j/k/arrows/wheel\: scroll "],
        )
        self.assertNotIn("--mouse", lcalls[1]["argv"])
        self.assertIn("=== Jujutsu Status ===", lcalls[1]["stdin"])
        self.assertIn("JJ_STATUS_OUT", lcalls[1]["stdin"])
        self.assertIn("JJ_STDERR_CAPTURED", lcalls[1]["stdin"])
        self.assertIn("JJ_LOG_OUT", lcalls[1]["stdin"])

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_vcs_popup_real_jj_and_plain_git_with_real_jj_on_path(self) -> None:
        self.iso.add_dispatcher(
            "less",
            rules=[{"exact": ["--help"], "stdout": "Usage: less [--mouse]\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
            log_stdin=True,
        )
        jj_repo = make_jj_repo(self.iso.root / "real_jj_popup", self.iso, colocate=False)
        subprocess.run(
            ["jj", "describe", "-m", "real jj popup commit"],
            cwd=str(jj_repo),
            env=self.iso.base_env(),
            check=True,
            capture_output=True,
        )
        r_jj = self.iso.run_bash(VCS_POPUP_SH, cwd=jj_repo)
        self.assertEqual(r_jj.returncode, 0)
        jj_stdin = self.iso.read_calls("less")[1]["stdin"]
        self.assertIn("=== Jujutsu Status ===", jj_stdin)
        self.assertIn("=== Recent Commits ===", jj_stdin)
        self.assertIn("real jj popup commit", jj_stdin)
        self.assertNotIn("=== Git Status ===", jj_stdin)

        # Plain git repo with real jj on PATH falls through to git
        self.iso.clear_calls()
        git_repo = make_git_repo(self.iso.root / "plain_git_real_jj", self.iso, branch="main", commits=["real git msg"])
        r_git = self.iso.run_bash(VCS_POPUP_SH, cwd=git_repo)
        self.assertEqual(r_git.returncode, 0)
        git_stdin = self.iso.read_calls("less")[1]["stdin"]
        self.assertIn("=== Git Status ===", git_stdin)
        self.assertIn("real git msg", git_stdin)
        self.assertNotIn("=== Jujutsu Status ===", git_stdin)

    def test_no_less_fallback_renders_to_stdout(self) -> None:
        plain = self.iso.root / "plain2"
        plain.mkdir()
        path_no_less = self.iso.make_restricted_path(exclude={"less", "jj", "git"}, prepend_shims=False)
        res = self.iso.run_bash(VCS_POPUP_SH, cwd=plain, path=path_no_less, stdin="\n")
        self.assertEqual(res.returncode, 0)
        self.assertIn(f"Not a jj or git repo: {plain}", res.stdout)


if __name__ == "__main__":
    unittest.main()
