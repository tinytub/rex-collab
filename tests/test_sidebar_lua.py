import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("lua"), "requires Lua")
class SidebarActionTests(unittest.TestCase):
    def test_individual_shortcuts(self):
        script = Path(__file__).resolve().parents[1] / "integrations/board.lua"
        subprocess.run(["lua", "-", str(script)], check=True, text=True, input="""
local setup = dofile(arg[1])
for _, name in ipairs({"board", "sidebar", "sidebar_focus"}) do
  local count = 0
  rex = {
    action=function() end,
    bind=function(key, action)
      assert(key == "ctrl+x>p" and action == "rex_collab_" .. name)
      count = count + 1
    end
  }
  setup("/local", {[name]="ctrl+x>p"})
  assert(count == 1)
end
""")

    def test_session_batch(self):
        script = Path(__file__).resolve().parents[1] / "integrations/board.lua"
        subprocess.run(["lua", "-", str(script)], check=True, text=True, input="""
local actions, binds, windows, splits = {}, {}, {}, {}
local sleeps = 0
local function tab(id, cols, desired, label)
  local pane = {block_id=id, flavor="com.superlogical.terminal.shell", label=label}
  local layer = {kind="tiled", blocks={pane}, layout={block_id=id, rect={0,0,1,1}}}
  table.insert(windows, {window_id=id, layers={layer}})
  return {size=function() return {owner="app", columns=cols, desired=desired} end,
          process=function() return {foreground={name="zsh"}} end}
end
local blocks = {a=tab("a",200,{1}), b=tab("b",80,{}), c=tab("c",117,{1}),
                d=tab("d",200,{1},"rex-collab-sidebar")}
local layer=windows[2].layers[1]
windows[2].focused_block_id="second"
blocks.second=blocks.b
table.insert(layer.blocks,{block_id="second",flavor="com.superlogical.terminal.shell"})
rex = {
  action=function(a) actions[a.name]=a.run end,
  bind=function(k,v) binds[k]=v end,
  block=function(id) return blocks[id] end,
  exec=function(argv)
    assert(argv[1]=="/bin/sleep" and argv[2]=="0.25")
    sleeps=sleeps+1
    return {ok=true}
  end,
  call=function(method,p)
    assert(p.session_id=="target")
    if method=="session.view" then return {windows=windows,revision=7} end
    if method=="session.resize_pane" then
      assert(p.after_block_id=="sidebar")
      splits[p.before_block_id]=p.ratio
      return
    end
    assert(method=="session.new_split" and p.focus==false and p.side=="after")
    splits[p.layout.block.options.env.REX_SIDEBAR_ANCHOR]=p.ratio
    return {block_ids={"sidebar"}}
  end
}
dofile(arg[1])("/local")
assert(next(binds)==nil)
assert(actions.rex_collab_board and actions.rex_collab_sidebar and actions.rex_collab_sidebar_focus)
local result=actions.rex_collab_sidebar_enable({session_id="target",block_id="a"})
assert(result.a=="opened" and result.b=="opened" and result.c=="narrow")
assert(splits.a==1-43/200 and splits.second==0.8 and not splits.c)
assert(result.d:match("Unexpected board process") and not splits.d)
assert(sleeps==1)
""")

    def test_focus_roundtrip(self):
        script = Path(__file__).resolve().parents[1] / "integrations/board.lua"
        subprocess.run(["lua", "-", str(script)], check=True, text=True, input="""
local actions, binds = {}, {}
local focus_calls, splits, resizes, sleeps = {}, {}, {}, {}
local handles, window_by_id, windows = {}, {}, {}
local function add_window(wid, id, label)
  local block = {block_id=id, flavor="com.superlogical.terminal.shell", label=label}
  handles[id] = {size=function() return {owner="app", columns=200, desired={1}} end,
                 process=function() return {foreground={name="zsh"}} end,
                 close=function() end}
  local layer = {kind="tiled", blocks={block}, layout={block_id=id, rect={0,0,1,1}}}
  local window = {window_id=wid, layers={layer}, focused_block_id=id}
  window_by_id[wid] = window
  table.insert(windows, window)
end
add_window("w1", "a")
add_window("w2", "c")
add_window("w3", "fake", "rex-collab-sidebar")
local sidebar_seq = 0
rex = {
  action=function(a) actions[a.name]=a.run end,
  bind=function(k,v) binds[k]=v end,
  block=function(id) return handles[id] end,
  exec=function(argv)
    if argv[1]=="/bin/sleep" then
      assert(argv[2]=="0.25")
      sleeps[argv[1]]=(sleeps[argv[1]] or 0)+1
      return {ok=true}
    end
    return {ok=true, stdout="/usr/bin/python3 -B /local/scripts/board.py --sidebar\\n"}
  end,
  call=function(method,p)
    assert(p.session_id=="target")
    if method=="session.view" then
      return {windows=windows, active_window_id="w1", revision=7}
    end
    if method=="session.new_split" then
      assert(p.focus==false and p.side=="after")
      local env = p.layout.block.options.env
      sidebar_seq = sidebar_seq + 1
      local sid = "sidebar" .. sidebar_seq
      local window = window_by_id[env.REX_BOARD_WINDOW]
      table.insert(window.layers[1].blocks, {block_id=sid, flavor="com.superlogical.terminal.shell", label="rex-collab-sidebar"})
      handles[sid] = {size=function() return {owner="app", columns=60, desired={1}} end,
                      process=function() return {foreground={name="python3", pid=42, path="/usr/bin/python3"}} end,
                      close=function() end}
      splits[env.REX_SIDEBAR_ANCHOR] = p.ratio
      return {block_ids={sid}}
    end
    if method=="session.resize_pane" then
      resizes[p.before_block_id] = p.ratio
      return {}
    end
    if method=="session.focus_block" then
      table.insert(focus_calls, p)
      for _, w in ipairs(windows) do
        for _, l in ipairs(w.layers) do
          for _, b in ipairs(l.blocks) do
            if b.block_id == p.block_id then w.focused_block_id = p.block_id end
          end
        end
      end
      return {}
    end
    error("unexpected call " .. tostring(method))
  end
}
dofile(arg[1])("/local", {board="ctrl+a>b", sidebar="ctrl+a>t", sidebar_focus="ctrl+a>f"})
assert(binds["ctrl+a>b"]=="rex_collab_board" and binds["ctrl+a>t"]=="rex_collab_sidebar")
assert(binds["ctrl+a>f"]=="rex_collab_sidebar_focus")
local r = actions.rex_collab_sidebar_focus({session_id="target", block_id="a", window_id="w1"})
assert(r=="focused" and sidebar_seq==1)
assert(splits.a==1-43/200 and resizes.a==1-43/200)
assert(#focus_calls==1 and focus_calls[1].block_id=="sidebar1")
assert(sleeps["/bin/sleep"]==1)
r = actions.rex_collab_sidebar_focus({session_id="target", block_id="sidebar1", window_id="w1"})
assert(r=="returned" and #focus_calls==2 and focus_calls[2].block_id=="a")
r = actions.rex_collab_sidebar_focus({session_id="target", block_id="a", window_id="w1"})
assert(r=="focused" and sidebar_seq==1 and #focus_calls==3 and focus_calls[3].block_id=="sidebar1")
r = actions.rex_collab_sidebar_focus({session_id="target", block_id="c", window_id="w2"})
assert(r=="focused" and sidebar_seq==2 and splits.c==1-43/200 and focus_calls[4].block_id=="sidebar2")
r = actions.rex_collab_sidebar_focus({session_id="target", block_id="sidebar2", window_id="w2"})
assert(r=="returned" and focus_calls[5].block_id=="c" and #window_by_id.w1.layers[1].blocks==2)
table.remove(window_by_id.w1.layers[1].blocks, 1)
r = actions.rex_collab_sidebar_focus({session_id="target", block_id="sidebar1", window_id="w1"})
assert(r=="no_target" and #focus_calls==5)
local ok, err = pcall(actions.rex_collab_sidebar_focus, {session_id="target", block_id="fake", window_id="w3"})
assert(not ok and tostring(err):match("Unexpected board process"))
assert(#focus_calls==5 and sidebar_seq==2)
""")
