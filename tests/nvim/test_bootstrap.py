"""Unit tests for nvim/.config/nvim/init.lua (offline bootstrap & reload)."""

from __future__ import annotations

import json
import textwrap
import unittest

from tests.common import IsolatedEnv, PYTHON
from tests.nvim.helpers import _DEFAULT_FAKE_LAZY, NvimRunner, requires_nvim, requires_nvim_socket


@requires_nvim((0, 11))
class TestInitBootstrap(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_init_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)

    def test_offline_boot_order_and_lazy_setup_options(self) -> None:
        runner = NvimRunner(self.iso, config_mode="copy", seed_fake_lazy=True)
        # Add a synthetic layer that checks boot order (core already loaded, lazy not yet)
        layer_dir = runner.config_dir / "lua" / "zzz_testlayer"
        layer_dir.mkdir(parents=True)
        (layer_dir / "layer.lua").write_text(
            """return {
  plugins = "zzz_testlayer.plugins",
  lockfile = true,
  setup = function()
    _G._boot_check = {
      leader = vim.g.mapleader,
      has_rc = #vim.api.nvim_get_keymap("n") > 0,
      has_theme = package.loaded["core.theme"] ~= nil,
      lazy_ran = vim.g.lazy_did_setup == true,
    }
  end,
}
""",
            encoding="utf-8",
        )
        # Spy on git to guarantee offline boot never tries to clone lazy.nvim
        self.iso.add_dispatcher("git", default={"stdout": "", "stderr": "NO_NETWORK\n", "rc": 1})

        res = runner.run_lua(
            """
            local lazy = require("lazy")
            assert(#lazy._calls.setup == 1, "expected exactly 1 lazy.setup call")
            local opts = lazy._calls.setup[1]
            return {
              boot = _G._boot_check,
              spec = opts.spec,
              lockfile = opts.lockfile,
              colorscheme = opts.install.colorscheme,
              disabled = opts.performance.rtp.disabled_plugins,
              did_setup = vim.g.lazy_did_setup,
            }
            """,
            load_init=True,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertEqual(self.iso.read_calls("git"), [])
        d = res.data
        self.assertEqual(d["boot"]["leader"], " ")
        self.assertTrue(d["boot"]["has_rc"])
        self.assertTrue(d["boot"]["has_theme"])
        self.assertFalse(d["boot"]["lazy_ran"])
        self.assertEqual(d["spec"], [{"import": "plugins"}, {"import": "zzz_testlayer.plugins"}])
        self.assertTrue(d["lockfile"].endswith("/lua/zzz_testlayer/lazy-lock.json"))
        self.assertEqual(d["colorscheme"], ["solarized"])
        self.assertEqual(d["disabled"], ["gzip", "tarPlugin", "tohtml", "tutor", "zipPlugin"])
        self.assertTrue(d["did_setup"])

    def test_boot_with_nil_lockfile_when_no_layer_owns_one(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=True)
        res = runner.run_lua(
            """
            local lazy = require("lazy")
            assert(#lazy._calls.setup == 1)
            local opts = lazy._calls.setup[1]
            return {
              spec = opts.spec,
              lockfile = opts.lockfile,
              did_setup = vim.g.lazy_did_setup,
            }
            """,
            load_init=True,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertEqual(res.data["spec"], [{"import": "plugins"}])
        self.assertIsNone(res.data.get("lockfile"))
        self.assertTrue(res.data["did_setup"])

    def test_successful_git_clone_bootstraps_lazy_and_runs_setup(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        git_log = self.iso.tmp / "git_clone_argv.json"
        expected_lazypath = self.iso.data / "nvim" / "lazy" / "lazy.nvim"
        self.iso.add_script_shim(
            "git",
            textwrap.dedent(
                f"""#!{PYTHON}
import json, sys
from pathlib import Path

argv = sys.argv[1:]
Path({str(git_log)!r}).write_text(json.dumps(argv), encoding="utf-8")
dest = Path(argv[-1]) / "lua" / "lazy" / "init.lua"
dest.parent.mkdir(parents=True, exist_ok=True)
dest.write_text({_DEFAULT_FAKE_LAZY!r}, encoding="utf-8")
sys.exit(0)
"""
            ),
        )

        res = runner.run_lua(
            """
            local lazy = require("lazy")
            return {
              setup_calls = #lazy._calls.setup,
              did_setup = vim.g.lazy_did_setup,
              lockfile = lazy._calls.setup[1] and lazy._calls.setup[1].lockfile,
              rtp_head = vim.opt.rtp:get()[1],
            }
            """,
            load_init=True,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        argv = json.loads(git_log.read_text(encoding="utf-8"))
        self.assertEqual(
            argv,
            [
                "clone",
                "--filter=blob:none",
                "--branch=stable",
                "https://github.com/folke/lazy.nvim.git",
                str(expected_lazypath),
            ],
        )
        self.assertEqual(res.data["setup_calls"], 1)
        self.assertTrue(res.data["did_setup"])
        self.assertIsNone(res.data.get("lockfile"))
        self.assertEqual(res.data["rtp_head"], str(expected_lazypath))

    def test_reload_guard_skips_lazy_setup_and_handles_lsp_plugin_safely(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=True)
        res = runner.run_lua(
            f"""
            local lsp_calls = 0
            package.preload["core.lsp"] = function()
              return {{ setup = function() lsp_calls = lsp_calls + 1 end }}
            end
            vim.g.lazy_did_setup = true

            -- Case 1: lazy.core.config absent
            package.loaded["lazy.core.config"] = nil
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_no_cfg = lsp_calls

            -- Case 2: nvim-lspconfig key absent from plugins table
            package.loaded["lazy.core.config"] = {{ plugins = {{}} }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_absent_key = lsp_calls

            -- Case 3: nvim-lspconfig entry has missing `_` field (must not crash)
            package.loaded["lazy.core.config"] = {{ plugins = {{ ["nvim-lspconfig"] = {{}} }} }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_missing_meta = lsp_calls

            -- Case 4: nvim-lspconfig has _.loaded = false -> must NOT run core.lsp.setup()
            package.loaded["lazy.core.config"] = {{
              plugins = {{ ["nvim-lspconfig"] = {{ _ = {{ loaded = false }} }} }},
            }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_not_loaded = lsp_calls

            -- Case 5: nvim-lspconfig is loaded -> core.lsp.setup() runs
            package.loaded["lazy.core.config"] = {{
              plugins = {{ ["nvim-lspconfig"] = {{ _ = {{ loaded = true }} }} }},
            }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_loaded = lsp_calls

            local lazy = require("lazy")
            return {{
              lazy_setup_calls = #lazy._calls.setup,
              after_no_cfg = after_no_cfg,
              after_absent_key = after_absent_key,
              after_missing_meta = after_missing_meta,
              after_not_loaded = after_not_loaded,
              after_loaded = after_loaded,
            }}
            """,
            load_init=False,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertEqual(res.data["lazy_setup_calls"], 0)
        self.assertEqual(res.data["after_no_cfg"], 0)
        self.assertEqual(res.data["after_absent_key"], 0)
        self.assertEqual(res.data["after_missing_meta"], 0)
        self.assertEqual(res.data["after_not_loaded"], 0)
        self.assertEqual(res.data["after_loaded"], 1)

    def test_clone_failure_exits_cleanly_without_network(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        expected_lazypath = self.iso.data / "nvim" / "lazy" / "lazy.nvim"
        self.iso.add_dispatcher("git", default={"stdout": "", "stderr": "clone boom\n", "rc": 128})
        res = runner.run_lua(
            f"""
            local getchar_called = false
            local exit_code = nil
            local echo_calls = {{}}
            local orig_echo = vim.api.nvim_echo
            vim.api.nvim_echo = function(chunks, history, opts)
              table.insert(echo_calls, {{
                chunks = chunks,
                history = history,
                opts_empty = (type(opts) == "table" and next(opts) == nil),
              }})
            end
            vim.fn.getchar = function() getchar_called = true; return 13 end
            local orig_exit = os.exit
            os.exit = function(code) exit_code = code; error("__EXITED__") end
            local ok, err = pcall(dofile, {str(runner.config_dir / "init.lua")!r})
            os.exit = orig_exit
            vim.api.nvim_echo = orig_echo
            return {{
              ok = ok,
              err = tostring(err),
              getchar = getchar_called,
              exit_code = exit_code,
              echo_calls = echo_calls,
            }}
            """,
            load_init=False,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertFalse(res.data["ok"])
        self.assertIn("__EXITED__", res.data["err"])
        self.assertTrue(res.data["getchar"])
        self.assertEqual(res.data["exit_code"], 1)
        self.assertEqual(len(res.data["echo_calls"]), 1)
        echo = res.data["echo_calls"][0]
        self.assertEqual(
            echo["chunks"],
            [
                ["failed to clone lazy.nvim:\n", "ErrorMsg"],
                ["clone boom\n", "WarningMsg"],
                ["\nPress any key to exit..."],
            ],
        )
        self.assertTrue(echo["history"])
        self.assertTrue(echo["opts_empty"])
        git_calls = self.iso.read_calls("git")
        self.assertEqual(len(git_calls), 1)
        self.assertEqual(
            git_calls[0]["argv"],
            [
                "clone",
                "--filter=blob:none",
                "--branch=stable",
                "https://github.com/folke/lazy.nvim.git",
                str(expected_lazypath),
            ],
        )

    def test_harness_wrapper_path_with_spaces_and_socket_skip_format(self) -> None:
        with IsolatedEnv(prefix="nvim space path ", base_dir="/tmp") as spaced_iso:
            runner = NvimRunner(spaced_iso, config_mode="symlink", seed_fake_lazy=False)
            res = runner.run_lua("return { ok = true }")
            self.assertEqual(res.data, {"ok": True})

        skip_dec = requires_nvim_socket((99, 0))
        decorated = skip_dec(lambda: None)
        self.assertTrue(getattr(decorated, "__unittest_skip__", False))
        reason = getattr(decorated, "__unittest_skip_why__", "")
        self.assertIn("requires nvim >= 99.0", reason)
        self.assertNotIn("(99, 0)", reason)


if __name__ == "__main__":
    unittest.main()
