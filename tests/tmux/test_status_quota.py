"""Unit tests for tmux/.config/tmux/scripts/status_quota.sh."""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.common import PYTHON, TMUX_DIR, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import TmuxIsoTestCase, install_bsd_stat_shim_if_linux, make_fake_procfs

STATUS_QUOTA_SH = TMUX_SCRIPTS_DIR / "status_quota.sh"


class TestStatusQuotaScript(TmuxIsoTestCase):
    iso_prefix = "tmux_quota_"
    use_bsd_stat_shim = True

    def setUp(self) -> None:
        super().setUp()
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

    def _make_quota_hook(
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
  setup) {log_line}; exit {setup_rc} ;;
  active) exit {0 if active else 1} ;;
  state) printf '%s\\n' "{state_file}" ;;
esac
""",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        return adapter

    def _run_sq(self, args: list[str] | None = None, *, extra_env: dict[str, str | None] | None = None, path: str | None = None):
        return self.run_sh(STATUS_QUOTA_SH, args or [], extra_env=extra_env, path=path)

    def test_fast_exits_and_setup_mode(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self._mock_tmux("")
        res = self._run_sq()
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(self.iso.read_calls("ps"), [])

        setup_log = self.iso.root / "setup.log"
        a1 = self._make_quota_hook("alpha", self.iso.root / "a.json", setup_log=setup_log, setup_rc=1)
        a2 = self._make_quota_hook("beta", self.iso.root / "b.json", setup_log=setup_log, setup_rc=0)
        self.iso.clear_calls()
        self._mock_tmux(f"{a1} {a1} {a2}")
        res_setup = self._run_sq(["--setup"])
        self.assertEqual((res_setup.returncode, res_setup.stdout), (0, ""))
        self.assertEqual(setup_log.read_text(encoding="utf-8").splitlines(), [f"alpha_quota.sh|setup|{TMUX_DIR}", f"beta_quota.sh|setup|{TMUX_DIR}"])
        self.assertFalse((self.iso.cache / "tmux-quota" / "chip.cache").exists())
        self.assertTrue(any((self.iso.state / "tmux-locks").glob("*.lock")))
        self.assertFalse(any(c["argv"][0] == "list-panes" for c in self.iso.read_calls("tmux")))

        no_hook = self.iso.root / "plain.sh"
        no_hook.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        self.iso.clear_calls()
        self._mock_tmux(str(no_hook))
        self.assertEqual((self._run_sq().stdout, self.iso.read_calls("ps")), ("", []))

        for panes_val in ("", "   \n\n"):
            self.iso.clear_calls()
            self._mock_tmux(str(a1), panes=panes_val)
            self.assertEqual((self._run_sq().stdout, self.iso.read_calls("ps")), ("", []))

        a_inact = self._make_quota_hook("inact", self.iso.root / "x.json", active=False)
        a_miss = self._make_quota_hook("miss", self.iso.root / "does_not_exist.json", active=True)
        self._mock_tmux(f"{a_inact} {a_miss}")
        self.assertEqual(self._run_sq().stdout, "")

    def test_aggregation_sorting_top3_colors_clamping_and_multi_agent(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        sf1, sf2 = self.iso.root / "one.json", self.iso.root / "two.json"
        future = int(time.time()) + 3600
        sf1.write_text(
            json.dumps(
                {
                    "label": "AGY",
                    "buckets": {
                        "w1": {"group": "3P", "remaining": 80, "resets_at": future},
                        "w2": {"group": "3P", "remaining": 24.4, "resets_at": future},
                        "w3": {"group": "MID", "remaining": 49.4, "resets_at": future},
                        "w4": {"group": "OK", "remaining": 49.5, "resets_at": future},
                        "w5": {"group": "HI", "remaining": 140},
                        "w6": {"group": "EX", "remaining": 85},
                    },
                }
            ),
            encoding="utf-8",
        )
        sf2.write_text(
            json.dumps({"label": "CL#1\x1b", "buckets": {"neg": {"group": "LO#A\x07", "remaining": -15}, "b": {"group": "BB", "remaining": 25}}}),
            encoding="utf-8",
        )
        a1 = self._make_quota_hook("one", sf1, active=True)
        a_off = self._make_quota_hook("off", sf2, active=False)
        a2 = self._make_quota_hook("two", sf2, active=True)
        self._mock_tmux(f"{a1} {a_off} {a2}")
        res = self._run_sq()
        self.assertEqual(
            res.stdout,
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] AGY:"
            "#[#{E:@quota_chip_crit_fg}] 3P 24% #[#{E:@quota_chip_warn_fg}] MID 49% #[#{E:@quota_chip_ok_fg}] OK 50% "
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] CL##1:"
            "#[#{E:@quota_chip_crit_fg}] LO##A 0% #[#{E:@quota_chip_warn_fg}] BB 25% #[default]\n",
        )

    def test_inlined_claude_and_agy_quota_active_detection(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/claude\n", "rc": 0})
        (self.quota_state_dir / "claude.json").write_text(json.dumps({"label": "CL", "buckets": {"5h": {"group": "5H", "remaining": 62}}}), encoding="utf-8")
        (self.quota_state_dir / "agy.json").write_text(json.dumps({"label": "AGY", "buckets": {"g": {"group": "GEM", "remaining": 10}}}), encoding="utf-8")
        for name in ("claude.sh", "claude_quota.sh", "agy.sh", "agy_quota.sh"):
            (self.iso.root / name).write_text("", encoding="utf-8")
        self._mock_tmux(f"{self.iso.root / 'claude.sh'} {self.iso.root / 'agy.sh'}", panes="100 /dev/ttys001\n")
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] CL:#[#{E:@quota_chip_ok_fg}] 5H 62% #[default]\n",
        )

    def test_cache_invalidation_resets_boundary_and_corrupt_recovery(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        sf1 = self.iso.root / "s1.json"
        sf2 = self.iso.root / "s2.json"
        now_t = int(time.time())
        past = now_t - 30
        boundary_t = now_t + 1800
        sf1.write_text(
            json.dumps(
                {
                    "label": "A",
                    "buckets": {
                        "expired": {"group": "EXP", "remaining": 5, "resets_at": past},
                        "active": {"group": "ACT", "remaining": 40, "resets_at": boundary_t},
                    },
                }
            ),
            encoding="utf-8",
        )
        sf2.write_text(json.dumps({"label": "B", "buckets": {"x": {"group": "H", "remaining": 30}}}), encoding="utf-8")
        a1 = self._make_quota_hook("s1", sf1, active=True)
        a2 = self._make_quota_hook("s2", sf2, active=True)
        self._mock_tmux(str(a1))

        # Run 1: expired bucket clamped to 100%, future active stays 40%
        res1 = self._run_sq()
        expected1 = (
            "#[default]#[#{E:@quota_chip_warn_bg}]#[#{E:@quota_chip_ok_fg}] A:"
            "#[#{E:@quota_chip_warn_fg}] ACT 40% #[#{E:@quota_chip_ok_fg}] EXP 100% #[default]\n"
        )
        self.assertEqual(res1.stdout, expected1)

        # Cache hit at boundary_t - 1 skips python3 completely
        no_py_path = self.iso.make_restricted_path(exclude={"python3"})
        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{boundary_t - 1}\n", "rc": 0}])
        self.assertEqual(self._run_sq(path=no_py_path).stdout, expected1)

        # At now == boundary_t, cache misses (so without python3 it cannot serve stale cache; with python3 it recomputes)
        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{boundary_t}\n", "rc": 0}])
        self.assertEqual(self._run_sq(path=no_py_path).stdout, "")
        self.assertEqual(self._run_sq().stdout, expected1)
        (self.iso.bin_dir / "date").unlink(missing_ok=True)

        # Corrupt / truncated chip.cache recovers cleanly
        cache_file = self.iso.cache / "tmux-quota" / "chip.cache"
        for bad_cache in ("corrupt\n", "only_key\ncorrupt\nSTALE\n", "only_key\n"):
            cache_file.write_text(bad_cache, encoding="utf-8")
            self.assertEqual(self._run_sq().stdout, expected1)

        # mtime change invalidates cache
        sf1.write_text(json.dumps({"label": "A", "buckets": {"x": {"group": "G", "remaining": 88}}}), encoding="utf-8")
        st = sf1.stat()
        os.utime(sf1, (st.st_atime + 5, st.st_mtime + 5))
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] A:#[#{E:@quota_chip_ok_fg}] G 88% #[default]\n",
        )

        # Size-change invalidation with IDENTICAL st_mtime
        orig_st = sf1.stat()
        new_payload = json.dumps({"label": "A", "buckets": {"x": {"group": "G", "remaining": 15}}}) + "     "
        self.assertNotEqual(len(new_payload), orig_st.st_size)
        sf1.write_text(new_payload, encoding="utf-8")
        os.utime(sf1, (orig_st.st_atime, orig_st.st_mtime))
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] A:#[#{E:@quota_chip_crit_fg}] G 15% #[default]\n",
        )

        # Active-set change invalidates cache
        self._mock_tmux(f"{a1} {a2}")
        self.assertIn("B:", self._run_sq().stdout)
        self._mock_tmux(str(a2))
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_warn_bg}]#[#{E:@quota_chip_ok_fg}] B:#[#{E:@quota_chip_warn_fg}] H 30% #[default]\n",
        )

    def test_malformed_json_negative_cache_and_missing_python(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        bad = self.iso.root / "bad.json"
        bad.write_text("{not valid json", encoding="utf-8")
        bools = self.iso.root / "bools.json"
        bools.write_text(json.dumps({"label": "B", "buckets": {"x": {"group": "G", "remaining": True}, "y": {"group": "  \x07 ", "remaining": 10}}}), encoding="utf-8")
        good = self.iso.root / "good.json"
        good.write_text(json.dumps({"label": "OK", "buckets": {"a": {"group": "G", "remaining": 75, "resets_at": True}}}), encoding="utf-8")

        a_bad = self._make_quota_hook("bad", bad, active=True)
        a_bool = self._make_quota_hook("bools", bools, active=True)
        a_good = self._make_quota_hook("good", good, active=True)
        self._mock_tmux(f"{a_bad} {a_bool} {a_good}")
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] OK:#[#{E:@quota_chip_ok_fg}] G 75% #[default]\n",
        )

        self._mock_tmux(str(a_bad))
        self.assertEqual(self._run_sq().stdout, "")
        no_py_path = self.iso.make_restricted_path(exclude={"python3"})
        self.assertEqual(self._run_sq(path=no_py_path).stdout, "")

        (self.iso.cache / "tmux-quota" / "chip.cache").unlink()
        self._mock_tmux(str(a_good))
        self.assertEqual(self._run_sq(path=no_py_path).stdout, "")

    def test_generic_hook_contract_linux_sig_and_xdg_defaults(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "100 1 100 100 ttys001 -zsh\n200 1 200 201 ttys002 -zsh\n201 200 201 201 ttys002 /usr/local/bin/agy\n",
                "rc": 0,
            },
        )
        panes_multi = "100 /dev/ttys001\n101 /dev/ttys001\n200 /dev/ttys002\n"
        contract_log = self.iso.root / "contract.log"
        custom_sf = self.iso.root / "custom.json"
        custom_sf.write_text(json.dumps({"label": "CU", "buckets": {"x": {"group": "X", "remaining": 55}}}), encoding="utf-8")
        custom_ad = self.iso.root / "custom.sh"
        custom_ad.write_text("", encoding="utf-8")
        custom_hook = self.iso.root / "custom_quota.sh"
        custom_hook.write_text(
            f"""#!/usr/bin/env bash
