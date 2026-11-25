"""Unit tests for tmux/.config/tmux/scripts/status_quota.sh."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR

STATUS_QUOTA_SH = TMUX_SCRIPTS_DIR / "status_quota.sh"


def _install_bsd_stat_shim_if_linux(iso: IsolatedEnv) -> None:
    if sys.platform != "darwin":
        iso.add_script_shim(
            "stat",
            f"""#!{PYTHON}
import os, sys
if len(sys.argv) >= 4 and sys.argv[1] == "-f":
    st = os.stat(sys.argv[3])
    fmt = sys.argv[2]
    out = fmt.replace("%m", str(int(st.st_mtime))).replace("%z", str(st.st_size))
    print(out)
else:
    os.execv("/usr/bin/stat", sys.argv)
""",
        )


class TestStatusQuotaScript(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_quota_")
        self.addCleanup(self.iso.cleanup)
        _install_bsd_stat_shim_if_linux(self.iso)
        self.no_proc = str(self.iso.root / "no_proc")
        self.quota_state_dir = self.iso.state / "tmux-quota"
        self.quota_state_dir.mkdir(parents=True, exist_ok=True)

    def _mock_tmux(self, adapters: str, panes: str = "100 /dev/ttys001\n") -> None:
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@agent_adapters"], "stdout": adapters + ("\n" if adapters else ""), "rc": 0},
                {"prefix": ["list-panes"], "stdout": panes, "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )

    def _make_generic_quota_hook(
        self,
        name: str,
        state_file: Path,
        *,
        active: bool = True,
        setup_log: Path | None = None,
        setup_rc: int = 0,
    ) -> Path:
        adapter = self.iso.root / f"{name}.sh"
        adapter.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        hook = self.iso.root / f"{name}_quota.sh"
        log_line = f'printf "%s|%s\\n" "$1" "$TMUX_CONF_DIR" >> "{setup_log}"' if setup_log else ":"
        hook.write_text(
            f"""#!/usr/bin/env bash
case "$1" in
  setup)
    {log_line}
    exit {setup_rc}
    ;;
  active)
    exit {0 if active else 1}
    ;;
  state)
    printf '%s\\n' "{state_file}"
    ;;
