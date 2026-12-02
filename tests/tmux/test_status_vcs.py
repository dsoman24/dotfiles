"""Unit and integration tests for status_vcs.sh and vcs_popup.py."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import make_git_repo, make_jj_repo

STATUS_VCS_SH = TMUX_SCRIPTS_DIR / "status_vcs.sh"
VCS_POPUP_PY = TMUX_SCRIPTS_DIR / "vcs_popup.py"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _load_vcs_popup():
    spec = importlib.util.spec_from_file_location("vcs_popup_mod", str(VCS_POPUP_PY))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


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
    @classmethod
    def setUpClass(cls) -> None:
        cls.vp = _load_vcs_popup()

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_popup_")
        self.addCleanup(self.iso.cleanup)

    def _run_popup(self, cwd: Path, *, path: str | None = None) -> subprocess.CompletedProcess[str]:
        env = self.iso.base_env({"PATH": path} if path is not None else None)
        return subprocess.run(
            [PYTHON, str(VCS_POPUP_PY)],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=10.0,
        )

    def test_ansi_wrapping_dividers_headers_filtering_scrolling_and_footer(self) -> None:
        # SGR color state carries cleanly across wrapped lines and drops non-SGR/control escapes
        styled = "\033[31mHello\033]8;;https://example.com\x07 World!\033[0m\x07"
        wrapped = self.vp.wrap_ansi_line(styled, 7)
        self.assertEqual([_plain(w) for w in wrapped], ["Hello W", "orld!"])
        self.assertTrue(wrapped[0].startswith("\033[31m") and wrapped[0].endswith("\033[0m"))
        self.assertTrue(wrapped[1].startswith("\033[31m") and wrapped[1].endswith("\033[0m"))
        self.assertNotIn("https://", "".join(wrapped))
        self.assertNotIn("\x07", "".join(wrapped))

        # Divider matches agent_switcher.py aesthetic: ` ─── Label ────... ` in DIM
        div = self.vp.format_divider("Status", 40)
        self.assertTrue(div.startswith(self.vp.DIM) and div.endswith(self.vp.RESET))
        plain_div = _plain(div)
        self.assertEqual(len(plain_div), 40)
        self.assertTrue(plain_div.startswith(" ─── Status ─"))
        self.assertTrue(plain_div.endswith(" "))

        # Git header: branch, ahead/behind, conflicted, staged, modified, untracked
        git_meta = self.vp.parse_git_porcelain(
            "# branch.oid 1234567890abcdef\n"
            "# branch.head feat/ui\n"
            "# branch.ab +2 -1\n"
            "1 M. N... 100644 100644 100644 a b staged.txt\n"
            "1 .M N... 100644 100644 100644 a b mod.txt\n"
            "u UU N... 100644 100644 100644 100644 a b c conflict.txt\n"
            "? untracked.txt\n"
        )
        git_data = {
            "vcs": "git",
            "cwd": "/tmp/demo",
            "meta": git_meta,
            "sections": [
                {"title": "Status", "lines": ["On branch feat/ui", "modified: mod.txt"]},
                {"title": "Recent Commits", "lines": [f"* abc{i:04d} commit message {i}" for i in range(1, 11)]},
            ],
        }
        hdr = _plain(self.vp.format_header(git_data, 100))
        self.assertEqual(hdr, " git · feat/ui · ↑2 ↓1 · 1 conflicted · 1 staged · 1 modified · 1 untracked")

        # JJ header: change id, bookmark, conflict, counts
        jj_meta = self.vp.parse_jj_status(
            [
                "Working copy changes:",
                "A new.py",
                "M app.py",
                "Working copy  (@) : kqpwzmxy 1234abcd my-bm | (conflict) desc",
            ]
        )
        jj_hdr = _plain(self.vp.format_header({"vcs": "jj", "cwd": "/tmp/j", "meta": jj_meta, "sections": []}, 100))
        self.assertEqual(jj_hdr, " jj · kqpwzmxy · my-bm · conflict · 1 added · 1 modified")

        # Frame layout: exact height, header + blank line, divider, 2-line section spacer, dim footer + scroll range
        frame, off, total, vrows = self.vp.render_frame(
            git_data,
            width=80,
            height=12,
            scroll_offset=0,
            filter_mode=False,
            filter_query="",
        )
        self.assertEqual(len(frame), 12)
        self.assertEqual(off, 0)
        self.assertGreater(total, vrows)
        self.assertIn("git · feat/ui", _plain(frame[0]))
        self.assertEqual(frame[1], "")
        self.assertTrue(_plain(frame[2]).startswith(" ─── Status ─"))
        self.assertEqual(frame[-2], "")  # bottom breathing gap
        footer_plain = _plain(frame[-1])
        self.assertIn("q/Esc: close", footer_plain)
        self.assertIn(f"1-{vrows}/{total}", footer_plain)

        # Scrolling down advances slice and clamps at bottom
        frame_bot, off_bot, _, _ = self.vp.render_frame(
            git_data,
            width=80,
            height=12,
            scroll_offset=999,
            filter_mode=False,
            filter_query="",
        )
        self.assertEqual(off_bot, total - vrows)
        self.assertIn("commit message 10", "\n".join(_plain(ln) for ln in frame_bot))

        # Filtering narrows sections and renders agent-switcher-style filter bar / empty match state
        frame_flt, _, _, _ = self.vp.render_frame(
            git_data,
            width=80,
            height=14,
            scroll_offset=0,
            filter_mode=True,
            filter_query="message 7",
        )
        joined_flt = "\n".join(_plain(ln) for ln in frame_flt)
        self.assertIn("─── Recent Commits ─", joined_flt)
        self.assertNotIn("─── Status ─", joined_flt)
        self.assertIn("commit message 7", joined_flt)
        self.assertIn("/ message 7█", _plain(frame_flt[-1]))

        frame_none, _, _, _ = self.vp.render_frame(
            git_data,
            width=80,
            height=12,
            scroll_offset=0,
            filter_mode=False,
            filter_query="nonexistent_xyz",
        )
        self.assertIn("No lines match 'nonexistent_xyz'.", "\n".join(_plain(ln) for ln in frame_none))

        # Non-repo renders empty header and centered dim message
        non_repo = {"vcs": None, "cwd": "/tmp/plain", "meta": {}, "sections": []}
        frame_nr, _, _, _ = self.vp.render_frame(
            non_repo,
            width=80,
            height=12,
            scroll_offset=0,
            filter_mode=False,
            filter_query="",
        )
        self.assertEqual(frame_nr[0], "")
        self.assertIn("Not a jj or git repo: /tmp/plain", "\n".join(_plain(ln) for ln in frame_nr))
        self.assertIn("r: refresh · q/Esc: close", _plain(frame_nr[-1]))

    def test_dispatch_jj_git_unborn_and_non_repo(self) -> None:
        # 1. Git repo with 12 commits -> verifies header, dividers, and cap at 10 commits
        commits_12 = [f"popup-commit-{i:02d}" for i in range(1, 13)]
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=commits_12)
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        r_git = self._run_popup(repo, path=path_no_jj)
        self.assertEqual(r_git.returncode, 0, msg=r_git.stderr)
        plain_git = _plain(r_git.stdout)
        self.assertIn("git · main · clean", plain_git)
        self.assertIn("─── Status ─", plain_git)
        self.assertIn("─── Recent Commits ─", plain_git)
        for i in range(3, 13):
            self.assertIn(f"popup-commit-{i:02d}", plain_git)
        self.assertNotIn("popup-commit-01", plain_git)
        self.assertNotIn("popup-commit-02", plain_git)

        # Dirty working tree shows modified/untracked counts in header
        (repo / "file_0.txt").write_text("changed\n", encoding="utf-8")
        (repo / "new_untracked.txt").write_text("new\n", encoding="utf-8")
        r_dirty = self._run_popup(repo, path=path_no_jj)
        self.assertEqual(r_dirty.returncode, 0, msg=r_dirty.stderr)
        self.assertIn("1 modified · 1 untracked", _plain(r_dirty.stdout))

        # 2. Unborn git repo -> unborn header + (no commits yet)
        unborn = make_git_repo(self.iso.root / "unborn", self.iso, branch="main", commits=[])
        r_unborn = self._run_popup(unborn, path=path_no_jj)
        self.assertEqual(r_unborn.returncode, 0, msg=r_unborn.stderr)
        plain_unborn = _plain(r_unborn.stdout)
        self.assertIn("git · main · unborn", plain_unborn)
        self.assertIn("(no commits yet)", plain_unborn)

        # 3. Non-repo -> Not a jj or git repo
        plain = self.iso.root / "plain"
        plain.mkdir()
        r_plain = self._run_popup(plain, path=path_no_jj)
        self.assertEqual(r_plain.returncode, 0, msg=r_plain.stderr)
        self.assertIn(f"Not a jj or git repo: {plain}", _plain(r_plain.stdout))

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
                r_non_wt = self._run_popup(target_dir, path=path_no_jj)
                self.assertEqual(r_non_wt.returncode, 0, msg=r_non_wt.stderr)
                self.assertEqual(r_non_wt.stderr, "")
                out_plain = _plain(r_non_wt.stdout)
                self.assertIn(f"Not a jj or git repo: {target_dir}", out_plain)
                self.assertNotIn("─── Status ─", out_plain)
                self.assertNotIn("fatal:", out_plain.lower())

        # 5. Plain git repo with failing jj on PATH falls through to git cleanly
        self.iso.clear_calls()
        self.iso.add_dispatcher("jj", default={"stdout": "", "stderr": "Error: There is no jj repo\n", "rc": 1})
        r_fall = self._run_popup(repo)
        self.assertEqual(r_fall.returncode, 0, msg=r_fall.stderr)
        fall_plain = _plain(r_fall.stdout)
        self.assertIn("git · main", fall_plain)
        self.assertIn("popup-commit-12", fall_plain)
        self.assertNotIn("There is no jj repo", fall_plain)

        # 6. Colocated jj + git -> jj wins over git and captures jj stderr
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "jj",
            rules=[
                {"exact": ["root"], "stdout": str(repo) + "\n", "rc": 0},
                {"contains": ["status"], "stdout": "JJ_STATUS_OUT\n", "stderr": "JJ_STDERR_CAPTURED\n", "rc": 0},
                {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0},
            ],
        )
        r_jj = self._run_popup(repo)
        self.assertEqual(r_jj.returncode, 0, msg=r_jj.stderr)
        self.assertEqual(r_jj.stderr, "")
        jj_plain = _plain(r_jj.stdout)
        self.assertTrue(jj_plain.startswith(" jj"))
        self.assertIn("─── Status ─", jj_plain)
        self.assertIn("─── Recent Commits ─", jj_plain)
        self.assertIn("JJ_STATUS_OUT", jj_plain)
        self.assertIn("JJ_STDERR_CAPTURED", jj_plain)
        self.assertIn("JJ_LOG_OUT", jj_plain)

    @unittest.skipUnless(shutil.which("jj"), "jj not installed")
    def test_vcs_popup_real_jj_and_plain_git_with_real_jj_on_path(self) -> None:
        jj_repo = make_jj_repo(self.iso.root / "real_jj_popup", self.iso, colocate=False)
        subprocess.run(
            ["jj", "describe", "-m", "real jj popup commit"],
            cwd=str(jj_repo),
            env=self.iso.base_env(),
            check=True,
            capture_output=True,
        )
        r_jj = self._run_popup(jj_repo)
        self.assertEqual(r_jj.returncode, 0, msg=r_jj.stderr)
        jj_plain = _plain(r_jj.stdout)
        self.assertTrue(jj_plain.startswith(" jj · "))
        self.assertIn("─── Status ─", jj_plain)
        self.assertIn("─── Recent Commits ─", jj_plain)
        self.assertIn("real jj popup commit", jj_plain)
        self.assertNotIn(" git · ", jj_plain)

        # Plain git repo with real jj on PATH falls through to git
        git_repo = make_git_repo(self.iso.root / "plain_git_real_jj", self.iso, branch="main", commits=["real git msg"])
        r_git = self._run_popup(git_repo)
        self.assertEqual(r_git.returncode, 0, msg=r_git.stderr)
        git_plain = _plain(r_git.stdout)
        self.assertIn("git · main · clean", git_plain)
        self.assertIn("real git msg", git_plain)
        self.assertNotIn(" jj · ", git_plain)


if __name__ == "__main__":
    unittest.main()
