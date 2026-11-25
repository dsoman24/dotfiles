"""Unit tests for tmux/.config/tmux/scripts/status_quota.sh."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, PYTHON, TMUX_DIR, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import make_fake_procfs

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
        log_line = f'printf "%s|%s|%s\\n" "$(basename "$0")" "$1" "$TMUX_CONF_DIR" >> "{setup_log}"' if setup_log else ":"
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
        self.assertEqual(
            lines,
            [
                f"alpha_quota.sh|setup|{TMUX_DIR}",
                f"beta_quota.sh|setup|{TMUX_DIR}",
            ],
        )
        self.assertFalse((self.iso.cache / "tmux-quota" / "chip.cache").exists())
        self.assertTrue(any((self.iso.state / "tmux-locks").glob("*.lock")))
        self.assertFalse(any(c["argv"][0] == "list-panes" for c in self.iso.read_calls("tmux")))

        # Zero readable *_quota.sh companions -> exit 0, no list-panes, no ps
        no_hook = self.iso.root / "plain.sh"
        no_hook.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        self.iso.clear_calls()
        self._mock_tmux(str(no_hook))
        res_nh = self._run()
        self.assertEqual(res_nh.returncode, 0)
        self.assertEqual(res_nh.stdout, "")
        self.assertFalse(any(c["argv"][0] == "list-panes" for c in self.iso.read_calls("tmux")))
        self.assertEqual(self.iso.read_calls("ps"), [])

        # Empty panes / blank pane lines -> exit 0, no ps
        for panes_val in ("", "   \n\n"):
            self.iso.clear_calls()
            self._mock_tmux(str(a1), panes=panes_val)
            res_ep = self._run()
            self.assertEqual(res_ep.returncode, 0)
            self.assertEqual(res_ep.stdout, "")
            self.assertEqual(self.iso.read_calls("ps"), [])

        # All hooks inactive -> exit 0 silently; active hook with missing state file -> exit 0 silently
        a_inact = self._make_generic_quota_hook("inact", self.iso.root / "x.json", active=False)
        a_miss = self._make_generic_quota_hook("miss", self.iso.root / "does_not_exist.json", active=True)
        self._mock_tmux(f"{a_inact} {a_miss}")
        res_none = self._run()
        self.assertEqual(res_none.returncode, 0)
        self.assertEqual(res_none.stdout, "")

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

    def test_corrupt_truncated_cache_size_active_set_and_reset_boundary(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        sf1 = self.iso.root / "s1.json"
        sf2 = self.iso.root / "s2.json"
        sf1.write_text(json.dumps({"label": "A", "buckets": {"x": {"group": "G", "remaining": 70}}}), encoding="utf-8")
        sf2.write_text(json.dumps({"label": "B", "buckets": {"x": {"group": "H", "remaining": 30}}}), encoding="utf-8")
        a1 = self._make_generic_quota_hook("s1", sf1, active=True)
        a2 = self._make_generic_quota_hook("s2", sf2, active=True)
        self._mock_tmux(str(a1))

        expected_a = "#[default]#[bg=#1f7455,fg=#f5f2eb] A:#[fg=#f5f2eb] G 70% #[default]\n"
        res1 = self._run()
        self.assertEqual(res1.returncode, 0)
        self.assertEqual(res1.stdout, expected_a)

        cache_file = self.iso.cache / "tmux-quota" / "chip.cache"
        cached_key = cache_file.read_text(encoding="utf-8").splitlines()[0]

        # 1. Regression: corrupt ("corrupt", "<key>\ncorrupt\nSTALE\n") and truncated (1-line) chip.cache recompute
        for bad_cache in ("corrupt\n", f"{cached_key}\ncorrupt\nSTALE_CHIP\n", f"{cached_key}\n"):
            cache_file.write_text(bad_cache, encoding="utf-8")
            r_rec = self._run()
            self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
            self.assertEqual(r_rec.stdout, expected_a, f"failed on bad_cache={bad_cache!r}")
            cl = cache_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(cl[0], cached_key)
            self.assertEqual(cl[1], "0")

        # 2. Size-change invalidation with IDENTICAL st_mtime (os.utime)
        orig_st = sf1.stat()
        new_payload = json.dumps({"label": "A", "buckets": {"x": {"group": "G", "remaining": 15}}}) + "     "
        self.assertNotEqual(len(new_payload), orig_st.st_size)
        sf1.write_text(new_payload, encoding="utf-8")
        os.utime(sf1, (orig_st.st_atime, orig_st.st_mtime))
        res_sz = self._run()
        expected_a_low = "#[default]#[bg=#751f2b,fg=#f5f2eb] A:#[fg=#ffa39e] G 15% #[default]\n"
        self.assertEqual(res_sz.stdout, expected_a_low)

        # 3. Active-set change invalidation (add a2, then switch to a2 only)
        self._mock_tmux(f"{a1} {a2}")
        res_both = self._run()
        self.assertEqual(
            res_both.stdout,
            "#[default]#[bg=#751f2b,fg=#f5f2eb] A:#[fg=#ffa39e] G 15% "
            "#[default]#[bg=#805314,fg=#f5f2eb] B:#[fg=#ffd66b] H 30% #[default]\n",
        )
        self._mock_tmux(str(a2))
        res_b = self._run()
        self.assertEqual(res_b.stdout, "#[default]#[bg=#805314,fg=#f5f2eb] B:#[fg=#ffd66b] H 30% #[default]\n")

        # 4. now == next_reset boundary (T - 1 hits cache; T misses and recomputes)
        key_b = cache_file.read_text(encoding="utf-8").splitlines()[0]
        boundary_t = int(time.time()) + 500
        cache_file.write_text(f"{key_b}\n{boundary_t}\nSTALE_BOUNDARY\n", encoding="utf-8")

        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{boundary_t - 1}\n", "rc": 0}])
        self.assertEqual(self._run().stdout, "STALE_BOUNDARY\n")

        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{boundary_t}\n", "rc": 0}])
        self.assertEqual(self._run().stdout, "#[default]#[bg=#805314,fg=#f5f2eb] B:#[fg=#ffd66b] H 30% #[default]\n")

    def test_agy_active_multi_pane_dedup_linux_sig_generic_contract_and_xdg(self) -> None:
        # 1. Positive agy_quota.sh active detection + multi-pane TTY dedup + _any_pane_matches (i > 0)
        (self.quota_state_dir / "agy.json").write_text(
            json.dumps({"label": "AGY", "buckets": {"g": {"group": "GEM", "remaining": 18}}}),
            encoding="utf-8",
        )
        a_ad = self.iso.root / "agy.sh"
        a_ad.write_text("", encoding="utf-8")
        (self.iso.root / "agy_quota.sh").write_text("", encoding="utf-8")

        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 100 ttys001 -zsh",
                        "101 1 101 101 ttys001 -zsh",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 /usr/local/bin/agy",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        panes_multi = "100 /dev/ttys001\n101 /dev/ttys001\n200 /dev/ttys002\n"
        self._mock_tmux(str(a_ad), panes=panes_multi)
        res_agy = self._run()
        self.assertEqual(res_agy.returncode, 0, res_agy.stderr)
        self.assertEqual(res_agy.stdout, "#[default]#[bg=#751f2b,fg=#f5f2eb] AGY:#[fg=#ffa39e] GEM 18% #[default]\n")
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])

        # 2. Generic hook stdin + TMUX_PROC_SNAPSHOT + TMUX_CONF_DIR contract
        contract_log = self.iso.root / "contract.log"
        custom_sf = self.iso.root / "custom.json"
        custom_sf.write_text(json.dumps({"label": "CU", "buckets": {"x": {"group": "X", "remaining": 55}}}), encoding="utf-8")
        custom_ad = self.iso.root / "custom.sh"
        custom_ad.write_text("", encoding="utf-8")
        custom_hook = self.iso.root / "custom_quota.sh"
        custom_hook.write_text(
            f"""#!/usr/bin/env bash
