"""Unit tests for tmux/.config/tmux/scripts/agent_switcher.py."""

from __future__ import annotations

import importlib.util
import json
import re
import select
import subprocess
import time
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR

SWITCHER_PY = TMUX_SCRIPTS_DIR / "agent_switcher.py"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _load_switcher():
    spec = importlib.util.spec_from_file_location("agent_switcher_mod", str(SWITCHER_PY))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plain(s: str) -> str:
    return _ANSI_RE.sub("", s)


class TestAgentSwitcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sw = _load_switcher()

    def _sample_agents(self) -> list[dict]:
        return [
            {
                "pane_id": "%1",
                "session_name": "main",
                "window_index": 2,
                "pane_index": 1,
                "location": "2.1",
                "is_current": False,
                "agent": "agy",
                "tag": "AGY",
                "title": "[Fix auth redirect]",
                "dir_name": "dotfiles",
                "state": "needs_attention",
                "updated_at": 300.0,
            },
            {
                "pane_id": "%2",
                "session_name": "main",
                "window_index": 3,
                "pane_index": 1,
                "location": "3.1",
                "is_current": False,
                "agent": "claude",
                "tag": "CC",
                "title": "[Add switcher tests]",
                "dir_name": "dotfiles",
                "state": "waiting",
                "updated_at": 200.0,
            },
            {
                "pane_id": "%3",
                "session_name": "main",
                "window_index": 1,
                "pane_index": 2,
                "location": "1.2",
                "is_current": True,
                "agent": "agy",
                "tag": "AGY",
                "title": "(YOLO) [Refactor lock]",
                "dir_name": "dotfiles",
                "state": "working",
                "updated_at": 150.0,
            },
            {
                "pane_id": "%4",
                "session_name": "other",
                "window_index": 1,
                "pane_index": 1,
                "location": "other:1.1",
                "is_current": False,
                "agent": "claude",
                "tag": "CC",
                "title": "[Claude Code]",
                "dir_name": "notes",
                "state": "idle",
                "updated_at": 50.0,
            },
        ]

    def test_ansi_clipping_and_truncation(self) -> None:
        self.assertEqual(self.sw.truncate_plain("abcdef", 6), "abcdef")
        self.assertEqual(self.sw.truncate_plain("abcdefg", 6), "abc...")
        self.assertEqual(self.sw.truncate_plain("abcdef", 2), "ab")

        styled = "\033[31mHello\033]8;;https://example.com\x07 World\033[0m\x07"
        clipped = self.sw.clip_ansi_line(styled, 8)
        self.assertEqual(_plain(clipped), "Hello Wo")
        self.assertTrue(clipped.startswith("\033[31m"))
        self.assertTrue(clipped.endswith("\033[0m"))
        self.assertNotIn("\x07", clipped)
        self.assertNotIn("https://", clipped)

    def test_layout_spacing_and_preview_sizing(self) -> None:
        # Preview off
        off = self.sw.compute_layout(24, False)
        self.assertEqual(off["preview_rows"], 0)
        self.assertEqual(off["spacer_rows"], 0)
        self.assertEqual(off["header_rows"] + off["list_rows"] + off["footer_rows"], 24)

        # Preview on: >= 2 blank spacer lines above divider, scales generously up to 24 lines
        for h in (12, 16, 20, 24, 30, 40, 60):
            on = self.sw.compute_layout(h, True)
            self.assertGreaterEqual(on["spacer_rows"], 2, f"height={h}")
            self.assertLessEqual(on["preview_rows"], 24, f"height={h}")
            self.assertGreaterEqual(on["preview_rows"], 3, f"height={h}")
            self.assertGreaterEqual(on["list_rows"], 2, f"height={h}")
            total = (
                on["header_rows"]
                + on["list_rows"]
                + on["spacer_rows"]
                + 1  # divider
                + on["preview_rows"]
                + on["preview_bottom_gap"]
                + on["footer_rows"]
            )
            self.assertEqual(total, h, f"height={h}")

        # Normal/tall popups get enough preview height to see well above an agent's input box
        self.assertGreaterEqual(self.sw.compute_layout(24, True)["preview_rows"], 10)
        self.assertGreaterEqual(self.sw.compute_layout(36, True)["preview_rows"], 16)
        self.assertEqual(self.sw.compute_layout(60, True)["preview_rows"], 24)

    def test_row_column_order_active_star_and_far_right_agent_tag(self) -> None:
        agents = self._sample_agents()
        frame = self.sw.render_frame(
            agents,
            width=80,
            height=20,
            selected_idx=0,
            scroll_offset=0,
            show_preview=False,
            preview_lines=[],
            filter_mode=False,
            filter_query="",
        )
        self.assertEqual(len(frame), 20)

        # Header shows counts only (popup border already shows the "Agents" title)
        hdr = _plain(frame[0])
        self.assertNotIn("Agents", hdr)
        self.assertIn("1 needs attention", hdr)
        self.assertIn("1 waiting", hdr)
        self.assertIn("1 working", hdr)
        self.assertIn("1 idle", hdr)

        # Row 0 (selected): shortcut -> full status -> dir -> title -> far-right tag (no window.pane location)
        r0 = _plain(frame[2])
        r1 = _plain(frame[3])
        r2 = _plain(frame[4])
        r3 = _plain(frame[5])
        self.assertLess(r0.index("1"), r0.index("● NEEDS ATTENTION"))
        self.assertLess(r0.index("● NEEDS ATTENTION"), r0.index("dotfiles"))
        self.assertLess(r0.index("dotfiles"), r0.index("[Fix auth redirect]"))
        self.assertLess(r0.index("[Fix auth redirect]"), r0.index("AGY"))
        self.assertTrue(r0.rstrip().endswith("AGY"))

        # No window.pane location numbering in rows
        for row, loc in ((r0, "2.1"), (r1, "3.1"), (r2, "1.2"), (r3, "other:1.1")):
            self.assertNotIn(loc, row)

        # Constant status column width: dir starts at identical column across all 4 states
        self.assertIn("◉ WAITING", r1)
        self.assertIn("◐ WORKING", r2)
        self.assertIn("○ IDLE", r3)
        self.assertEqual(
            {r0.index("dotfiles"), r1.index("dotfiles"), r2.index("dotfiles"), r3.index("notes")},
            {r0.index("dotfiles")},
        )

        # Row 2 (current pane): `*` matches shortcut DIM color with 2-space gutter before status badge
        self.assertIn("3*  ◐ WORKING", r2)
        self.assertIn(f"{self.sw.DIM}3*{self.sw.RESET}  ", frame[4])
        self.assertNotIn("*", r0)
        self.assertNotIn("*", r1)
        self.assertNotIn("*", r3)
        self.assertTrue(r2.rstrip().endswith("AGY"))

        # Row 3: far-right CC tag
        self.assertTrue(r3.rstrip().endswith("CC"))

        # Footer hints show `p: preview` when hidden
        self.assertIn("p: preview", _plain(frame[-1]))

    def test_render_frame_preview_spacing_and_empty_states(self) -> None:
        agents = self._sample_agents()
        preview = ["line 1", "\033[32mline 2\033[0m", "line 3"]
        frame = self.sw.render_frame(
            agents,
            width=80,
            height=24,
            selected_idx=0,
            scroll_offset=0,
            show_preview=True,
            preview_lines=preview,
            filter_mode=False,
            filter_query="",
        )
        self.assertEqual(len(frame), 24)
        plain_lines = [_plain(ln) for ln in frame]
        div_idx = next(i for i, ln in enumerate(plain_lines) if "Preview: dotfiles · agy" in ln)
        self.assertNotIn("2.1", plain_lines[div_idx])
        # At least 2 blank breathing-room lines directly above the preview divider
        self.assertEqual(plain_lines[div_idx - 1].strip(), "")
        self.assertEqual(plain_lines[div_idx - 2].strip(), "")
        self.assertIn("line 1", plain_lines[div_idx + 1])
        self.assertIn("line 2", plain_lines[div_idx + 2])
        self.assertIn("p: hide preview", plain_lines[-1])

        # Empty states
        empty_no_agents = [_plain(x) for x in self.sw.render_frame(
            [], width=70, height=14, selected_idx=0, scroll_offset=0,
            show_preview=False, preview_lines=[], filter_mode=False, filter_query="",
            adapters_configured=True,
        )]
        self.assertTrue(any("No agents running in tmux." in ln for ln in empty_no_agents))

        empty_no_adapters = [_plain(x) for x in self.sw.render_frame(
            [], width=70, height=14, selected_idx=0, scroll_offset=0,
            show_preview=False, preview_lines=[], filter_mode=False, filter_query="",
            adapters_configured=False,
        )]
        self.assertTrue(any("No agent adapters configured" in ln for ln in empty_no_adapters))

        empty_filter = [_plain(x) for x in self.sw.render_frame(
            [], width=70, height=14, selected_idx=0, scroll_offset=0,
            show_preview=False, preview_lines=[], filter_mode=True, filter_query="zzz",
            adapters_configured=True,
        )]
        self.assertTrue(any("No agents match 'zzz'." in ln for ln in empty_filter))
        self.assertIn("/ zzz", empty_filter[-1])

    def test_filtering_and_jump_commands(self) -> None:
        agents = self._sample_agents()
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "auth")], ["%1"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "cc notes")], ["%4"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "attention")], ["%1"])
        self.assertEqual(len(self.sw.filter_agents(agents, "")), 4)

        # Same-session jump
        same = self.sw.build_jump_commands(agents[0], client_name="/dev/ttys001", current_session="main")
        self.assertEqual(same, ["tmux", "select-window", "-t", "%1", ";", "select-pane", "-t", "%1"])

        # Cross-session jump with client
        cross = self.sw.build_jump_commands(agents[3], client_name="/dev/ttys001", current_session="main")
        self.assertEqual(
            cross,
            [
                "tmux",
                "switch-client", "-c", "/dev/ttys001", "-t", "%4", ";",
                "select-window", "-t", "%4", ";",
                "select-pane", "-t", "%4",
            ],
        )

        # Cross-session jump without client
        cross_no_cli = self.sw.build_jump_commands(agents[3], client_name="", current_session="main")
        self.assertEqual(
            cross_no_cli,
            [
                "tmux",
                "switch-client", "-t", "%4", ";",
                "select-window", "-t", "%4", ";",
                "select-pane", "-t", "%4",
            ],
        )

    def test_non_tty_plain_fallback_output(self) -> None:
        with IsolatedEnv(prefix="tmux_switcher_notty_") as iso:
            iso.add_dispatcher(
                "tmux",
                rules=[
                    {"prefix": ["display-message"], "stdout": "\x1f50\x1fmain\x1f%1\n", "rc": 0},
                ],
                default={"stdout": "", "rc": 0},
            )
            res = subprocess.run(
                [PYTHON, str(SWITCHER_PY)],
                env=iso.base_env({"TMUX_PROC_ROOT": str(iso.root / "no_proc")}),
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_async_refresher_nonblocking_post_completion_timestamp_and_preview(self) -> None:
        load_times: list[tuple[float, float]] = []
        preview_calls: list[tuple[str, int]] = []

        def slow_loader() -> dict:
            t0 = time.monotonic()
            time.sleep(0.08)
            t1 = time.monotonic()
            load_times.append((t0, t1))
            return {"agents": [{"pane_id": "%9", "state": "working"}], "current_session": "main"}

        def fake_previewer(pane_id: str, max_lines: int) -> list[str]:
            preview_calls.append((pane_id, max_lines))
            return [f"preview:{pane_id}:{max_lines}"]

        refresher = self.sw.AsyncRefresher(
            {"agents": [], "current_session": "main"},
            loader=slow_loader,
            previewer=fake_previewer,
            refresh_interval=0.25,
        )
        try:
            # 1. Request preview immediately -> returns instantly, wakes pipe when ready
            t_req = time.monotonic()
            refresher.request_preview("%1", 6)
            self.assertLess(time.monotonic() - t_req, 0.05)
            rlist, _, _ = select.select([refresher.wake_fd], [], [], 1.0)
            self.assertIn(refresher.wake_fd, rlist)
            refresher.drain_wake()
            _, p_pane, p_lines = refresher.snapshot()
            self.assertEqual(p_pane, "%1")
            self.assertEqual(p_lines, ["preview:%1:6"])

            # 2. Request manual refresh -> non-blocking; last_refresh_done recorded AFTER loader finishes
            refresher.request_refresh()
            rlist2, _, _ = select.select([refresher.wake_fd], [], [], 1.0)
            self.assertIn(refresher.wake_fd, rlist2)
            refresher.drain_wake()
            data, _, _ = refresher.snapshot()
            self.assertEqual(data["agents"][0]["pane_id"], "%9")
            self.assertGreaterEqual(len(load_times), 1)
            t_start, t_end = load_times[0]
            # Critical regression check: timestamp MUST be >= loader completion, NOT start!
            self.assertGreaterEqual(refresher.last_refresh_done, t_end)
            self.assertGreater(refresher.last_refresh_done - t_start, 0.06)

            # 3. Periodic interval waits full ~0.25s AFTER completion (not immediately re-triggering)
            time.sleep(0.10)
            self.assertEqual(len(load_times), 1)
        finally:
            refresher.close()

    def test_preview_refreshes_independently_of_slow_status_and_suppresses_unchanged_wakes(self) -> None:
        import threading

        loader_started = threading.Event()
        loader_release = threading.Event()
        preview_seq = 0
        preview_payload = ["frame-0"]

        def blocking_loader() -> dict:
            loader_started.set()
            loader_release.wait(timeout=2.0)
            return {"agents": [], "current_session": "main"}

        def dynamic_previewer(pane_id: str, max_lines: int) -> list[str]:
            nonlocal preview_seq
            preview_seq += 1
            return [f"{pane_id}:{preview_payload[0]}"]

        refresher = self.sw.AsyncRefresher(
            {"agents": [], "current_session": "main"},
            loader=blocking_loader,
            previewer=dynamic_previewer,
            refresh_interval=5.0,
            preview_interval=0.06,
        )
        try:
            # Start a slow status reload and confirm preview still updates immediately while loader blocks!
            refresher.request_refresh()
            self.assertTrue(loader_started.wait(timeout=1.0))

            refresher.request_preview("%1", 8)
            rlist, _, _ = select.select([refresher.wake_fd], [], [], 1.0)
            self.assertIn(refresher.wake_fd, rlist)
            refresher.drain_wake()
            _, p_pane, p_lines = refresher.snapshot()
            self.assertEqual((p_pane, p_lines), ("%1", ["%1:frame-0"]))

            # While preview output is unchanged, periodic polls still run but do NOT spuriously wake the UI
            calls_before = preview_seq
            rlist_idle, _, _ = select.select([refresher.wake_fd], [], [], 0.14)
            self.assertEqual(rlist_idle, [])
            self.assertGreater(preview_seq, calls_before)

            # Once preview content changes, UI wakes on the fast preview_interval while loader is STILL blocked
            preview_payload[0] = "frame-1"
            rlist_chg, _, _ = select.select([refresher.wake_fd], [], [], 1.0)
            self.assertIn(refresher.wake_fd, rlist_chg)
            refresher.drain_wake()
            _, p_pane2, p_lines2 = refresher.snapshot()
            self.assertEqual((p_pane2, p_lines2), ("%1", ["%1:frame-1"]))

            # Switching panes triggers immediate capture while loader is still blocked
            refresher.request_preview("%2", 8)
            rlist_sw, _, _ = select.select([refresher.wake_fd], [], [], 1.0)
            self.assertIn(refresher.wake_fd, rlist_sw)
            refresher.drain_wake()
            _, p_pane3, p_lines3 = refresher.snapshot()
            self.assertEqual((p_pane3, p_lines3), ("%2", ["%2:frame-1"]))

            # Closing preview stops periodic preview captures
            refresher.request_preview("", 0)
            time.sleep(0.05)
            calls_after_close = preview_seq
            time.sleep(0.14)
            self.assertEqual(preview_seq, calls_after_close)
        finally:
            loader_release.set()
            refresher.close()

    def test_rhs_model_and_ctx_pct_rendering_colors_alignment_and_fallback(self) -> None:
        agents = self._sample_agents()
        agents[0]["model"] = "Gemini 4 Argon"
        agents[0]["ctx_pct"] = 24.4
        agents[1]["model"] = "Opus 4.6"
        agents[1]["ctx_pct"] = 72.0
        agents[2]["model"] = "Sonnet 4.5"
        agents[2]["ctx_pct"] = 91.2
        # agents[3] intentionally omits model & ctx_pct (backward compatibility!)

        # Filter also searches model names
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "argon")], ["%1"])
        self.assertEqual([a["pane_id"] for a in self.sw.filter_agents(agents, "opus")], ["%2"])

        frame = self.sw.render_frame(
            agents,
            width=110,
            height=24,
            selected_idx=0,
            scroll_offset=0,
            show_preview=True,
            preview_lines=["hello"],
            filter_mode=False,
            filter_query="",
        )
        r0, r1, r2, r3 = (_plain(frame[2]), _plain(frame[3]), _plain(frame[4]), _plain(frame[5]))

        # RHS order: title -> model -> ctx% -> tag, flush-right aligned across all 4 rows
        self.assertLess(r0.index("[Fix auth redirect]"), r0.index("Gemini 4 Argon"))
        self.assertLess(r0.index("Gemini 4 Argon"), r0.index("24%"))
        self.assertLess(r0.index("24%"), r0.index("AGY"))
        self.assertLess(r1.index("Opus 4.6"), r1.index("72%"))
        self.assertLess(r1.index("72%"), r1.index("CC"))
        self.assertLess(r2.index("Sonnet 4.5"), r2.index("91%"))
        self.assertLess(r2.index("91%"), r2.index("AGY"))
        # Row without model/ctx_pct still ends flush-right with CC at identical width!
        self.assertTrue(r3.rstrip().endswith("CC"))
        self.assertEqual({len(r0), len(r1), len(r2), len(r3)}, {110})

        # Severity colors on unselected rows: 72% -> YELLOW, 91% -> RED; model -> DIM
        self.assertIn(f"{self.sw.DIM}      Opus 4.6{self.sw.RESET}", frame[3])
        self.assertIn(f"{self.sw.YELLOW}72%{self.sw.RESET}", frame[3])
        self.assertIn(f"{self.sw.RED}91%{self.sw.RESET}", frame[4])

        # Low ctx% (<65%) on unselected row uses DIM
        frame_sel1 = self.sw.render_frame(
            agents,
            width=110,
            height=20,
            selected_idx=1,
            scroll_offset=0,
            show_preview=False,
            preview_lines=[],
            filter_mode=False,
            filter_query="",
        )
        self.assertIn(f"{self.sw.DIM}24%{self.sw.RESET}", frame_sel1[2])

        # Preview divider intentionally stays clean (no model or ctx% duplicated there)
        plain_lines = [_plain(ln) for ln in frame]
        div_line = next(ln for ln in plain_lines if "Preview:" in ln)
        self.assertIn("Preview: dotfiles · agy", div_line)
        self.assertNotIn("Gemini 4 Argon", div_line)
        self.assertNotIn("24%", div_line)

        # Narrow width gracefully drops model while preserving ctx% and tag
        narrow = self.sw.render_frame(
            agents,
            width=66,
            height=16,
            selected_idx=0,
            scroll_offset=0,
            show_preview=False,
            preview_lines=[],
            filter_mode=False,
            filter_query="",
        )
        nr1 = _plain(narrow[3])
        self.assertEqual(len(nr1), 66)
        self.assertNotIn("Opus 4.6", nr1)
        self.assertIn("72%", nr1)
        self.assertTrue(nr1.rstrip().endswith("CC"))


if __name__ == "__main__":
    unittest.main()
