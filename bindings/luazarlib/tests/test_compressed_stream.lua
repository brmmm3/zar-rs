local zar = require("luazarlib")

local function fails(value, err, text)
    assert(value == nil and type(err) == "string" and err:find(text, 1, true), tostring(err))
end

local file = assert(io.tmpfile())
local writer = assert(zar.compressed_stream(file, "w"))
assert(writer:last_written_block() == nil)
assert(writer:write("first") == 5)
assert(writer:flush())
local first = assert(writer:last_written_block())
local next_id = assert(writer:next_write_block())
assert(#first.stream_id == 16 and first.block_index == 0)
assert(next_id.stream_id == first.stream_id and next_id.block_index == 1)
assert(writer:close())
writer = assert(zar.compressed_stream(file, "w", { next_write = next_id }))
assert(writer:write("second") == 6)
assert(writer:flush())
assert(writer:close())

assert(file:seek("set", 0))
local reader = assert(zar.compressed_stream(file, "r"))
assert(reader:read(2) == "fi")
assert(reader:last_read_block() == nil)
assert(reader:read(20) == "rst")
local read_id = assert(reader:last_read_block())
assert(read_id.stream_id == first.stream_id and read_id.block_index == first.block_index)
assert(reader:close())
reader = assert(zar.compressed_stream(file, "r", { next_read = next_id }))
assert(reader:read(100) == "second")
assert(reader:read(100) == "")
assert(reader:close())
assert(file:close())

local explicit = { stream_id = ("\1\2\3\4"):rep(4), block_index = 19 }
file = assert(io.tmpfile())
writer = assert(zar.compressed_stream(file, "w", { next_write = explicit }))
assert(writer:write("x") == 1 and writer:flush())
local id = assert(writer:last_written_block())
assert(id.stream_id == explicit.stream_id and id.block_index == explicit.block_index)
assert(writer:close())
assert(file:seek("set", 0))
reader = assert(zar.compressed_stream(file, "r", { next_read = explicit }))
local co = coroutine.create(function()
    assert(reader:read(1) == "x")
    local last = assert(reader:last_read_block())
    assert(last.stream_id == explicit.stream_id and last.block_index == explicit.block_index)
end)
local ok, coroutine_error = coroutine.resume(co)
assert(ok, coroutine_error)
assert(reader:close())
assert(file:close())

local legacy = assert(io.tmpfile())
local data = ("abc\0"):rep(300000)
writer = assert(zar.compressed_stream(legacy, "w", { legacy = true }))
local written = 0
while written < #data do
    local n = assert(writer:write(data:sub(written + 1)))
    assert(n > 0)
    written = written + n
end
assert(writer:flush())
assert(writer:last_written_block() == nil and writer:next_write_block() == nil)
assert(writer:close())
assert(legacy:seek("set", 0))
reader = assert(zar.compressed_stream(legacy, "r", { legacy = true }))
local parts = {}
while true do
    local part = assert(reader:read(2000000))
    if part == "" then break end
    assert(#part <= 1024 * 1024)
    parts[#parts + 1] = part
end
assert(table.concat(parts) == data)
assert(reader:last_read_block() == nil)
assert(reader:close())
assert(legacy:close())

local count = 0
local chunks = {}
local short = {
    write = function(_, bytes)
        local n = math.min(#bytes, 3)
        chunks[#chunks + 1] = bytes:sub(1, n)
        return n
    end,
    flush = function() count = count + 1; return true end,
}
writer = assert(zar.compressed_stream(short, "w"))
assert(writer:write("short writes") == 12)
assert(writer:flush() and count == 1)
assert(writer:close())
local encoded = table.concat(chunks)
local pos = 1
reader = assert(zar.compressed_stream({
    read = function(_, n)
        collectgarbage()
        local result = encoded:sub(pos, pos + math.min(n, 5) - 1)
        pos = pos + #result
        return result
    end,
}, "r"))
assert(reader:read(100) == "short writes")
assert(reader:close())

local failing = assert(zar.compressed_stream({
    write = function() return true end,
    flush = function() return nil, "flush failed deliberately" end,
}, "w"))
local value, err = failing:flush()
fails(value, err, "flush failed deliberately")
value, err = failing:flush()
fails(value, err, "resume on a new stream")
assert(failing:close() and failing:close())
value, err = failing:read(1)
fails(value, err, "closed")

local reentrant
reentrant = assert(zar.compressed_stream({
    flush = function()
        local result, message = reentrant:close()
        fails(result, message, "reenter")
        return nil, message
    end,
    write = function() return true end,
}, "w"))
value, err = reentrant:flush()
fails(value, err, "reenter")
assert(reentrant:close())

reader = assert(zar.compressed_stream({
    read = function() error("read failed deliberately") end,
}, "r"))
value, err = reader:read(1)
fails(value, err, "read failed deliberately")
assert(reader:close())

local weak = setmetatable({}, { __mode = "v" })
do
    local transport = { read = function() return nil end }
    weak[1] = transport
    local wrapper = assert(zar.compressed_stream(transport, "r"))
    transport = nil
    collectgarbage()
    assert(weak[1] ~= nil)
    assert(wrapper:close())
end
collectgarbage()
collectgarbage()
assert(weak[1] == nil)

do
    local transport = { read = function() return nil end }
    weak[1] = transport
    local wrapper = assert(zar.compressed_stream(transport, "r"))
    transport = nil
    wrapper = nil
end
collectgarbage()
collectgarbage()
assert(weak[1] == nil)

assert(not pcall(zar.compressed_stream, {}, "r\0x"))
assert(not pcall(zar.compressed_stream, {}, "r",
    { next_read = { stream_id = "short", block_index = 0 } }))
assert(not pcall(zar.compressed_stream, {}, "r",
    { legacy = true, next_read = { stream_id = ("\0"):rep(16), block_index = 0 } }))
assert(not pcall(zar.compressed_stream, {}, "r",
    { next_read = { stream_id = ("\0"):rep(16), block_index = 4294967296 } }))
print("luazarlib compressed transport tests passed")