case "$1" in
  active)
    printf 'CONF=%s\\nSNAP=%s\\nSTDIN_BEGIN\\n' "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+NONEMPTY}}" > "{contract_log}"
    cat >> "{contract_log}"
    exit 0
    ;;
  state)
    printf '%s\\n' "{custom_sf}"
    ;;
esac
""",
            encoding="utf-8",
        )
        custom_hook.chmod(0o755)
        self._mock_tmux(str(custom_ad), panes=panes_multi)
        res_c = self._run()
        self.assertEqual(res_c.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] CU:#[fg=#f5f2eb] X 55% #[default]\n")
        clog = contract_log.read_text(encoding="utf-8")
        self.assertIn(f"CONF={TMUX_DIR}\n", clog)
        self.assertIn("SNAP=NONEMPTY\n", clog)
        self.assertIn("STDIN_BEGIN\n100 /dev/ttys001\n101 /dev/ttys001\n200 /dev/ttys002\n", clog)

        # 3. Linux _file_sig (`stat -c '%Y:%s'`) via fake procfs + GNU stat shim
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 300, "ppid": 1, "pgrp": 300, "tty_nr": 34817, "tpgid": 301, "cmdline": ["zsh"], "children": [301]},
                {"pid": 301, "ppid": 300, "pgrp": 301, "tty_nr": 34817, "tpgid": 301, "cmdline": ["agy"]},
            ],
        )
        stat_log = self.iso.root / "quota_stat.log"
        self.iso.add_script_shim(
            "stat",
            f"""#!{PYTHON}
