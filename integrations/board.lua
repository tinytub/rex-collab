-- Load with dofile(path .. "/integrations/board.lua")(path) from init.lua.
return function(root, keys)
  keys = keys or {}
  local script = root .. "/scripts/board.py"
  local label = "rex-collab-board"
  local sidebar = "rex-collab-sidebar"

  local function pane(sid, bid)
    if type(rex.block) == "function" then return assert(rex.block(bid)) end
    local function call(method)
      return rex.call("block.method", {session_id = sid, block_id = bid, method = method})
    end
    return {
      process = function() return call("process") end,
      size = function() return call("size") end,
      close = function() return rex.call("block.close", {session_id = sid, block_id = bid}) end,
    }
  end

  local function verified_board(sid, block, flag)
    local handle = pane(sid, block.block_id)
    local proc = handle:process().foreground
    assert(proc and proc.name:lower():match("^python[%d.]*$"), "Unexpected board process")
    local result = rex.exec({"/bin/ps", "-ww", "-p", tostring(proc.pid), "-o", "command="})
    local expected = proc.path .. " -B " .. script .. " " .. flag
    assert(result.ok and result.stdout:gsub("%s+$", "") == expected, "Board command changed")
    return handle
  end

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
              return verified_board(ctx.session_id, block, "--watch"):close()
            end
          end
        end
      end
      local proc = ctx.block_id and pane(sid, ctx.block_id)
      local ok, info = pcall(function() return proc:process() end)
      local cwd = ok and info.foreground and info.foreground.cwd or nil
      return rex.call("session.new_layer", {
        session_id = sid, window_id = wid, focus = true,
        bounds = {0.035, 0.07, 0.93, 0.86},
        layout = {block = {
          flavor = "com.superlogical.terminal.shell", label = label,
          options = {
            command = {"python3", "-B", script, "--watch"},
            cwd = cwd, env = {REX_BOARD_SESSION = sid, REX_BOARD_WINDOW = wid, REX_BOARD_CLIENT = ctx.client_id},
          },
        }},
      })
    end,
  })

  local function leaf(node, bid)
    if node.block_id == bid then return node end
    if node.split then return leaf(node.split.before, bid) or leaf(node.split.after, bid) end
  end

  local function update(ctx, window, mode, revision, all, sizes)
    local tiled, anchor
    local preferred = (not all and ctx.block_id) or window.focused_block_id
    for _, layer in ipairs(window.layers) do
      if layer.kind == "tiled" then
        tiled = layer
        for _, block in ipairs(layer.blocks) do
          if block.label == sidebar then
            local handle = verified_board(ctx.session_id, block, "--sidebar")
            if mode == "show" then return "present", block.block_id end
            handle:close()
            return "closed"
          end
          if block.flavor == "com.superlogical.terminal.shell" then
            if not anchor or block.block_id == preferred then
              anchor = block.block_id
            end
          end
        end
      end
    end
    if mode == "hide" then return "absent" end
    if not anchor then return "no_terminal" end
    local handle = pane(ctx.session_id, anchor)
    local size = handle:size()
    local layout = tiled.layout
    -- Unvisited tabs report a synthetic 80x24 until the first client measures them.
    local measured = size.desired and #size.desired > 0
    local share = 0.20
    if measured then
      local columns = size.columns / leaf(layout, anchor).rect[3]
      -- Allow for terminal padding and the new divider on the desktop.
      if columns < 118 then return "narrow" end
      share = math.min(43 / columns, 1 - 83 / columns)
    end
    local proc = handle:process().foreground
    local created = rex.call("session.new_split", {
      session_id = ctx.session_id, anchor_id = layout.block_id or layout.split.split_id,
      direction = "horizontal", side = "after", ratio = 1 - share, focus = false,
      idempotency_key = "sidebar-" .. window.window_id .. "-" .. revision,
      layout = {block = {
        flavor = "com.superlogical.terminal.shell", label = sidebar,
        options = {
          command = {"python3", "-B", script, "--sidebar"},
          cwd = proc and proc.cwd or nil,
          env = {REX_BOARD_SESSION = ctx.session_id, REX_BOARD_WINDOW = window.window_id, REX_SIDEBAR_ANCHOR = anchor},
        },
      }},
    })
    if measured then
      sizes[window.window_id] = {
        session_id = ctx.session_id, direction = "horizontal", ratio = 1 - share,
        before_block_id = anchor, after_block_id = created.block_ids[1],
      }
    end
    return "opened", created.block_ids[1]
  end

  local function calibrate(sizes, all, results)
    -- The desktop equalizes visible splits asynchronously. rex.sleep is unavailable in config actions.
    if next(sizes) then
      local waited = rex.exec({"/bin/sleep", "0.25"})
      assert(waited and waited.ok, "Sidebar wait failed")
    end
    for wid, params in pairs(sizes) do
      local ok, err = pcall(rex.call, "session.resize_pane", params)
      if not ok then
        if not all then error(err) end
        results[wid] = "opened, resize failed: " .. tostring(err)
      end
    end
  end

  local function contains(window, id, tiled)
    for _, layer in ipairs(window.layers) do
      if not tiled or layer.kind == "tiled" then
        for _, block in ipairs(layer.blocks) do
          if block.block_id == id then return true end
        end
      end
    end
    return false
  end

  local function selected(view, window, ctx)
    if ctx.block_id then return contains(window, ctx.block_id) end
    return window.window_id == (ctx.window_id or view.active_window_id)
  end

  local function action(name, title, mode, all)
    rex.action({name = "rex_collab_sidebar" .. name, title = "Rex Collab: " .. title, run = function(ctx)
      local view = rex.call("session.view", {session_id = ctx.session_id})
      local results, sizes = {}, {}
      for _, window in ipairs(view.windows or {}) do
        if all or selected(view, window, ctx) then
          local ok, status = pcall(update, ctx, window, mode, view.revision, all, sizes)
          if not ok and not all then error(status) end
          results[window.window_id] = ok and status or ("error: " .. tostring(status))
        end
      end
      calibrate(sizes, all, results)
      if not all then
        local _, status = next(results)
        assert(status, "Sidebar window no longer exists")
        return status
      end
      return results
    end})
  end
  action("", "Toggle Task Sidebar", "toggle", false)
  action("_show", "Show Task Sidebar", "show", false)
  action("_enable", "Show Sidebars in Session", "show", true)
  action("_disable", "Hide Sidebars in Session", "hide", true)

  local returns = {}

  rex.action({
    name = "rex_collab_sidebar_focus",
    title = "Rex Collab: Toggle Sidebar Focus",
    run = function(ctx)
      local view = rex.call("session.view", { session_id = ctx.session_id })
      local window
      for _, candidate in ipairs(view.windows or {}) do
        if selected(view, candidate, ctx) then window = candidate break end
      end
      assert(window, "Sidebar window no longer exists")
      local current = ctx.block_id or window.focused_block_id
      if not contains(window, current, true) then return "no_target" end
      local sizes = {}
      local status, sidebar_id = update(ctx, window, "show", view.revision, false, sizes)
      if status ~= "present" and status ~= "opened" then return status end
      local key = ctx.session_id .. "\0" .. window.window_id
      if status == "present" and sidebar_id == current then
        local previous = returns[key]
        if not previous or previous.sidebar ~= sidebar_id or not contains(window, previous.target, true) then
          returns[key] = nil
          return "no_target"
        end
        rex.call("session.focus_block", { session_id = ctx.session_id, block_id = previous.target })
        returns[key] = nil
        return "returned"
      end
      calibrate(sizes, false, {})
      returns[key] = { sidebar = sidebar_id, target = current }
      rex.call("session.focus_block", { session_id = ctx.session_id, block_id = sidebar_id })
      return "focused"
    end,
  })

  if keys.board then rex.bind(keys.board, "rex_collab_board") end
  if keys.sidebar then rex.bind(keys.sidebar, "rex_collab_sidebar") end
  if keys.sidebar_focus then rex.bind(keys.sidebar_focus, "rex_collab_sidebar_focus") end
end
