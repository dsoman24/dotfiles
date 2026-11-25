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

        # Detached HEAD (runs git log even when width < 100)
        det = make_git_repo(self.iso.root / "det", self.iso, branch="main", commits=["detached msg"])
        subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=str(det), env=self.iso.base_env(), check=True, capture_output=True)
        short_hash = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(det), env=self.iso.base_env(), text=True
        ).strip()
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/x", "140"], cwd=det).stdout, f"{short_hash} (detached msg)\n")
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

        # >=140 and invalid/missing width default to 150
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/very/long/project/path/name", "140"], cwd=plain).stdout, "~/very/long/project/path/name\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b", "notanumber"], cwd=plain).stdout, "~/a/b\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, ["~/a/b", "-5"], cwd=plain).stdout, "~/a/b\n")

        # 100..139: <=25 unchanged, >25 -> ... + last 22 chars
        p25 = "x" * 25
        p26 = "abcd" + "1234567890123456789012"
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, [p25, "100"], cwd=plain).stdout, f"{p25}\n")
        self.assertEqual(self.iso.run_bash(STATUS_VCS_SH, [p26, "139"], cwd=plain).stdout, "...1234567890123456789012\n")

        # <100: ~ and / verbatim; trailing slash stripped; /// fallback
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

        # Colocated repo: uses jj normally, falls back to git when jj absent
        colo = make_jj_repo(self.iso.root / "colo", self.iso, colocate=True)
        subprocess.run(["git", "checkout", "-b", "colo-main"], cwd=str(colo), env=env, check=True, capture_output=True)
        (colo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=str(colo), env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "colo git msg"], cwd=str(colo), env=env, check=True, capture_output=True)
        no_jj_path = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"}, prepend_shims=False)
        out_fb = self.iso.run_bash(STATUS_VCS_SH, ["~/colo", "150"], cwd=colo, path=no_jj_path).stdout
        self.assertEqual(out_fb, "colo-main (colo git msg)\n")


class TestVcsPopup(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_popup_")
        self.addCleanup(self.iso.cleanup)

    def test_dispatch_jj_git_unborn_and_non_repo_with_less_mouse_probe(self) -> None:
        # Fake less supporting --mouse that echoes stdin to stdout
        self.iso.add_dispatcher(
            "less",
            rules=[{"exact": ["--help"], "stdout": "Usage: less [--mouse]\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
            log_stdin=True,
        )

        # 1. Git repo with commits (hide jj so git branch runs even if jj installed)
        repo = make_git_repo(self.iso.root / "g", self.iso, branch="main", commits=["popup commit"])
        path_no_jj = self.iso.make_restricted_path(exclude={"jj"}, extra_tools={"git"})
        r_git = self.iso.run_bash(VCS_POPUP_SH, cwd=repo, path=path_no_jj)
        self.assertEqual(r_git.returncode, 0)
        less_calls = self.iso.read_calls("less")
        self.assertEqual(less_calls[0]["argv"], ["--help"])
        self.assertIn("--mouse", less_calls[1]["argv"])
        self.assertIn("--wheel-lines=3", less_calls[1]["argv"])
        self.assertIn("=== Git Status ===", less_calls[1]["stdin"])
        self.assertIn("popup commit", less_calls[1]["stdin"])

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

        # 4. Colocated jj + git -> jj wins over git, and less WITHOUT --mouse omits --mouse flag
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
                {"contains": ["status"], "stdout": "JJ_STATUS_OUT\n", "rc": 0},
                {"contains": ["log"], "stdout": "JJ_LOG_OUT\n", "rc": 0},
            ],
        )
        self.iso.run_bash(VCS_POPUP_SH, cwd=repo)
        lcalls = self.iso.read_calls("less")
        self.assertNotIn("--mouse", lcalls[1]["argv"])
        self.assertIn("=== Jujutsu Status ===", lcalls[1]["stdin"])
        self.assertIn("JJ_STATUS_OUT", lcalls[1]["stdin"])
        self.assertIn("JJ_LOG_OUT", lcalls[1]["stdin"])

    def test_no_less_fallback_renders_to_stdout(self) -> None:
        plain = self.iso.root / "plain2"
        plain.mkdir()
        path_no_less = self.iso.make_restricted_path(exclude={"less", "jj", "git"}, prepend_shims=False)
        res = self.iso.run_bash(VCS_POPUP_SH, cwd=plain, path=path_no_less, stdin="\n")
        self.assertEqual(res.returncode, 0)
        self.assertIn(f"Not a jj or git repo: {plain}", res.stdout)


if __name__ == "__main__":
    unittest.main()
