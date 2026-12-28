"""Read a fresh Rex inventory or one navigation target in a single CLI process."""

import json
import os
import select
import subprocess
import time

if __package__:
    from .board_common import full_id, read_rex, require
else:
    from board_common import full_id, read_rex, require


# Each invocation owns its attachments. A failed RPC aborts the entire read.
_QUERY = r"""
local function call(method, args)
  local result, err = rex.call(method, args)
  assert(result, err or method)
  return result
end

local function probe(sid, bid)
  local args = {session_id=sid, block_id=bid, method="process"}
  local proc = call("block.method", args).foreground
  args.method = "program_resume_records"
  local records = assert(call("block.method", args).records, "Missing resume records")
  return {session_id=sid, block_id=bid, foreground=proc or false, records=records}
end

local function inspect(sid)
  local args = {session_id=sid}
  local view = assert(call("session.attach", args).view)
  assert(view.session_id == sid, "Session changed")
  local blocks = assert(call("session.list_blocks", args).blocks)
  return view, blocks
end

local function locate(sid, bid)
  local _, blocks = inspect(sid)
  for _, b in ipairs(blocks) do
    if b.block_id == bid then
      return b
    end
  end
  error("Missing target block")
end

if rex.args.bid then
  if rex.args.instance then
    assert(call("server.status").instance_id == rex.args.instance, "Rex server changed")
  end
  local sid, bid = rex.args.sid, rex.args.bid
  local function target()
    local b = locate(sid, bid)
    local result = probe(sid, bid)
    result.window_id = assert(b.window_id, "Missing target window")
    return result
  end
  local first = target()
  if not rex.args.board then return first end

  -- Python validates each fresh observation before authorizing exactly one action.
  local function gate(result, action)
    print(assert(rex.json.encode(result)))
    io.flush()
    assert(io.read() == action, "Navigation cancelled")
  end
  local origin = rex.args.origin
  local source = locate(origin, rex.args.board)
  if origin ~= sid or source.window_id ~= first.window_id then
    first.client = assert(source.owner, "Missing board owner")
    gate(first, "select")
    local reply = call("client.perform", {client_id=first.client, action="session.select",
      args={session_id=sid, window_id=first.window_id}, origin="cli", timeout_ms=4000})
    assert(reply.performed_by == first.client, "Board owner changed")
    first = target()
  end
  gate(first, "focus")
  call("session.focus_block", {session_id=sid, block_id=bid})
  return
end

local status = call("server.status")
assert(status.instance_id == rex.args.instance, "Rex server changed")
local sessions = assert(call("session.list").sessions)
assert(#sessions == status.session_count, "Session inventory changed")
local probes = {}
for _, s in ipairs(sessions) do
  local sid = s.session_id
  s.view, s.blocks = inspect(sid)
  for _, b in ipairs(s.blocks) do
    if not b.flavor or b.flavor == rex.args.terminal then
      probes[b.block_id] = probe(sid, b.block_id)
    end
  end
end
return {instance=status.instance_id, count=status.session_count, sessions=sessions, probes=probes}
"""


def _read(deadline, **args):
    result = json.loads(read_rex(deadline, "do", "-e", _QUERY, "--args", json.dumps(args), "--json"))
    require(isinstance(result, dict), "Invalid Rex snapshot")
    return result


def _array(value):
    # The Lua bridge encodes an empty table as a JSON object, including for lists.
    if value == {}:
        return []
    require(isinstance(value, list), "Invalid Rex snapshot list")
    return value


def scan(deadline, instance, terminal):
    result = _read(deadline, instance=instance, terminal=terminal)
    require(result.get("instance") == instance, "Rex server changed")
    sessions = _array(result.get("sessions"))
    require(result.get("count") == len(sessions), "Incomplete Rex inventory")
    for session in sessions:
        require(isinstance(session, dict) and isinstance(session.get("view"), dict), "Invalid session view")
        session["blocks"] = _array(session.get("blocks"))
    probes = result.get("probes")
    require(isinstance(probes, dict), "Missing Rex probes")
    return sessions, probes


def evidence(item, sid, bid):
    require(isinstance(item, dict) and item.get("session_id") == sid and item.get("block_id") == bid,
            "Missing or mismatched Rex block")
    proc = item.get("foreground")
    require(proc is False or isinstance(proc, dict), "Invalid Rex process")
    records = _array(item.get("records"))
    require(all(isinstance(record, dict) for record in records), "Invalid resume record")
    return (None if proc is False else proc), records


def target(deadline, sid, bid, *, instance=None):
    result = _read(deadline, sid=sid, bid=bid, instance=instance)
    return _target(result, sid, bid)


def _target(result, sid, bid):
    proc, records = evidence(result, sid, bid)
    require(isinstance(result.get("window_id"), str), "Missing target window")
    window = full_id(result["window_id"], "window")
    return window, proc, records


def _observation(stream, deadline):
    # Each gate waits for our answer, so there can be only one outstanding line.
    line = bytearray()
    while not line.endswith(b"\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            raise TimeoutError("Rex navigation timed out")
        chunk = os.read(stream.fileno(), 65536)
        require(chunk, "Rex navigation interrupted")
        line.extend(chunk)
    return json.loads(line)


def navigate(origin, board, sid, bid, verify):
    args = dict(origin=full_id(origin, "session"), board=full_id(board, "block"), sid=sid, bid=bid)
    cmd = ["rex", "--autostart=false", "do", "-e", _QUERY, "--args", json.dumps(args)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child:
        try:
            first = _observation(child.stdout, time.monotonic() + 5)
            window = verify(*_target(first, sid, bid))
            if "client" in first:
                require(isinstance(first["client"], str), "Missing Rex board owner")
                full_id(first["client"], "client")
                child.stdin.write(b"select\n")
                child.stdin.flush()
                second = _observation(child.stdout, time.monotonic() + 9)
                require(verify(*_target(second, sid, bid)) == window, "Target moved to another window")
            else:
                require(origin == sid, "Missing Rex board owner")
            child.stdin.write(b"focus\n")
            child.stdin.flush()
            require(child.wait(timeout=4) == 0, "Rex focus failed")
        finally:
            if child.poll() is None:
                child.kill()
