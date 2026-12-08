"""Unit tests for tmux/.config/tmux/scripts/agent_switcher.py."""

from __future__ import annotations

import re
import select
import subprocess
import threading
import time
import unittest

from tests.common import IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import load_module

SWITCHER_PY = TMUX_SCRIPTS_DIR / "agent_switcher.py"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _plain(s: str) -> str:
    return _ANSI_RE.sub("", s)


class TestAgentSwitcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sw = load_module("agent_switcher_mod", SWITCHER_PY)

    def _sample_agents(self) -> list[dict]:
        return [
            {"pane_id": "%1", "session_name": "main", "window_index": 2, "pane_index": 1, "location": "2.1", "is_current": False, "agent": "agy", "tag": "AGY", "title": "[Fix auth redirect]", "dir_name": "dotfiles", "state": "needs_attention", "updated_at": 300.0},
            {"pane_id": "%2", "session_name": "main", "window_index": 3, "pane_index": 1, "location": "3.1", "is_current": False, "agent": "claude", "tag": "CC", "title": "[Add switcher tests]", "dir_name": "dotfiles", "state": "waiting", "updated_at": 200.0},
            {"pane_id": "%3", "session_name": "main", "window_index": 1, "pane_index": 2, "location": "1.2", "is_current": True, "agent": "agy", "tag": "AGY", "title": "(YOLO) [Refactor lock]", "dir_name": "dotfiles", "state": "working", "updated_at": 150.0},
            {"pane_id": "%4", "session_name": "other", "window_index": 1, "pane_index": 1, "location": "other:1.1", "is_current": False, "agent": "claude", "tag": "CC", "title": "[Claude Code]", "dir_name": "notes", "state": "idle", "updated_at": 50.0},
        ]

    def test_ansi_clipping_and_truncation(self) -> None:
        self.assertEqual(self.sw.truncate_plain("abcdef", 6), "abcdef")
        self.assertEqual(self.sw.truncate_plain("abcdefg", 6), "abc...")
        self.assertEqual(self.sw.truncate_plain("abcdef", 2), "ab")

        styled = "\033[31mHello\033]8;;https://example.com\x07 World\033[0m\x07"
        clipped = self.sw.clip_ansi_line(styled, 8)
        self.assertEqual(_plain(clipped), "Hello Wo")
        self.assertTrue(clipped.startswith("\033[31m") and clipped.endswith("\033[0m"))
        self.assertNotIn("\x07", clipped)
        self.assertNotIn("https://", clipped)

    def test_layout_spacing_and_preview_sizing(self) -> None:
        off = self.sw.compute_layout(24, False)
        self.assertEqual((off["preview_rows"], off["spacer_rows"]), (0, 0))
        self.assertEqual(off["header_rows"] + off["list_rows"] + off["footer_rows"], 24)

        for h in (12, 16, 20, 24, 30, 40, 60):
            on = self.sw.compute_layout(h, True)
            self.assertGreaterEqual(on["spacer_rows"], 2, f"height={h}")
            self.assertGreaterEqual(on["preview_rows"], 3, f"height={h}")
            self.assertGreaterEqual(on["list_rows"], 2, f"height={h}")
            total = on["header_rows"] + on["list_rows"] + on["spacer_rows"] + 1 + on["preview_rows"] + on["preview_bottom_gap"] + on["footer_rows"]
            self.assertEqual(total, h, f"height={h}")

    def test_row_column_order_active_star_and_far_right_agent_tag(self) -> None:
        frame = self.sw.render_frame(self._sample_agents(), width=80, height=20, selected_idx=0, scroll_offset=0, show_preview=False, preview_lines=[], filter_mode=False, filter_query="")
        self.assertEqual(len(frame), 20)
        hdr = _plain(frame[0])
        self.assertNotIn("Agents", hdr)
        for txt in ("1 needs attention", "1 waiting", "1 working", "1 idle"):
            self.assertIn(txt, hdr)

        r0, r1, r2, r3 = (_plain(frame[i]) for i in range(2, 6))
        self.assertLess(r0.index("1"), r0.index("● NEEDS ATTENTION"))
        self.assertLess(r0.index("● NEEDS ATTENTION"), r0.index("dotfiles"))
        self.assertLess(r0.index("dotfiles"), r0.index("[Fix auth redirect]"))
        self.assertLess(r0.index("[Fix auth redirect]"), r0.index("AGY"))
        self.assertTrue(r0.rstrip().endswith("AGY") and r2.rstrip().endswith("AGY") and r3.rstrip().endswith("CC"))

        for row, loc in ((r0, "2.1"), (r1, "3.1"), (r2, "1.2"), (r3, "other:1.1")):
            self.assertNotIn(loc, row)

        self.assertEqual({r0.index("dotfiles"), r1.index("dotfiles"), r2.index("dotfiles"), r3.index("notes")}, {r0.index("dotfiles")})
        self.assertIn("3*  ◐ WORKING", r2)
        for row in (r0, r1, r3):
            self.assertNotIn("*", row)
        self.assertIn("p: preview", _plain(frame[-1]))

    def test_render_frame_preview_spacing_and_empty_states(self) -> None:
        frame = self.sw.render_frame(self._sample_agents(), width=80, height=24, selected_idx=0, scroll_offset=0, show_preview=True, preview_lines=["line 1", "\033[32mline 2\033[0m", "line 3"], filter_mode=False, filter_query="")
        self.assertEqual(len(frame), 24)
        plain_lines = [_plain(ln) for ln in frame]
        div_idx = next(i for i, ln in enumerate(plain_lines) if "Preview: dotfiles · agy" in ln)
        self.assertNotIn("2.1", plain_lines[div_idx])
        self.assertEqual((plain_lines[div_idx - 1].strip(), plain_lines[div_idx - 2].strip()), ("", ""))
        self.assertIn("line 1", plain_lines[div_idx + 1])
        self.assertIn("line 2", plain_lines[div_idx + 2])
        self.assertIn("p: hide preview", plain_lines[-1])

        for kwargs, needle in (
            ({"adapters_configured": True, "filter_mode": False, "filter_query": ""}, "No agents running in tmux."),
            ({"adapters_configured": False, "filter_mode": False, "filter_query": ""}, "No agent adapters configured"),
            ({"adapters_configured": True, "filter_mode": True, "filter_query": "zzz"}, "No agents match 'zzz'."),
        ):
            lines = [_plain(x) for x in self.sw.render_frame([], width=70, height=14, selected_idx=0, scroll_offset=0, show_preview=False, preview_lines=[], **kwargs)]
            self.assertTrue(any(needle in ln for ln in lines))

    def test_filtering_and_jump_commands(self) -> None:
        agents = self._sample_agents()
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "auth")], ["%1"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "cc notes")], ["%4"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "attention")], ["%1"])
        self.assertEqual(len(self.sw.filter_agents(agents, "")), 4)

        self.assertEqual(self.sw.build_jump_commands(agents[0], client_name="/dev/ttys001", current_session="main"), ["tmux", "select-window", "-t", "%1", ";", "select-pane", "-t", "%1"])
        self.assertEqual(self.sw.build_jump_commands(agents[3], client_name="/dev/ttys001", current_session="main"), ["tmux", "switch-client", "-c", "/dev/ttys001", "-t", "%4", ";", "select-window", "-t", "%4", ";", "select-pane", "-t", "%4"])
        self.assertEqual(self.sw.build_jump_commands(agents[3], client_name="", current_session="main"), ["tmux", "switch-client", "-t", "%4", ";", "select-window", "-t", "%4", ";", "select-pane", "-t", "%4"])

    def test_non_tty_plain_fallback_output(self) -> None:
        with IsolatedEnv(prefix="tmux_switcher_notty_") as iso:
            iso.add_dispatcher("tmux", rules=[{"prefix": ["display-message"], "stdout": "\x1f50\x1fmain\x1f%1\n", "rc": 0}], default={"stdout": "", "rc": 0})
            res = subprocess.run([PYTHON, str(SWITCHER_PY)], env=iso.base_env({"TMUX_PROC_ROOT": str(iso.root / "no_proc")}), capture_output=True, text=True, timeout=10.0)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_async_refresher_nonblocking_post_completion_timestamp_and_preview(self) -> None:
        load_times: list[tuple[float, float]] = []

        def slow_loader() -> dict:
            t0 = time.monotonic()
            time.sleep(0.08)
            load_times.append((t0, time.monotonic()))
            return {"agents": [{"pane_id": "%9", "state": "working"}], "current_session": "main"}

        refresher = self.sw.AsyncRefresher({"agents": [], "current_session": "main"}, loader=slow_loader, previewer=lambda p, n: [f"preview:{p}:{n}"], refresh_interval=0.25)
        try:
            t_req = time.monotonic()
            refresher.request_preview("%1", 6)
            self.assertLess(time.monotonic() - t_req, 0.05)
            self.assertIn(refresher.wake_fd, select.select([refresher.wake_fd], [], [], 1.0)[0])
            refresher.drain_wake()
            self.assertEqual(refresher.snapshot()[1:], ("%1", ["preview:%1:6"]))

            refresher.request_refresh()
            self.assertIn(refresher.wake_fd, select.select([refresher.wake_fd], [], [], 1.0)[0])
            refresher.drain_wake()
            self.assertEqual(refresher.snapshot()[0]["agents"][0]["pane_id"], "%9")
            t_start, t_end = load_times[0]
            self.assertGreaterEqual(refresher.last_refresh_done, t_end)
            self.assertGreater(refresher.last_refresh_done - t_start, 0.06)

            time.sleep(0.10)
            self.assertEqual(len(load_times), 1)
        finally:
            refresher.close()

    def test_preview_refreshes_independently_of_slow_status_and_suppresses_unchanged_wakes(self) -> None:
        loader_started, loader_release = threading.Event(), threading.Event()
        preview_seq, preview_payload = 0, ["frame-0"]

        def blocking_loader() -> dict:
            loader_started.set()
            loader_release.wait(timeout=2.0)
            return {"agents": [], "current_session": "main"}

        def dynamic_previewer(pane_id: str, max_lines: int) -> list[str]:
            nonlocal preview_seq
            preview_seq += 1
            return [f"{pane_id}:{preview_payload[0]}"]

        refresher = self.sw.AsyncRefresher({"agents": [], "current_session": "main"}, loader=blocking_loader, previewer=dynamic_previewer, refresh_interval=5.0, preview_interval=0.06)
        try:
            refresher.request_refresh()
            self.assertTrue(loader_started.wait(timeout=1.0))

            refresher.request_preview("%1", 8)
            self.assertIn(refresher.wake_fd, select.select([refresher.wake_fd], [], [], 1.0)[0])
            refresher.drain_wake()
            self.assertEqual(refresher.snapshot()[1:], ("%1", ["%1:frame-0"]))

            calls_before = preview_seq
            self.assertEqual(select.select([refresher.wake_fd], [], [], 0.14)[0], [])
            self.assertGreater(preview_seq, calls_before)

            preview_payload[0] = "frame-1"
            self.assertIn(refresher.wake_fd, select.select([refresher.wake_fd], [], [], 1.0)[0])
            refresher.drain_wake()
            self.assertEqual(refresher.snapshot()[1:], ("%1", ["%1:frame-1"]))

            refresher.request_preview("%2", 8)
            self.assertIn(refresher.wake_fd, select.select([refresher.wake_fd], [], [], 1.0)[0])
            refresher.drain_wake()
            self.assertEqual(refresher.snapshot()[1:], ("%2", ["%2:frame-1"]))

            refresher.request_preview("", 0)
            time.sleep(0.05)
            calls_after_close = preview_seq
            time.sleep(0.14)
            self.assertEqual(preview_seq, calls_after_close)
        finally:
            loader_release.set()
            refresher.close()

    def test_rhs_model_and_ctx_pct_rendering_alignment_and_fallback(self) -> None:
        agents = self._sample_agents()
        agents[0].update({"model": "Gemini 4 Argon", "ctx_pct": 24.4})
        agents[1].update({"model": "Opus 4.6", "ctx_pct": 72.0})
        agents[2].update({"model": "Sonnet 4.5", "ctx_pct": 91.2})
        # agents[3] omits model & ctx_pct (backward compatibility)

        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "argon")], ["%1"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "opus")], ["%2"])

        frame = self.sw.render_frame(agents, width=110, height=24, selected_idx=0, scroll_offset=0, show_preview=True, preview_lines=["hello"], filter_mode=False, filter_query="")
        r0, r1, r2, r3 = (_plain(frame[i]) for i in range(2, 6))
        self.assertLess(r0.index("[Fix auth redirect]"), r0.index("Gemini 4 Argon"))
        self.assertLess(r0.index("Gemini 4 Argon"), r0.index("24%"))
        self.assertLess(r0.index("24%"), r0.index("AGY"))
        self.assertLess(r1.index("Opus 4.6"), r1.index("72%"))
        self.assertLess(r1.index("72%"), r1.index("CC"))
        self.assertLess(r2.index("Sonnet 4.5"), r2.index("91%"))
        self.assertLess(r2.index("91%"), r2.index("AGY"))
        self.assertTrue(r3.rstrip().endswith("CC"))
        self.assertEqual({len(r0), len(r1), len(r2), len(r3)}, {110})

        div_line = next(_plain(ln) for ln in frame if "Preview:" in _plain(ln))
        self.assertIn("Preview: dotfiles · agy", div_line)
        self.assertNotIn("Gemini 4 Argon", div_line)
        self.assertNotIn("24%", div_line)

        narrow = self.sw.render_frame(agents, width=66, height=16, selected_idx=0, scroll_offset=0, show_preview=False, preview_lines=[], filter_mode=False, filter_query="")
        nr1 = _plain(narrow[3])
        self.assertEqual(len(nr1), 66)
        self.assertNotIn("Opus 4.6", nr1)
        self.assertIn("72%", nr1)
        self.assertTrue(nr1.rstrip().endswith("CC"))


if __name__ == "__main__":
    unittest.main()
