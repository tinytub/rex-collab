-- Load with dofile(path .. "/integrations/board.lua")(path) from init.lua.
return function(root)
  local script = root .. "/scripts/board.py"
  local label = "rex-collab-board"
  rex.action({
    name = "rex_collab_board",
    title = "Rex Collab: Task Board",
    run = function(ctx)
      local sid = ctx.session_id
      local view = rex.call("session.view", { session_id = sid })
      local wid = ctx.window_id or view.active_window_id
      for _, window in ipairs(view.windows) do
        if window.window_id == wid then
          for _, layer in ipairs(window.layers) do
            local block = layer.blocks[1]
            if layer.kind == "floating" and #layer.blocks == 1 and block.label == label then
              -- A label alone cannot identify a process that is safe to close.
              local handle = assert(rex.block(block.block_id))
              local proc = handle:process().foreground
              assert(proc and proc.name:lower():match("^python[%d.]*$"), "Unexpected board process")
              local result = rex.exec({"/bin/ps", "-ww", "-p", tostring(proc.pid), "-o", "command="})
              local expected = proc.path .. " -B " .. script .. " --watch"
              assert(result.ok and result.stdout:gsub("%s+$", "") == expected, "Board command changed")
              return handle:close()
            end
          end
        end
      end
      local proc = ctx.block_id and rex.block(ctx.block_id)
      local ok, info = pcall(function() return proc:process() end)
      local cwd = ok and info.foreground and info.foreground.cwd or nil
      return rex.call("session.new_layer", {
        session_id = sid, window_id = wid, focus = true,
        bounds = {0.035, 0.07, 0.93, 0.86},
        layout = {block = {
          flavor = "com.superlogical.terminal.shell", label = label,
          options = {
            command = {"python3", "-B", script, "--watch"},
            cwd = cwd, env = {REX_BOARD_SESSION = sid, REX_BOARD_CLIENT = ctx.client_id},
          },
        }},
      })
    end,
  })
  rex.bind("ctrl+a>b", "rex_collab_board")
end
