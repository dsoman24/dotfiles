"""Unit tests for core/registry.lua, core/layers.lua, and core/path.lua."""

from __future__ import annotations

import shutil
import unittest

from tests.common import IsolatedEnv, make_git_repo, make_jj_repo
from tests.nvim.helpers import NvimRunner, requires_nvim


@requires_nvim((0, 11))
class TestCoreRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_reg_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_provide_get_call_hooks_dump_and_reload_reset(self) -> None:
        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            local reg = require("core.registry")

            -- Absent returns default; false is preserved (does NOT fall back to default)
            assert(reg.get("missing", "def") == "def")
            reg.provide("flag", false)
            assert(reg.get("flag", true) == false)

            -- Duplicate provide warns and last wins
            reg.provide("k", 1)
            reg.provide("k", 2)
            assert(reg.get("k") == 2)

            -- call(): variadic + multi-return, non-fn passthrough, fallback fn/value
            reg.provide("adder", function(a, b) return a + b, a * b end)
            local s, p = reg.call("adder", nil, 3, 4)
            assert(s == 7 and p == 12)
            assert(reg.call("k", 99) == 2)
            assert(reg.call("no_fn", function(x) return x .. "!" end, "hi") == "hi!")
            assert(reg.call("no_val", "fallback") == "fallback")

            -- on/run: ordering + pcall isolation on failing listener + unknown hook no-op
            local order = {}
            reg.on("ev", function(x) table.insert(order, "1:" .. x) end)
            reg.on("ev", function() error("boom") end)
            reg.on("ev", function(x) table.insert(order, "3:" .. x) end)
            reg.run("ev", "ok")
            reg.run("unknown_hook", 123)

            local dump1 = reg.dump()

            -- Reload clears module-local state
            package.loaded["core.registry"] = nil
            local reg2 = require("core.registry")
            local dump2 = reg2.dump()

            return { msgs = msgs, order = order, dump1 = dump1, dump2 = dump2 }
            """
        )
        d = res.data
        self.assertEqual(d["order"], ["1:ok", "3:ok"])
        self.assertEqual(d["dump1"]["providers"], ["adder", "flag", "k"])
        self.assertEqual(d["dump1"]["hooks"], {"ev": 3})
        self.assertEqual(d["dump2"]["providers"], [])
        self.assertFalse(d["dump2"]["hooks"])
        self.assertTrue(any("provided twice" in m["msg"] for m in d["msgs"]))
        self.assertTrue(any("listener 2 failed" in m["msg"] for m in d["msgs"]))


@requires_nvim((0, 11))
class TestCoreLayers(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_layers_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="none", seed_fake_lazy=False)
        lua_dir = self.runner.config_dir / "lua"
        lua_dir.mkdir(parents=True, exist_ok=True)
        from tests.common import NVIM_DIR
        (lua_dir / "core").symlink_to(NVIM_DIR / "lua" / "core")

    def _add_layer(self, name: str, body: str) -> None:
        d = self.runner.config_dir / "lua" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "layer.lua").write_text(body, encoding="utf-8")

    def test_discovery_ordering_disable_symlinks_errors_and_lockfile(self) -> None:
        lua_dir = self.runner.config_dir / "lua"
        # Regular file and dir without layer.lua must be ignored
        (lua_dir / "stray.lua").write_text("return {}\n", encoding="utf-8")
        (lua_dir / "empty_dir").mkdir()

        # Alphabetical layers + enabled forms + lockfile
        self._add_layer(
            "20_beta",
            'return { enabled = function() return true end, plugins = "20_beta.plugins", lockfile = true, setup = function() table.insert(_G.order, "20_beta") end }\n',
        )
        self._add_layer(
            "10_alpha",
            'return { plugins = "10_alpha.plugins", lockfile = true, setup = function() table.insert(_G.order, "10_alpha") end }\n',
        )
        self._add_layer("15_disabled_bool", 'return { enabled = false, setup = function() error("must not run") end }\n')
        self._add_layer("16_disabled_fn", 'return { enabled = function() return false end, setup = function() error("must not run") end }\n')
        self._add_layer("17_bad_nontable", 'return "not a table"\n')
        self._add_layer("18_bad_setup", 'return { setup = function() error("setup_boom") end }\n')
        self._add_layer("foo", '_G.foo_loaded = true; return { setup = function() table.insert(_G.order, "foo") end }\n')
        self._add_layer("foobar", 'return { setup = function() table.insert(_G.order, "foobar") end }\n')

        # Symlinked layer dir (e.g. Stow) + broken symlink (safely skipped)
        ext = self.iso.root / "ext_layer"
        ext.mkdir()
        (ext / "layer.lua").write_text(
            'return { setup = function() table.insert(_G.order, "30_sym") end }\n',
            encoding="utf-8",
        )
        (lua_dir / "30_sym").symlink_to(ext)
        (lua_dir / "40_broken").symlink_to(self.iso.root / "nonexistent_target")

        res = self.runner.run_lua(
            """
            local msgs = _T.capture_notify()
            _G.order = {}
            local layers = require("core.layers")
            layers.load()
            return {
              order = _G.order,
              foo_loaded = _G.foo_loaded == true,
              names = layers.names(),
              imports = layers.imports(),
              lockfile = layers.lockfile(),
              msgs = msgs,
            }
            """,
            extra_env={"NVIM_DISABLE_LAYERS": " , foo ,  "},
        )
        d = res.data
        self.assertFalse(d["foo_loaded"], "disabled layer must never be require()d")
        self.assertEqual(d["order"], ["10_alpha", "20_beta", "30_sym", "foobar"])
        self.assertEqual(d["names"], ["10_alpha", "20_beta", "30_sym", "foobar"])
        self.assertEqual(d["imports"], [{"import": "10_alpha.plugins"}, {"import": "20_beta.plugins"}])
        # Alphabetically last active layer owning a lockfile wins (20_beta)
        self.assertTrue(d["lockfile"].endswith("/lua/20_beta/lazy-lock.json"), d["lockfile"])
        self.assertTrue(any("17_bad_nontable" in m["msg"] for m in d["msgs"]))
        self.assertTrue(any("18_bad_setup" in m["msg"] for m in d["msgs"]))


@requires_nvim((0, 11))
class TestCorePath(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_path_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_display_home_relative_registry_and_workspace_root(self) -> None:
        in_home = self.iso.home / "work" / "app.lua"
        in_home.parent.mkdir(parents=True)
        in_home.write_text("return 1\n", encoding="utf-8")
        outside = self.iso.root / "outside.lua"
        outside.write_text("return 2\n", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local path = require("core.path")
            local reg = require("core.registry")
            local d_nil = path.display(nil)
            local d_empty = path.display("")
            local d_home = path.display({str(in_home)!r})
            local d_out = path.display({str(outside)!r})
            local d_unnamed_buf = path.buf_display(0)

            -- Registry provider overrides display and falls back when returning nil/false
            reg.provide("path.display", function(p)
              if p and p:match("app%.lua$") then return "CUSTOM:app" end
              return nil
            end)
            local d_custom = path.display({str(in_home)!r})
            local d_fb = path.display({str(outside)!r})

            local ws_nil = path.workspace_root({str(in_home)!r})
            reg.provide("workspace_root", function(p) return "WS:" .. tostring(p) end)
            local ws_val = path.workspace_root("x")

            return {{
              d_nil = d_nil,
              d_empty = d_empty,
              d_home = d_home,
              d_out = d_out,
              d_unnamed_buf = d_unnamed_buf,
              d_custom = d_custom,
              d_fb = d_fb,
              ws_nil = ws_nil,
              ws_val = ws_val,
            }}
            """
        )
        d = res.data
        self.assertEqual(d["d_nil"], "[No Name]")
        self.assertEqual(d["d_empty"], "[No Name]")
        self.assertEqual(d["d_home"], "~/work/app.lua")
        self.assertEqual(d["d_out"], str(outside))
        self.assertEqual(d["d_unnamed_buf"], "[No Name]")
        self.assertEqual(d["d_custom"], "CUSTOM:app")
        self.assertEqual(d["d_fb"], str(outside))
        self.assertIsNone(d.get("ws_nil"))
        self.assertEqual(d["ws_val"], "WS:x")

    def test_vcs_detection_nearest_marker_relative_and_dir_paths(self) -> None:
        # 1. Pure git repo
        git_repo = make_git_repo(self.iso.root / "g_repo", self.iso)
        g_sub = git_repo / "src" / "main.lua"
        g_sub.parent.mkdir(parents=True)
        g_sub.write_text("", encoding="utf-8")

        # 2. Outer .jj repo containing a CLOSER nested .git repo (nearest marker must win!)
        outer_jj = self.iso.root / "outer_jj"
        (outer_jj / ".jj").mkdir(parents=True)
        inner_git = make_git_repo(outer_jj / "nested_git", self.iso)
        inner_file = inner_git / "a.lua"
        inner_file.write_text("", encoding="utf-8")

        # 3. Colocated .jj + .git in the same dir -> jj wins
        colo = self.iso.root / "colo"
        (colo / ".jj").mkdir(parents=True)
        (colo / ".git").mkdir(parents=True)
        colo_file = colo / "c.lua"
        colo_file.write_text("", encoding="utf-8")

        # 4. Non-repo dir
        plain = self.iso.root / "plain"
        plain.mkdir()
        plain_file = plain / "p.lua"
        plain_file.write_text("", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            local path = require("core.path")
            -- Bare relative filename inside git repo, then :cd to plain dir (must not be stale under ".")
            vim.cmd.cd({str(g_sub.parent)!r})
            local rel_in_git = path.vcs("main.lua")
            vim.cmd.cd({str(plain)!r})
            local rel_in_plain = path.vcs("p.lua")

            -- Bare directory path without trailing slash must find repo in that dir itself
            local dir_git = path.vcs({str(git_repo)!r})

            -- Nested git inside outer jj must return git (not outer jj!)
            local nested = path.vcs({str(inner_file)!r})

            -- Colocated jj + git -> jj wins
            local colocated = path.vcs({str(colo_file)!r})

            return {{
              rel_in_git = rel_in_git,
              rel_in_plain = rel_in_plain,
              dir_git = dir_git,
              nested = nested,
              colocated = colocated,
            }}
            """
        )
        d = res.data
        self.assertEqual(d["rel_in_git"], {"root": str(git_repo), "kind": "git"})
        self.assertIsNone(d.get("rel_in_plain"))
        self.assertEqual(d["dir_git"], {"root": str(git_repo), "kind": "git"})
        self.assertEqual(d["nested"], {"root": str(inner_git), "kind": "git"})
        self.assertEqual(d["colocated"], {"root": str(colo), "kind": "jj"})


if __name__ == "__main__":
    unittest.main()
