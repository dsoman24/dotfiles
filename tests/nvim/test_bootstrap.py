"""Unit tests for nvim/.config/nvim/init.lua (offline bootstrap & reload)."""

from __future__ import annotations

import unittest

from tests.common import IsolatedEnv
from tests.nvim.helpers import NvimRunner, requires_nvim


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

    def test_reload_guard_skips_lazy_setup_and_handles_lsp_plugin_safely(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=True)
        res = runner.run_lua(
            f"""
            local lsp_calls = 0
            package.preload["core.lsp"] = function()
              return {{ setup = function() lsp_calls = lsp_calls + 1 end }}
            end
            vim.g.lazy_did_setup = true

            -- Case 1: nvim-lspconfig entry has missing `_` field (must not crash)
            package.loaded["lazy.core.config"] = {{ plugins = {{ ["nvim-lspconfig"] = {{}} }} }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_missing_meta = lsp_calls

            -- Case 2: nvim-lspconfig is loaded -> core.lsp.setup() runs
            package.loaded["lazy.core.config"] = {{
              plugins = {{ ["nvim-lspconfig"] = {{ _ = {{ loaded = true }} }} }},
            }}
            dofile({str(runner.config_dir / "init.lua")!r})
            local after_loaded = lsp_calls

            local lazy = require("lazy")
            return {{
              lazy_setup_calls = #lazy._calls.setup,
              after_missing_meta = after_missing_meta,
              after_loaded = after_loaded,
            }}
            """,
            load_init=False,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertEqual(res.data["lazy_setup_calls"], 0)
        self.assertEqual(res.data["after_missing_meta"], 0)
        self.assertEqual(res.data["after_loaded"], 1)

    def test_clone_failure_exits_cleanly_without_network(self) -> None:
        runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)
        self.iso.add_dispatcher("git", default={"stdout": "", "stderr": "clone boom\n", "rc": 128})
        res = runner.run_lua(
            f"""
            local getchar_called = false
            local exit_code = nil
            vim.fn.getchar = function() getchar_called = true; return 13 end
            local orig_exit = os.exit
            os.exit = function(code) exit_code = code; error("__EXITED__") end
            local ok, err = pcall(dofile, {str(runner.config_dir / "init.lua")!r})
            os.exit = orig_exit
            return {{ ok = ok, err = tostring(err), getchar = getchar_called, exit_code = exit_code }}
            """,
            load_init=False,
            extra_env={"NVIM_DISABLE_LAYERS": "dsoman24"},
        )
        self.assertFalse(res.data["ok"])
        self.assertIn("__EXITED__", res.data["err"])
        self.assertTrue(res.data["getchar"])
        self.assertEqual(res.data["exit_code"], 1)
        git_calls = self.iso.read_calls("git")
        self.assertEqual(len(git_calls), 1)
        self.assertEqual(git_calls[0]["argv"][0], "clone")


if __name__ == "__main__":
    unittest.main()
