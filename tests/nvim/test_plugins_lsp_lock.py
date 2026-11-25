"""Unit tests for lazy-lock.json parity and core LSP/cmp/treesitter/telescope specs."""

from __future__ import annotations

import json
import re
import unittest

from tests.common import IsolatedEnv, NVIM_DIR
from tests.nvim.helpers import NvimRunner, requires_nvim

LOCKFILE_PATH = NVIM_DIR / "lazy-lock.json"
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


@requires_nvim((0, 11))
class TestLazyLockParity(unittest.TestCase):
    """Prevent lock.lua: commit is nil and orphan/unpinned plugin regressions."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_lock_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_lockfile_schema_sorted_no_dupes_and_exact_spec_parity(self) -> None:
        raw = LOCKFILE_PATH.read_text(encoding="utf-8")

        def reject_dupes(pairs: list[tuple[str, object]]) -> dict[str, object]:
            out: dict[str, object] = {}
            for k, v in pairs:
                self.assertNotIn(k, out, f"Duplicate key in lazy-lock.json: {k!r}")
                out[k] = v
            return out

        lock = json.loads(raw, object_pairs_hook=reject_dupes)
        self.assertIsInstance(lock, dict)
        keys = list(lock.keys())
        self.assertEqual(keys, sorted(keys), "lazy-lock.json keys should stay alphabetically sorted")

        for name, entry in lock.items():
            self.assertIsInstance(entry, dict, f"Invalid lock entry for {name}")
            self.assertEqual(set(entry.keys()), {"branch", "commit"}, f"Unexpected keys for {name}")
            self.assertIsInstance(entry["branch"], str)
            self.assertTrue(entry["branch"].strip(), f"Empty branch for {name}")
            self.assertIsInstance(entry["commit"], str, f"Nil/non-str commit for {name}")
            self.assertRegex(entry["commit"], HEX40_RE, f"Invalid commit hash for {name}: {entry['commit']!r}")

        # Dynamically load every lua/plugins/*.lua spec inside Neovim and extract all declared repos
        res = self.runner.run_lua(
            f"""
            local plugins_dir = {str(NVIM_DIR / "lua" / "plugins")!r}
            local declared = {{}}
            local branches = {{}}

            local function record(spec)
              if type(spec) == "string" then
                local repo = spec:match("[^/]+$") or spec
                declared[repo] = true
                return
              end
              if type(spec) ~= "table" then return end
              if type(spec[1]) == "string" then
                local repo = spec.name or spec[1]:match("[^/]+$") or spec[1]
                declared[repo] = true
                if type(spec.branch) == "string" then
                  branches[repo] = spec.branch
                end
              else
                for _, item in ipairs(spec) do record(item) end
              end
              if spec.dependencies then
                if type(spec.dependencies) == "string" then
                  record(spec.dependencies)
                elseif type(spec.dependencies) == "table" then
                  for _, d in ipairs(spec.dependencies) do record(d) end
                end
              end
              if type(spec.specs) == "table" then
                for _, s in ipairs(spec.specs) do record(s) end
              end
            end

            for fname, kind in vim.fs.dir(plugins_dir) do
              if kind == "file" and fname:match("%.lua$") then
                local mod = "plugins." .. fname:gsub("%.lua$", "")
                record(require(mod))
              end
            end
            return {{ declared = declared, branches = branches }}
            """
        )
        declared = set(res.data["declared"].keys())
        branches = res.data["branches"]
        locked = set(lock.keys())

        self.assertNotIn("telescope-fzf-native.nvim", declared)
        self.assertEqual(
            locked,
            declared,
            f"lazy-lock.json mismatch! missing={sorted(declared - locked)}, orphan={sorted(locked - declared)}",
        )
        for repo, branch in branches.items():
            self.assertEqual(lock[repo]["branch"], branch, f"Branch mismatch for {repo}")


@requires_nvim((0, 11))
class TestPluginsLspAndPickers(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="nvim_plsp_", base_dir="/tmp")
        self.addCleanup(self.iso.cleanup)
        self.runner = NvimRunner(self.iso, config_mode="symlink", seed_fake_lazy=False)

    def test_nvim_cmp_bigfile_guards_sources_mappings_and_cmdline(self) -> None:
        res = self.runner.run_lua(
            """
            require("core.options")
            local cap = { setup = nil, filetypes = {}, cmdlines = {}, events = {} }
            local visible = false
            local jumpable_ret = 0

            local cmp_stub = {
              PreselectMode = { None = "NONE" },
              config = {
                compare = { sort_text = "SORT_TEXT", order = "ORDER" },
                window = { bordered = function() return "BORDERED" end },
              },
              visible = function() return visible end,
              select_next_item = function() table.insert(cap.events, "next") end,
              select_prev_item = function() table.insert(cap.events, "prev") end,
              mapping = setmetatable({
                confirm = function(o) return { kind = "confirm", opts = o } end,
                complete = function() return "COMPLETE" end,
                abort = function() return "ABORT" end,
                scroll_docs = function(n) return { kind = "scroll", n = n } end,
                select_next_item = function() return "C_NEXT" end,
                select_prev_item = function() return "C_PREV" end,
              }, {
                __call = function(_, fn, modes) return { fn = fn, modes = modes } end,
              }),
              setup = setmetatable({
                filetype = function(ft, o) cap.filetypes[ft] = o end,
                cmdline = function(types, o) table.insert(cap.cmdlines, { types = types, opts = o }) end,
              }, {
                __call = function(_, o) cap.setup = o end,
              }),
            }
            package.loaded["cmp"] = cmp_stub
            package.loaded["lspkind"] = {
              cmp_format = function(o) cap.lspkind = o; return "LSPKIND_FMT" end,
            }

            local vsnip_anon = nil
            vim.fn["vsnip#anonymous"] = function(body) vsnip_anon = body end
            vim.fn["vsnip#jumpable"] = function() return jumpable_ret end
            local fed = {}
            vim.api.nvim_feedkeys = function(k) table.insert(fed, k) end

            local spec = require("plugins.nvim-cmp")
            spec.config()

            -- Check enabled() & buffer.option.get_bufnrs on normal vs bigfile
            local buf = vim.api.nvim_get_current_buf()
            local en_norm = cap.setup.enabled()
            local bufs_norm = cap.setup.sources[5].option.get_bufnrs()
            local cmd_search_bufs_norm = cap.cmdlines[1].opts.sources[1].option.get_bufnrs()
            vim.b[buf].bigfile = true
            local en_big = cap.setup.enabled()
            local bufs_big = cap.setup.sources[5].option.get_bufnrs()
            local cmd_search_bufs_big = cap.cmdlines[1].opts.sources[1].option.get_bufnrs()
            vim.b[buf].bigfile = false

            -- Snippet expand & lspkind before clearing item.kind
            cap.setup.snippet.expand({ body = "snip_body" })
            local item = cap.lspkind.before(nil, { kind = "Function", word = "foo" })

            -- <Tab> 3-way dispatch: visible -> vsnip -> fallback
            local fb_calls = 0
            local tab_fn = cap.setup.mapping["<Tab>"].fn
            visible = true
            tab_fn(function() fb_calls = fb_calls + 1 end)
            visible = false
            jumpable_ret = 1
            tab_fn(function() fb_calls = fb_calls + 1 end)
            jumpable_ret = 0
            tab_fn(function() fb_calls = fb_calls + 1 end)

            return {
              event = spec.event,
              dep_count = #spec.dependencies,
              sources = vim.tbl_map(function(s) return s.name end, cap.setup.sources),
              en_norm = en_norm,
              en_big = en_big,
              bufs_norm = #bufs_norm,
              bufs_big = #bufs_big,
              cmd_search_bufs_norm = #cmd_search_bufs_norm,
              cmd_search_bufs_big = #cmd_search_bufs_big,
              ft_bigfile = cap.filetypes.bigfile,
              vsnip_anon = vsnip_anon,
              item_kind = item.kind,
              events = cap.events,
              fed_count = #fed,
              fb_calls = fb_calls,
              cr_select = cap.setup.mapping["<CR>"].opts.select,
              cmd_colon_src = cap.cmdlines[2].opts.sources[1].name,
            }
            """
        )
        d = res.data
        self.assertEqual(d["event"], ["InsertEnter", "CmdlineEnter"])
        self.assertEqual(d["dep_count"], 7)
        self.assertEqual(d["sources"], ["nvim_lsp", "nvim_lua", "path", "vsnip", "buffer"])
        self.assertTrue(d["en_norm"])
        self.assertFalse(d["en_big"])
        self.assertEqual(d["bufs_norm"], 1)
        self.assertEqual(d["bufs_big"], 0)
        self.assertEqual(d["cmd_search_bufs_norm"], 1)
        self.assertEqual(d["cmd_search_bufs_big"], 0)
        self.assertEqual(d["ft_bigfile"], {"enabled": False})
        self.assertEqual(d["vsnip_anon"], "snip_body")
        self.assertEqual(d["item_kind"], "")
        self.assertEqual(d["events"], ["next"])
        self.assertEqual(d["fed_count"], 1)
        self.assertEqual(d["fb_calls"], 1)
        self.assertFalse(d["cr_select"])
        self.assertEqual(d["cmd_colon_src"], "path")

    def test_telescope_recent_files_lspconfig_treesitter_trouble_markdown_and_lazy(self) -> None:
        in_home = self.iso.home / "sub" / "hello.lua"
        in_home.parent.mkdir(parents=True)
        in_home.write_text("", encoding="utf-8")

        res = self.runner.run_lua(
            f"""
            require("core.options")

            -- telescope.lua
            local picker_calls = {{}}
            package.loaded["telescope.actions"] = {{ delete_buffer = "DEL_BUF" }}
            package.loaded["telescope.builtin"] = {{
              find_files = function(o) table.insert(picker_calls, {{ p = "find_files", o = o }}) end,
              live_grep = function(o) table.insert(picker_calls, {{ p = "live_grep", o = o }}) end,
              buffers = function(o) table.insert(picker_calls, {{ p = "buffers", o = o }}) end,
              help_tags = function(o) table.insert(picker_calls, {{ p = "help_tags", o = o }}) end,
            }}
            local tele = require("plugins.telescope")
            local tele_opts = tele.opts()
            local keys = {{}}
            for _, k in ipairs(tele.keys) do keys[k[1]] = k[2] end

            -- <leader>fd on real file under $HOME, then unnamed, then nofile
            vim.cmd.edit({str(in_home)!r})
            keys["<leader>fd"]()
            vim.cmd.enew()
            keys["<leader>fd"]()
            vim.bo.buftype = "nofile"
            vim.api.nvim_buf_set_name(0, "/fake/special")
            keys["<leader>fd"]()
            keys["<leader>ff"]()

            -- telescope-recent-files.lua
            local loaded_exts = {{}}
            local picked_recent = 0
            package.loaded["telescope"] = {{
              load_extension = function(n) table.insert(loaded_exts, n) end,
              extensions = {{ recent_files = {{ pick = function() picked_recent = picked_recent + 1 end }} }},
            }}
            local trf = require("plugins.telescope-recent-files")
            local merged = {{ extensions = {{ sibling = {{ keep = true }} }} }}
            trf.specs[1].opts(nil, merged)
            trf.config()
            trf.keys[1][2]()

            -- nvim-lspconfig.lua
            local lsp_setup_calls = 0
            package.loaded["core.lsp"] = {{ setup = function() lsp_setup_calls = lsp_setup_calls + 1 end }}
            local lspcfg = require("plugins.nvim-lspconfig")
            lspcfg.config()

            -- nvim-treesitter.lua
            local ts = require("plugins.nvim-treesitter")
            local b = vim.api.nvim_create_buf(true, false)
            local ts_norm = ts.opts.highlight.disable("lua", b)
            vim.b[b].bigfile = true
            local ts_big = ts.opts.highlight.disable("lua", b)

            -- render-markdown.lua, trouble.lua, lazy.lua
            local rm_toggles = 0
            package.loaded["render-markdown"] = {{ toggle = function() rm_toggles = rm_toggles + 1 end }}
            local rm = require("plugins.render-markdown")
            rm.keys[1][2]()
            local tr = require("plugins.trouble")
            local lz = require("plugins.lazy")

            return {{
              tele_layout = tele_opts.defaults.layout_strategy,
              tele_del = tele_opts.pickers.buffers.mappings.n.d,
              fd_real = picker_calls[1].o,
              fd_unnamed_cwd = picker_calls[2].o.cwd,
              fd_nofile_cwd = picker_calls[3].o.cwd,
              cwd = vim.fn.getcwd(),
              trf_sibling = merged.extensions.sibling.keep,
              trf_stat_files = merged.extensions.recent_files.stat_files,
              loaded_exts = loaded_exts,
              picked_recent = picked_recent,
              lsp_setup_calls = lsp_setup_calls,
              ts_branch = ts.branch,
              ts_opts_is_table = (type(ts.opts) == "table"),
              ts_parser_count = #ts.opts.ensure_installed,
              ts_norm = ts_norm,
              ts_big = ts_big,
              rm_has_no_auto_triggers = (rm.ft == nil and rm.event == nil and rm.cmd == nil),
              rm_enabled = rm.opts.enabled,
              rm_toggles = rm_toggles,
              trouble_key_count = #tr.keys,
              lazy_tag = lz.tag,
            }}
            """
        )
        d = res.data
        self.assertEqual(d["tele_layout"], "vertical")
        self.assertEqual(d["tele_del"], "DEL_BUF")
        self.assertEqual(d["fd_real"]["cwd"], str(in_home.parent))
        self.assertEqual(d["fd_real"]["prompt_title"], "Files in ~/sub")
        self.assertTrue(d["fd_real"]["hidden"])
        self.assertEqual(d["fd_unnamed_cwd"], d["cwd"])
        self.assertEqual(d["fd_nofile_cwd"], d["cwd"])
        self.assertTrue(d["trf_sibling"])
        self.assertFalse(d["trf_stat_files"])
        self.assertEqual(d["loaded_exts"], ["recent_files"])
        self.assertEqual(d["picked_recent"], 1)
        self.assertEqual(d["lsp_setup_calls"], 1)
        self.assertEqual(d["ts_branch"], "master")
        self.assertTrue(d["ts_opts_is_table"])
        self.assertEqual(d["ts_parser_count"], 15)
        self.assertFalse(d["ts_norm"])
        self.assertTrue(d["ts_big"])
        self.assertTrue(d["rm_has_no_auto_triggers"])
        self.assertFalse(d["rm_enabled"])
        self.assertEqual(d["rm_toggles"], 1)
        self.assertEqual(d["trouble_key_count"], 4)
        self.assertEqual(d["lazy_tag"], "stable")


if __name__ == "__main__":
    unittest.main()