case "$1" in
  active) printf 'CONF=%s\\nSNAP=%s\\nSTDIN_BEGIN\\n' "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+NONEMPTY}}" > "{contract_log}"; cat >> "{contract_log}"; exit 0 ;;
  state) printf '%s\\n' "{custom_sf}" ;;
esac
""",
            encoding="utf-8",
        )
        custom_hook.chmod(0o755)
        self._mock_tmux(str(custom_ad), panes=panes_multi)
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] CU:#[#{E:@quota_chip_ok_fg}] X 55% #[default]\n",
        )
        clog = contract_log.read_text(encoding="utf-8")
        self.assertIn(f"CONF={TMUX_DIR}\n", clog)
        self.assertIn("SNAP=NONEMPTY\n", clog)
        self.assertIn("STDIN_BEGIN\n100 /dev/ttys001\n101 /dev/ttys001\n200 /dev/ttys002\n", clog)
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])

        # Linux _file_sig (`stat -c '%Y:%s'`) via fake procfs + GNU stat shim
        (self.quota_state_dir / "agy.json").write_text(json.dumps({"label": "AGY", "buckets": {"g": {"group": "GEM", "remaining": 18}}}), encoding="utf-8")
        a_ad = self.iso.root / "agy.sh"
        a_ad.write_text("", encoding="utf-8")
        (self.iso.root / "agy_quota.sh").write_text("", encoding="utf-8")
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
    st = os.stat(sys.argv[3]); print(f"{{int(st.st_mtime)}}:{{st.st_size}}")
else:
    sys.exit(1)
""",
        )
        self._mock_tmux(str(a_ad), panes="300 /dev/pts/1\n")
        res_lin = self._run_sq(extra_env={"TMUX_PROC_ROOT": str(proc_dir)})
        self.assertEqual(
            res_lin.stdout,
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] AGY:#[#{E:@quota_chip_crit_fg}] GEM 18% #[default]\n",
        )
        self.assertIn(f"-c %Y:%s {self.quota_state_dir / 'agy.json'}", stat_log.read_text(encoding="utf-8"))

        # Unset XDG defaults
        (self.iso.bin_dir / "stat").unlink(missing_ok=True)
        install_bsd_stat_shim_if_linux(self.iso)
        default_state = self.iso.home / ".local" / "state" / "tmux-quota" / "agy.json"
        default_state.parent.mkdir(parents=True, exist_ok=True)
        default_state.write_text(json.dumps({"label": "AGY", "buckets": {"g": {"group": "HOME", "remaining": 91}}}), encoding="utf-8")
        self._mock_tmux(str(a_ad), panes=panes_multi)
        res_xdg = self._run_sq(extra_env={"XDG_STATE_HOME": None, "XDG_CACHE_HOME": None})
        self.assertEqual(
            res_xdg.stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] AGY:#[#{E:@quota_chip_ok_fg}] HOME 91% #[default]\n",
        )
        self.assertTrue((self.iso.home / ".cache" / "tmux-quota" / "chip.cache").is_file())

    def test_renderer_min_reset_tie_breaking_and_malformed_shapes(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        future = int(time.time()) + 3600
        earlier, later = future + 600, future + 7200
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
        sf_list = self.iso.root / "list_root.json"
        sf_list.write_text("[1, 2, 3]", encoding="utf-8")
        sf_bad_b = self.iso.root / "bad_buckets.json"
        sf_bad_b.write_text(json.dumps({"label": "NB", "buckets": ["not", "dict"]}), encoding="utf-8")
        sf_empty_l = self.iso.root / "empty_label.json"
        sf_empty_l.write_text(json.dumps({"label": "  \x07 ", "buckets": {"a": {"group": "G", "remaining": 10}}}), encoding="utf-8")

        hooks = [self._make_quota_hook(n, f, active=True) for n, f in (("lroot", sf_list), ("bbuck", sf_bad_b), ("elabel", sf_empty_l), ("tie", sf_tie))]
        self._mock_tmux(" ".join(str(h) for h in hooks))
        res = self._run_sq()
        self.assertEqual(
            res.stdout,
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] TIE:"
            "#[#{E:@quota_chip_crit_fg}] AA 24% #[#{E:@quota_chip_crit_fg}] BB 24% #[#{E:@quota_chip_crit_fg}] A0 24% #[default]\n",
        )

        # Verify min future reset (earlier, not later) was selected: still cached at earlier-1, invalidates at earlier
        no_py = self.iso.make_restricted_path(exclude={"python3"})
        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{earlier - 1}\n", "rc": 0}])
        self.assertEqual(self._run_sq(path=no_py).stdout, res.stdout)
        self.iso.add_dispatcher("date", rules=[{"exact": ["+%s"], "stdout": f"{earlier}\n", "rc": 0}])
        sf_tie.write_text(json.dumps({"label": "TIE", "buckets": {"x": {"group": "NEW", "remaining": 90}}}), encoding="utf-8")
        self.assertEqual(
            self._run_sq().stdout,
            "#[default]#[#{E:@quota_chip_ok_bg}]#[#{E:@quota_chip_ok_fg}] TIE:#[#{E:@quota_chip_ok_fg}] NEW 90% #[default]\n",
        )


if __name__ == "__main__":
    unittest.main()