esac
""",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        return adapter

    def _run(
        self,
        args: list[str] | None = None,
        *,
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ):
        env = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(STATUS_QUOTA_SH, args or [], extra_env=env, path=path)

    def test_fast_exits_and_setup_mode(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        # Empty @agent_adapters -> exit 0, no list-panes, no ps
        self._mock_tmux("")
        res = self._run()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")
        self.assertEqual(self.iso.read_calls("ps"), [])

        # --setup deduplicates hooks, runs under tmux_with_lock, skips list-panes/cache, tolerates hook failure
        setup_log = self.iso.root / "setup.log"
        a1 = self._make_generic_quota_hook("alpha", self.iso.root / "a.json", setup_log=setup_log, setup_rc=1)
        a2 = self._make_generic_quota_hook("beta", self.iso.root / "b.json", setup_log=setup_log, setup_rc=0)
        self.iso.clear_calls()
        self._mock_tmux(f"{a1} {a1} {a2}")
        res_setup = self._run(["--setup"])
        self.assertEqual(res_setup.returncode, 0)
        self.assertEqual(res_setup.stdout, "")
        lines = setup_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(ln.startswith("setup|") for ln in lines))
        self.assertFalse((self.iso.cache / "tmux-quota" / "chip.cache").exists())
        self.assertTrue(any((self.iso.state / "tmux-locks").glob("*.lock")))
        self.assertFalse(any(c["argv"][0] == "list-panes" for c in self.iso.read_calls("tmux")))

    def test_aggregation_sorting_top3_colors_clamping_and_multi_agent(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        sf1 = self.iso.root / "one.json"
        sf2 = self.iso.root / "two.json"
        future = int(time.time()) + 3600
        sf1.write_text(
            json.dumps(
                {
                    "label": "AGY",
                    "buckets": {
                        "w1": {"group": "3P", "remaining": 80, "resets_at": future},
                        "w2": {"group": "3P", "remaining": 24.4, "resets_at": future},  # min -> 24% (<25 red)
                        "w3": {"group": "MID", "remaining": 49.4, "resets_at": future},  # 49% (<50 yellow)
                        "w4": {"group": "OK", "remaining": 49.5, "resets_at": future},  # banker's round -> 50% (green)
                        "w5": {"group": "HI", "remaining": 140},  # clamped 100%, dropped by top-3
                        "w6": {"group": "EX", "remaining": 85},  # dropped by top-3
                    },
                }
            ),
            encoding="utf-8",
        )
        sf2.write_text(
            json.dumps(
                {
                    "label": "CL#1\x1b",
                    "buckets": {
                        "neg": {"group": "LO#A\x07", "remaining": -15},  # clamped 0%
                        "b": {"group": "BB", "remaining": 25},  # 25% yellow
                    },
                }
            ),
            encoding="utf-8",
        )
        a1 = self._make_generic_quota_hook("one", sf1, active=True)
        a_off = self._make_generic_quota_hook("off", sf2, active=False)
        a2 = self._make_generic_quota_hook("two", sf2, active=True)
        self._mock_tmux(f"{a1} {a_off} {a2}")

        res = self._run()
        self.assertEqual(res.returncode, 0)
        expected = (
            "#[default]#[bg=#751f2b,fg=#f5f2eb] AGY:"
            "#[fg=#ffa39e] 3P 24% "
            "#[fg=#ffd66b] MID 49% "
            "#[fg=#f5f2eb] OK 50% "
            "#[default]#[bg=#751f2b,fg=#f5f2eb] CL##1:"
            "#[fg=#ffa39e] LO##A 0% "
            "#[fg=#ffd66b] BB 25% "
            "#[default]\n"
        )
        self.assertEqual(res.stdout, expected)

    def test_inlined_claude_and_agy_quota_active_detection(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/claude\n",
                "rc": 0,
            },
        )
        (self.quota_state_dir / "claude.json").write_text(
            json.dumps({"label": "CL", "buckets": {"5h": {"group": "5H", "remaining": 62}}}),
            encoding="utf-8",
        )
        (self.quota_state_dir / "agy.json").write_text(
            json.dumps({"label": "AGY", "buckets": {"g": {"group": "GEM", "remaining": 10}}}),
            encoding="utf-8",
        )
        # Create readable companion *_quota.sh placeholders
        c_ad = self.iso.root / "claude.sh"
        c_ad.write_text("", encoding="utf-8")
        (self.iso.root / "claude_quota.sh").write_text("", encoding="utf-8")
        a_ad = self.iso.root / "agy.sh"
        a_ad.write_text("", encoding="utf-8")
        (self.iso.root / "agy_quota.sh").write_text("", encoding="utf-8")

        self._mock_tmux(f"{c_ad} {a_ad}", panes="100 /dev/ttys001\n")
        res = self._run()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] CL:#[fg=#f5f2eb] 5H 62% #[default]\n")

    def test_resets_at_expiry_and_zero_sleep_cache_invalidation(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        sf = self.iso.root / "q.json"
        past = int(time.time()) - 30
        future = int(time.time()) + 1800
        sf.write_text(
            json.dumps(
                {
                    "label": "Q",
                    "buckets": {
                        "expired": {"group": "EXP", "remaining": 5, "resets_at": past},
                        "active": {"group": "ACT", "remaining": 40, "resets_at": future},
                    },
                }
            ),
            encoding="utf-8",
        )
        a = self._make_generic_quota_hook("q", sf, active=True)
        self._mock_tmux(str(a))

        # Run 1: expired bucket clamped to 100%, future resets_at recorded in chip.cache
        res1 = self._run()
        self.assertEqual(res1.returncode, 0)
        self.assertEqual(
            res1.stdout,
            "#[default]#[bg=#805314,fg=#f5f2eb] Q:#[fg=#ffd66b] ACT 40% #[fg=#f5f2eb] EXP 100% #[default]\n",
        )
        cache_file = self.iso.cache / "tmux-quota" / "chip.cache"
        cache_lines = cache_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(cache_lines[1], str(future))

        # Run 2 (CACHE HIT): hide python3 completely -> must still emit exact cached chip!
        no_py_path = self.iso.make_restricted_path(exclude={"python3"})
        res2 = self._run(path=no_py_path)
        self.assertEqual(res2.returncode, 0)
        self.assertEqual(res2.stdout, res1.stdout)

        # Run 3 (CACHE MISS via mtime change): update file & bump mtime
        sf.write_text(
            json.dumps({"label": "Q", "buckets": {"active": {"group": "ACT", "remaining": 88}}}),
            encoding="utf-8",
        )
        st = sf.stat()
        os.utime(sf, (st.st_atime + 5, st.st_mtime + 5))
        res3 = self._run()
        self.assertEqual(res3.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] Q:#[fg=#f5f2eb] ACT 88% #[default]\n")

        # Run 4 (CACHE MISS via expired next_reset in cache_file)
        cl = cache_file.read_text(encoding="utf-8").splitlines()
        cache_file.write_text(f"{cl[0]}\n{int(time.time()) - 5}\nSTALE_CHIP\n", encoding="utf-8")
        res4 = self._run()
        self.assertEqual(res4.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] Q:#[fg=#f5f2eb] ACT 88% #[default]\n")

    def test_malformed_json_negative_cache_and_missing_python(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        bad = self.iso.root / "bad.json"
        bad.write_text("{not valid json", encoding="utf-8")
        bools = self.iso.root / "bools.json"
        bools.write_text(
            json.dumps(
                {
                    "label": "B",
                    "buckets": {
                        "x": {"group": "G", "remaining": True},  # bool must be ignored
                        "y": {"group": "  \x07 ", "remaining": 10},  # empty after ctrl strip
                    },
                }
            ),
            encoding="utf-8",
        )
        good = self.iso.root / "good.json"
        good.write_text(
            json.dumps({"label": "OK", "buckets": {"a": {"group": "G", "remaining": 75, "resets_at": True}}}),
            encoding="utf-8",
        )

        # Bad + bools + good: bad entries skipped, good still renders
        a_bad = self._make_generic_quota_hook("bad", bad, active=True)
        a_bool = self._make_generic_quota_hook("bools", bools, active=True)
        a_good = self._make_generic_quota_hook("good", good, active=True)
        self._mock_tmux(f"{a_bad} {a_bool} {a_good}")
        res = self._run()
        self.assertEqual(res.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] OK:#[fg=#f5f2eb] G 75% #[default]\n")

        # Only bad active -> negative cached empty output; cache hit skips python3
        self._mock_tmux(str(a_bad))
        res_empty = self._run()
        self.assertEqual(res_empty.returncode, 0)
        self.assertEqual(res_empty.stdout, "")
        no_py_path = self.iso.make_restricted_path(exclude={"python3"})
        self.assertEqual(self._run(path=no_py_path).stdout, "")

        # Missing python3 on cache miss -> exits 0 silently
        (self.iso.cache / "tmux-quota" / "chip.cache").unlink()
        self._mock_tmux(str(a_good))
        res_nopy = self._run(path=no_py_path)
        self.assertEqual(res_nopy.returncode, 0)
        self.assertEqual(res_nopy.stdout, "")


if __name__ == "__main__":
    unittest.main()
