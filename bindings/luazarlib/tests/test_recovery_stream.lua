local zar = require("luazarlib")
local options = { max_reconnects = 2, reconnect_delay_ms = 0 }

local function fails(value, err, text)
    assert(value == nil and type(err) == "string" and err:find(text, 1, true), tostring(err))
end

local function source(data)
    local pos = 1
    return {
        read = function(_, n)
            local bytes = data:sub(pos, pos + math.min(n, 7) - 1)
            pos = pos + #bytes
            return bytes
        end,
    }
end

local function block(data, id)
    local chunks = {}
    local encoder = assert(zar.compressed_stream({
        write = function(_, bytes) chunks[#chunks + 1] = bytes; return #bytes end,
        flush = function() return true end,
    }, "w", { next_write = id }))
    assert(encoder:write(data) == #data)
    assert(encoder:flush())
    assert(encoder:close())
    return table.concat(chunks)
end

local function identify(encoded)
    local reader = assert(zar.compressed_stream(source(encoded), "r"))
    assert(reader:read(1024) ~= "")
    local id = assert(reader:last_read_block())
    assert(reader:close())
    return id
end

local connections, closed, packets = 0, 0, {}
local weak = setmetatable({}, { __mode = "v" })
local function sender_connection()
    connections = connections + 1
    local connection_number = connections
    local pending, response = "", ""
    local object = {
        write = function(_, bytes)
            local n = math.min(#bytes, 9)
            pending = pending .. bytes:sub(1, n)
            return n
        end,
        flush = function()
            collectgarbage()
            assert(weak[connection_number] ~= nil)
            if pending == "ZARREC01" then
                pending = ""
                return true
            end
            local length = string.unpack("<I4", pending)
            if length == 0 then
                local id, count = string.unpack("<c16I8", pending, 5)
                response = string.pack("<Bc16I8", 2, id, count)
            else
                local encoded = pending:sub(5)
                assert(#encoded == length)
                packets[#packets + 1] = encoded
                local id = identify(encoded)
                response = string.pack("<Bc16I4", 1, id.stream_id, id.block_index)
            end
            pending = ""
            return true
        end,
        read = function(_, n)
            if connection_number == 1 then
                return nil, "lost acknowledgement", "connection-reset"
            end
            local bytes = response:sub(1, math.min(n, 3))
            response = response:sub(#bytes + 1)
            return bytes
        end,
        close = function() closed = closed + 1; return true end,
    }
    weak[connection_number] = object
    return object
end
assert(zar.send_recoverable_stream(source("sender\0payload"), sender_connection, options))
assert(connections == 2 and closed == 2 and #packets == 2 and packets[1] == packets[2])
collectgarbage()
collectgarbage()
assert(weak[1] == nil and weak[2] == nil)

local id = { stream_id = ("\1\2\3\4"):rep(4), block_index = 0 }
local encoded = block("receiver\0payload", id)
local frame = string.pack("<I4", #encoded) .. encoded
local ending = string.pack("<I4c16I8", 0, id.stream_id, 1)
local inputs = { "ZARREC01" .. frame, "ZARREC01" .. frame .. ending }
local received, acks, attempts = {}, {}, 0
local destination = {
    write = function(_, bytes)
        local n = math.min(#bytes, 4)
        received[#received + 1] = bytes:sub(1, n)
        return n
    end,
}
local function receiver_connection()
    attempts = attempts + 1
    local number = attempts
    local input = inputs[number]
    return {
        read = function(_, n)
            local bytes = input:sub(1, math.min(n, 5))
            input = input:sub(#bytes + 1)
            return bytes
        end,
        write = function(_, bytes)
            if number == 1 then return nil, "ack lost", "broken-pipe" end
            local n = math.min(#bytes, 6)
            acks[#acks + 1] = bytes:sub(1, n)
            return n
        end,
        flush = function() return true end,
        close = function() return true end,
    }
end
assert(zar.receive_recoverable_stream(destination, receiver_connection, options))
assert(attempts == 2 and table.concat(received) == "receiver\0payload")
assert(table.concat(acks) == string.pack("<Bc16I4", 1, id.stream_id, 0)
    .. string.pack("<Bc16I8", 2, id.stream_id, 1))

local function connect_failure(message, kind)
    local calls = 0
    local value, err = zar.send_recoverable_stream(source(""), function()
        calls = calls + 1
        return nil, message, kind
    end, options)
    return value, err, calls
end
local value, err, calls = connect_failure("offline", "connection-refused")
fails(value, err, "offline")
assert(calls == 3)
value, err, calls = connect_failure("fatal", nil)
fails(value, err, "fatal")
assert(calls == 1)
value, err, calls = connect_failure("bad", "timed-out\0extra")
fails(value, err, "unknown recovery error kind")
assert(calls == 1)
value, err, calls = connect_failure("bad", "unknown")
fails(value, err, "unknown recovery error kind")
assert(calls == 1)

local cleanup_calls = 0
value, err, calls = zar.send_recoverable_stream(source(""), function()
    return {
        write = function() return nil, "write failed", "connection-reset" end,
        flush = function() return true end,
        close = function()
            cleanup_calls = cleanup_calls + 1
            return nil, "close failed " .. cleanup_calls
        end,
    }
end, { max_reconnects = 1, reconnect_delay_ms = 0 })
fails(value, err, "write failed")
assert(cleanup_calls == 2 and #calls == 2)
assert(calls[1]:find("close failed 1", 1, true) and calls[2]:find("close failed 2", 1, true))

local success_cleanup = {
    write = function(_, bytes) return #bytes end,
    flush = function() return true end,
    read = function() return "" end,
    close = function() return nil, "cleanup only" end,
}
local empty_id = ("\0"):rep(16)
local empty_packet = "ZARREC01" .. string.pack("<I4c16I8", 0, empty_id, 0)
local input = empty_packet
success_cleanup.read = function(_, n)
    local bytes = input:sub(1, n)
    input = input:sub(#bytes + 1)
    return bytes
end
value, err, calls = zar.receive_recoverable_stream(destination, function()
    return success_cleanup
end, options)
fails(value, err, "cleanup failed")
assert(#calls == 1 and calls[1]:find("cleanup only", 1, true))

attempts = 0
value, err, calls = zar.send_recoverable_stream(source(""), function()
    attempts = attempts + 1
    return {
        write = function() return nil, "bad transport kind", "invalid" end,
        close = function() error("close raised") end,
    }
end, options)
fails(value, err, "unknown recovery error kind")
assert(attempts == 1 and #calls == 1 and calls[1]:find("close raised", 1, true))

attempts = 0
input = "ZARREC01" .. frame
value, err = zar.receive_recoverable_stream({
    write = function() return nil, "destination failed" end,
}, function()
    attempts = attempts + 1
    return {
        read = function(_, n)
            local bytes = input:sub(1, n)
            input = input:sub(#bytes + 1)
            return bytes
        end,
        write = function(_, bytes) return #bytes end,
        flush = function() return true end,
        close = function() return true end,
    }
end, options)
fails(value, err, "destination failed")
assert(attempts == 1)

value, err = zar.send_recoverable_stream(source(""), function() error("connector raised") end, options)
fails(value, err, "connector raised")
value, err = zar.send_recoverable_stream({ read = function() error("source failed") end },
    function() error("must not connect") end, options)
fails(value, err, "source failed")
local coroutine_test = coroutine.create(function()
    local result, message = zar.send_recoverable_stream(source(""), function()
        return {
            write = function() coroutine.yield() end,
            close = function() return true end,
        }
    end, options)
    fails(result, message, "yield")
end)
local ok, coroutine_error = coroutine.resume(coroutine_test)
assert(ok, coroutine_error)
assert(coroutine.status(coroutine_test) == "dead")
value, err = zar.send_recoverable_stream(source(""), function() return {} end,
    { max_reconnects = -1 })
fails(value, err, "max_reconnects")
value, err = zar.send_recoverable_stream(source(""), function() return {} end,
    { reconnect_delay_ms = 1.5 })
fails(value, err, "reconnect_delay_ms")
print("luazarlib recovery transport tests passed")
