local zar = require("luazarlib")

local paths = {}
local function temporary(suffix)
    local name = os.tmpname()
    assert(os.remove(name))
    name = name .. suffix
    paths[#paths + 1] = name
    return name
end

local function check_error(value, message, fragment)
    assert(value == nil, "expected failure")
    assert(type(message) == "string" and message:find(fragment, 1, true), tostring(message))
end

local function run()
    local input = temporary(".txt")
    local second = temporary(".txt")
    local archive = temporary(".zar")
    local file = assert(io.open(input, "wb"))
    assert(file:write("hello\0Lua"))
    assert(file:close())
    file = assert(io.open(second, "wb"))
    assert(file:write("second"))
    assert(file:close())
    local name = input:match("([^/\\]+)$")
    local second_name = second:match("([^/\\]+)$")

    local binary_archive = temporary(".zar")
    local binary_password = zar.array { 255, 0, 128 }
    assert(zar.create_archive { archive = binary_archive, paths = { input }, password = binary_password })
    local binary_contents = assert(zar.extract_archive_to_memory {
        archive = binary_archive, passwords = { ["00000001"] = binary_password },
    })
    assert(string.char(table.unpack(binary_contents[name])) == "hello\0Lua")

    local result = assert(zar.create_archive {
        archive = archive, paths = { input }, block_size = 65536,
    })
    assert(result.block_size == 65536)
    local listing = assert(zar.list_archive { archive = archive })
    assert(#listing == 1 and listing[1].path == name)
    local detailed = assert(zar.list_archive { archive = archive, details = true })
    assert(type(detailed[1].details.compression_ratio) == "number")
    local info = assert(zar.info_archive { archive = archive, include_blocks = true })
    assert(#info[1].blocks > 0 and info[1].header_changes.files_added_or_updated == 1)
    local matches = assert(zar.grep_archive {
        archive = archive, file_filter = "*.txt", pattern = "hello",
    })
    assert(#matches == 1 and matches[1].path == name and matches[1].lines[1].is_match)
    assert(zar.check_archive { archive = archive }.commits == 1)
    local raw = assert(zar.execute_json("check_archive",
        require("dkjson").encode { archive = archive }))
    assert(raw:find('"commits":1', 1, true))
    local contents = assert(zar.extract_archive_to_memory { archive = archive })
    assert(string.char(table.unpack(contents[name])) == "hello\0Lua")

    assert(zar.add_archive { archive = archive, paths = { second } })
    assert(#assert(zar.info_archive { archive = archive }) == 2)
    local removed = temporary(".zar")
    assert(zar.remove_archive_commits(archive, { "00000002" }, { output = removed }) == true)
    assert(zar.check_archive { archive = archive }.commits == 2)
    assert(zar.check_archive { archive = removed }.commits == 1)
    local value, err = zar.remove_archive_commits(archive, { "bad" })
    check_error(value, err, "commit ID")
    assert(zar.remove_archive { archive = archive, paths = { second_name } })
    assert(#assert(zar.list_archive { archive = archive }) == 1)
    assert(zar.update_custom_metadata {
        archive = archive, set = { project = "lua", revision = 3 },
    } == zar.null)
    local metadata = assert(zar.read_custom_metadata { archive = archive })
    assert(metadata.project == "lua" and metadata.revision == 3)

    local overlay, combined = temporary(".zar"), temporary(".zar")
    assert(zar.create_overlay_archive { base = archive, overlay = overlay } == zar.null)
    assert(zar.add_overlay { base = archive, overlay = overlay, paths = { second } })
    assert(zar.remove_overlay_entries { base = archive, overlay = overlay, paths = { name } } == zar.null)
    assert(zar.update_overlay_custom_metadata {
        base = archive, overlay = overlay, set = { project = "overlay" }, remove = { "revision" },
    } == zar.null)
    metadata = assert(zar.read_custom_metadata_with_overlay { base = archive, overlay = overlay })
    assert(metadata.project == "overlay" and metadata.revision == nil)
    listing = assert(zar.list_archive_with_overlay { base = archive, overlay = overlay })
    assert(#listing == 1 and listing[1].path == second_name)
    assert(zar.combine_archives { base = archive, overlay = overlay, destination = combined } == zar.null)
    assert(#assert(zar.list_archive { archive = combined }) == 1)

    local encrypted = temporary(".zar")
    assert(zar.create_archive { archive = encrypted, paths = { input }, password = "old" })
    assert(zar.change_encryption_for_commits {
        archive = encrypted, from_id = "00000001", to_id = "00000001",
        password = "old", new_password = "new", strict = true,
    } == zar.null)
    assert(assert(zar.list_archive { archive = encrypted, password = "new" })[1].path == name)
    local failure, message = zar.list_archive { archive = encrypted, password = "old" }
    assert(failure == nil and type(message) == "string")

end

local function errors_and_streaming()
    local value, err = zar.execute("unknown", {})
    check_error(value, err, "unknown")
    value, err = zar.execute_json("list_archive", "not JSON")
    check_error(value, err, "JSON")
    value, err = zar.execute("list_archive", { [1] = "bad" })
    check_error(value, err, "string keys")
    assert(not pcall(zar.execute_json, "list_archive\0bad", "{}"))
    assert(not pcall(zar.execute_json, "list_archive", "{}\0bad"))
    assert(not pcall(zar.extract_single_file_to_writer, {}, "bad\0path", {}))
    assert(require("dkjson").encode(zar.array({})) == "[]")
    assert(require("dkjson").encode(zar.object({})) == "{}")
    local entries_archive = assert(io.tmpfile())
    assert(zar.create_archive_from_readers(entries_archive, {}, {
        directories = { "empty" },
        entries = { { type = "symlink", path = "link", target = "empty" } },
        entry_metadata = { { path = "empty", platform = "unix", permissions = 448 } },
    }))
    local limits = {
        max_archive_bytes = 1000000, max_commits = 20, max_total_header_size = 1000000,
        max_frame_payload_size = 1000000, max_uncompressed_block_size = 1000000,
        max_blocks = 100, max_logical_header_size = 1000000, max_memory_kib = 0,
        max_iterations = 0, max_parallelism = 0, max_total_kib_iterations = 0,
    }
    local listed = assert(zar.inspect_archive_stream(entries_archive, "list", { limits = limits }))
    local names = {}
    for _, entry in ipairs(listed) do names[entry.path] = true end
    assert(names.empty and names.link)
    assert(entries_archive:close())
    value, err = zar.create_archive_from_readers({}, {}, false)
    check_error(value, err, "options")
    value, err = zar.create_archive_from_readers({}, { [1] = {}, [3] = {} })
    check_error(value, err, "dense array")
    value, err = zar.create_archive_from_readers({}, { unexpected = {} })
    check_error(value, err, "dense array")
    value, err = zar.execute("list_archive", { archive = function() end })
    check_error(value, err, "type")
    local cyclic = {}; cyclic.self = cyclic
    value, err = zar.execute("list_archive", cyclic)
    check_error(value, err, "cycle")
    value, err = zar.update_custom_metadata { archive = "ignored", set = { value = math.huge } }
    check_error(value, err, "finite")

    local archive = assert(io.tmpfile())
    local source = assert(io.tmpfile())
    local content = ("binary\0data"):rep(15000)
    assert(source:write(content))
    assert(source:seek("set", 0))
    assert(zar.create_archive_from_readers(archive, {
        { path = "dir/data.bin", reader = source },
        { path = "empty", reader = { read = function() return nil end } },
    }, { block_size = 65536, password = "secret", aead = "chacha20-poly1305" }))

    local output = assert(io.tmpfile())
    local count = assert(zar.extract_single_file_to_writer(
        archive, "dir/data.bin", output, { password = "secret" }))
    assert(count == #content)
    assert(output:seek("set", 0))
    assert(output:read("*a") == content)
    value, err = zar.extract_single_file_to_writer(archive, "dir/data.bin", output,
        { password = "wrong" })
    assert(value == nil and type(err) == "string")

    local chunks = {}
    local writer = {
        write = function(_, data)
            local n = math.min(#data, 37)
            chunks[#chunks + 1] = data:sub(1, n)
            return n
        end,
    }
    count = assert(zar.extract_single_file_to_writer(
        archive, "dir/data.bin", writer, { password = "secret" }))
    assert(count == #content and table.concat(chunks) == content)

    local written = 0
    local broken = {
        write = function(_, data)
            if written > 0 then error("writer failed deliberately") end
            written = math.min(#data, 11)
            return written
        end,
    }
    local partial
    value, err, partial = zar.extract_single_file_to_writer(
        archive, "dir/data.bin", broken, { password = "secret" })
    check_error(value, err, "writer failed deliberately")
    assert(partial == written and partial == 11)

    value, err = zar.extract_single_file_to_writer(archive, "missing", output,
        { password = "secret" })
    assert(value == nil and type(err) == "string")
    local failing_archive = assert(io.tmpfile())
    value, err = zar.create_archive_from_readers(failing_archive, {
        { path = "broken", reader = { read = function() error("reader failed deliberately") end } },
    }, { block_size = 65536 })
    check_error(value, err, "reader failed deliberately")
    assert(failing_archive:close())
    local mixed_archive = assert(io.tmpfile())
    value, err = zar.create_archive_from_readers(mixed_archive, {
        { path = "broken", reader = { read = function() return "data", "read failed" end } },
    }, { block_size = 65536 })
    check_error(value, err, "read failed")
    assert(mixed_archive:close())
    local oversized_archive = assert(io.tmpfile())
    value, err = zar.create_archive_from_readers(oversized_archive, {
        { path = "broken", reader = { read = function(_, n) return ("x"):rep(n + 1) end } },
    }, { block_size = 65536 })
    check_error(value, err, "too many bytes")
    assert(oversized_archive:close())
    value, err = zar.create_archive_from_readers(
        { seek = function() error("seek failed deliberately") end, write = function() return true end },
        {})
    check_error(value, err, "seek failed deliberately")
    assert(source:close())
    assert(output:close())
    assert(archive:close())
end

local function controls()
    local input, archive = temporary(".txt"), temporary(".zar")
    local file = assert(io.open(input, "wb"))
    assert(file:write(("callback-data"):rep(30000)))
    assert(file:close())
    local events, cancellations = 0, 0
    local result, err = zar.create_archive({ archive = archive, paths = { input } }, {
        on_progress = function(kind, message, value)
            assert(math.type(kind) == "integer" and type(message) == "string")
            assert(math.type(value) == "integer" and value >= 0)
            events = events + 1
        end,
        is_cancelled = function() cancellations = cancellations + 1; return false end,
    })
    assert(result, err)
    assert(events > 0 and cancellations > 0)

    local nested = false
    result, err = zar.check_archive({ archive = archive }, { on_progress = function()
        if not nested then
            nested = true
            assert(zar.check_archive({ archive = archive }, { on_progress = function() end }))
        end
    end })
    assert(result, err)
    assert(nested)

    local confirmations = 0
    result, err = zar.extract_archive({ archive = archive, destination = input:match("^(.*)/"),
        existing = "ask" }, {
        confirm_overwrite = function(prompt)
            assert(type(prompt) == "string")
            confirmations = confirmations + 1
            return "no"
        end,
    })
    assert(result, err)
    assert(confirmations == 1)
    file = assert(io.open(input, "rb"))
    assert(#assert(file:read("a")) == 390000)
    assert(file:close())

    result, err = zar.check_archive({ archive = archive }, { is_cancelled = function() return true end })
    check_error(result, err, "cancel")
    local failure = {}
    result, err = zar.check_archive({ archive = archive }, { on_progress = function() error(failure) end })
    assert(result == nil and err == failure)
    result, err = zar.check_archive({ archive = archive }, { is_cancelled = function() return 1 end })
    check_error(result, err, "boolean")
    result, err = zar.extract_archive({ archive = archive, destination = input:match("^(.*)/"),
        existing = "ask" }, { confirm_overwrite = function() return "yes\0no" end })
    check_error(result, err, "decision")
    result, err = zar.check_archive({ archive = archive }, { on_progress = function() error(nil) end })
    check_error(result, err, "nil error")
    local thread = coroutine.create(function()
        return zar.check_archive({ archive = archive }, { on_progress = function() coroutine.yield() end })
    end)
    local ok
    ok, result, err = coroutine.resume(thread)
    assert(ok and result == nil and type(err) == "string" and err:find("yield", 1, true))
    assert(coroutine.status(thread) == "dead")
    assert(not pcall(zar.check_archive, { archive = archive }, { on_progress = "bad" }))
    assert(zar.info_archive({ archive = archive }, {}))

    local second = temporary(".txt")
    file = assert(io.open(second, "wb"))
    assert(file:write("second"))
    assert(file:close())
    assert(zar.add_archive { archive = archive, paths = { second } })
    file = assert(io.open(archive, "rb"))
    local data = assert(file:read("a"))
    assert(file:close())
    local bytes = zar.array({})
    for i = 1, #data do bytes[i] = data:byte(i) end
    local limits = {
        max_archive_bytes = 2000000, max_commits = 20, max_total_header_size = 1000000,
        max_frame_payload_size = 1000000, max_uncompressed_block_size = 1000000,
        max_blocks = 100, max_logical_header_size = 1000000,
        max_memory_kib = 0, max_iterations = 0, max_parallelism = 0,
        max_total_kib_iterations = 0,
    }
    local second_name = second:match("([^/\\]+)$")
    local extracted = assert(zar.extract_archive_bytes {
        archive_bytes = bytes, limits = limits, max_total_size = 6, include_files = { second_name },
    })
    assert(string.char(table.unpack(extracted[second_name])) == "second")
    local byte_progress = 0
    local byte_options = { archive_bytes = bytes, limits = limits }
    assert(zar.list_archive_bytes(byte_options, {
        on_progress = function(kind, _, value) if kind == 1 then byte_progress = byte_progress + value end end,
    }))
    assert(byte_progress > 0)
    byte_progress = 0
    result, err = zar.list_archive_bytes(byte_options, {
        on_progress = function(kind, _, value) if kind == 1 then byte_progress = byte_progress + value end end,
        is_cancelled = function() return byte_progress > 0 end,
    })
    check_error(result, err, "cancel")
    assert(byte_progress > 0)
    local byte_failure = {}
    result, err = zar.list_archive_bytes(byte_options, { on_progress = function() error(byte_failure) end })
    assert(result == nil and err == byte_failure)
    file = assert(io.open(archive, "rb"))
    local ids = assert(zar.inspect_archive_stream(file, "commit_ids", { limits = limits }))
    assert(ids[1] == "00000001" and ids[2] == "00000002")
    local progress = 0
    assert(zar.inspect_archive_stream(file, "list", { limits = limits }, {
        on_progress = function(kind, _, value) if kind == 1 then progress = progress + value end end,
    }))
    assert(progress > 0)
    result, err = zar.inspect_archive_stream(file, "list", { limits = limits }, {
        is_cancelled = function() return true end,
    })
    check_error(result, err, "cancel")
    progress = 0
    result, err = zar.inspect_archive_stream(file, "list", { limits = limits }, {
        on_progress = function(kind, _, value) if kind == 1 then progress = progress + value end end,
        is_cancelled = function() return progress > 0 end,
    })
    check_error(result, err, "cancel")
    assert(progress > 0)
    local callback_failure = {}
    result, err = zar.inspect_archive_stream(file, "list", { limits = limits }, {
        on_progress = function() error(callback_failure) end,
    })
    assert(result == nil and err == callback_failure)
    assert(not pcall(zar.inspect_archive_stream, file, "list", { limits = limits }, {
        confirm_overwrite = function() return "yes" end,
    }))
    assert(#assert(zar.inspect_archive_stream(file, "list", { limits = limits })) == 2)
    extracted = assert(zar.inspect_archive_stream(file, "extract", {
        limits = limits, max_total_size = 6, include_files = { second_name },
    }))
    assert(string.char(table.unpack(extracted[second_name])) == "second")
    assert(file:close())
    result, err = zar.inspect_archive_stream({
        seek = function() error("reader seek failed") end,
        read = function() return "" end,
    }, "list", { limits = limits })
    check_error(result, err, "reader seek failed")
    result, err = zar.extract_archive_bytes {
        archive_bytes = bytes, limits = limits, max_total_size = 5, include_files = { second_name },
    }
    check_error(result, err, "limit")
    local output = assert(zar.join_archive_bytes {
        archive_bytes = bytes, from_id = "00000001", to_id = "00000002", limits = limits,
    })
    local joined = temporary(".zar")
    file = assert(io.open(joined, "wb"))
    for _, byte in ipairs(output) do assert(file:write(string.char(byte))) end
    assert(file:close())
    assert(#assert(zar.list_archive { archive = joined }) == 2)
    limits.max_archive_bytes = 1
    result, err = zar.join_archive_bytes {
        archive_bytes = bytes, from_id = "00000001", to_id = "00000002", limits = limits,
    }
    check_error(result, err, "limit")
end

local ok, failure = xpcall(function()
    run()
    errors_and_streaming()
    controls()
end, debug.traceback)
for _, path in ipairs(paths) do os.remove(path) end
if not ok then error(failure) end
print("luazarlib tests passed")