import os, sys
with open({str(stat_log)!r}, "a", encoding="utf-8") as lf:
    lf.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:4] == ["-L", "-c", "%t %T"] and sys.argv[4] == "/dev/pts/1":
    print("88 1")
elif len(sys.argv) >= 4 and sys.argv[1] == "-c" and sys.argv[2] == "%Y:%s":
    st = os.stat(sys.argv[3])
    print(f"{{int(st.st_mtime)}}:{{st.st_size}}")
else:
    sys.exit(1)
""",
        )
        self._mock_tmux(str(a_ad), panes="300 /dev/pts/1\n")
        res_lin = self._run(extra_env={"TMUX_PROC_ROOT": str(proc_dir)})
        self.assertEqual(res_lin.returncode, 0, res_lin.stderr)
        self.assertEqual(res_lin.stdout, "#[default]#[bg=#751f2b,fg=#f5f2eb] AGY:#[fg=#ffa39e] GEM 18% #[default]\n")
        self.assertIn(f"-c %Y:%s {self.quota_state_dir / 'agy.json'}", stat_log.read_text(encoding="utf-8"))

        # 4. Unset XDG defaults (`XDG_STATE_HOME=None`, `XDG_CACHE_HOME=None`)
        (self.iso.bin_dir / "stat").unlink(missing_ok=True)
        _install_bsd_stat_shim_if_linux(self.iso)
        default_state = self.iso.home / ".local" / "state" / "tmux-quota" / "agy.json"
        default_state.parent.mkdir(parents=True, exist_ok=True)
        default_state.write_text(
            json.dumps({"label": "AGY", "buckets": {"g": {"group": "HOME", "remaining": 91}}}),
            encoding="utf-8",
        )
        self._mock_tmux(str(a_ad), panes=panes_multi)
        res_xdg = self._run(extra_env={"XDG_STATE_HOME": None, "XDG_CACHE_HOME": None})
        self.assertEqual(res_xdg.returncode, 0, res_xdg.stderr)
        self.assertEqual(res_xdg.stdout, "#[default]#[bg=#1f7455,fg=#f5f2eb] AGY:#[fg=#f5f2eb] HOME 91% #[default]\n")
        self.assertTrue((self.iso.home / ".cache" / "tmux-quota" / "chip.cache").is_file())

    def test_renderer_min_reset_tie_breaking_and_malformed_shapes(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        future = int(time.time()) + 3600
        earlier = future + 600
        later = future + 7200

        # Multi-resets_at min selection (larger first, smaller second) + tie-breaking sort (24.1 vs 24.4, AA vs BB)
        sf_tie = self.iso.root / "tie.json"
        sf_tie.write_text(
            json.dumps(
                {
                    "label": "TIE",
                    "buckets": {
                        "larger_reset": {"group": "A0", "remaining": 24.4, "resets_at": later},
                        "tie_bb": {"group": "BB", "remaining": 24.1, "resets_at": earlier},
                        "tie_aa": {"group": "AA", "remaining": 24.1},
                        "non_dict_bucket": "ignored",
                        "string_rem": {"group": "STR", "remaining": "5"},
                    },
                }
            ),
            encoding="utf-8",
        )
        sf_list_root = self.iso.root / "list_root.json"
        sf_list_root.write_text("[1, 2, 3]", encoding="utf-8")
        sf_bad_buckets = self.iso.root / "bad_buckets.json"
        sf_bad_buckets.write_text(json.dumps({"label": "NB", "buckets": ["not", "dict"]}), encoding="utf-8")
        sf_empty_label = self.iso.root / "empty_label.json"
        sf_empty_label.write_text(json.dumps({"label": "  \x07 ", "buckets": {"a": {"group": "G", "remaining": 10}}}), encoding="utf-8")

        hooks = [
            self._make_generic_quota_hook("lroot", sf_list_root, active=True),
            self._make_generic_quota_hook("bbuck", sf_bad_buckets, active=True),
            self._make_generic_quota_hook("elabel", sf_empty_label, active=True),
            self._make_generic_quota_hook("tie", sf_tie, active=True),
        ]
        self._mock_tmux(" ".join(str(h) for h in hooks))
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stderr)
        # Order: (24, 24.1, "AA") < (24, 24.1, "BB") < (24, 24.4, "A0"); non-dict / string-rem / bad files ignored
        self.assertEqual(
            res.stdout,
            "#[default]#[bg=#751f2b,fg=#f5f2eb] TIE:"
            "#[fg=#ffa39e] AA 24% "
            "#[fg=#ffa39e] BB 24% "
            "#[fg=#ffa39e] A0 24% "
            "#[default]\n",
        )
        # Min future resets_at selected even when larger appeared first!
        cache_lines = (self.iso.cache / "tmux-quota" / "chip.cache").read_text(encoding="utf-8").splitlines()
        self.assertEqual(cache_lines[1], str(earlier))


if __name__ == "__main__":
    unittest.main()
