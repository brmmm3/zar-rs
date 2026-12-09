local zar = require("luazarlib")

local input = os.tmpname()
local archive = os.tmpname()
assert(os.remove(archive))
local name = input:match("([^/\\]+)$")

local function run()
    local file = assert(io.open(input, "wb"))
    assert(file:write("data"))
    assert(file:close())
    assert(zar.execute_json("create_archive",
        string.format('{"archive":%q,"paths":[%q]}', archive, input)))
    local before = assert(io.open(archive, "rb"))
    local original = assert(before:read("*a"))
    assert(before:close())
    local value, err = zar.rename_archive_entries(archive, { { from = "../bad", to = "moved" } })
    assert(value == nil and type(err) == "string")
    value, err = zar.rename_archive_entries(archive, { [1] = { from = name, to = "moved" },
        [3] = { from = name, to = "other" } })
    assert(value == nil and err:find("dense", 1, true))
    value, err = zar.rename_archive_entries(archive, { { from = name, to = "moved" } },
        { base = archive .. ".missing" })
    assert(value == nil and type(err) == "string")
    value, err = zar.rename_archive_entries(archive, { { from = name, to = "moved" } },
        { password = "", passwords = { default = "other" } })
    assert(value == nil and err:find("only once", 1, true))
    value, err = zar.rename_archive_entries(archive, { { from = name, to = "moved" } },
        { passwords = { ["00000001"] = true } })
    assert(value == nil and err:find("byte strings", 1, true))
    before = assert(io.open(archive, "rb"))
    assert(before:read("*a") == original)
    assert(before:close())
    assert(zar.rename_archive_entries(archive, { { from = name, to = "moved" } }))
    local contents = assert(zar.execute_json("extract_archive_to_memory",
        string.format('{"archive":%q}', archive)))
    assert(contents:find('"moved":[100,97,116,97]', 1, true))
    local secret = string.char(0, 255, 42)
    assert(zar.rename_archive_entries(archive, { { from = "moved", to = "encrypted" } },
        { password = secret, aead = "chacha20-poly1305" }))
    value, err = zar.rename_archive_entries(archive, { { from = "encrypted", to = "bad" } },
        { password = "wrong" })
    assert(value == nil and type(err) == "string")
    assert(zar.rename_archive_entries(archive, { { from = "encrypted", to = "empty" } },
        { password = "", passwords = { ["00000003"] = secret } }))
    assert(zar.rename_archive_entries(archive, { { from = "empty", to = "final" } },
        { passwords = { ["00000003"] = secret, ["00000004"] = "" } }))
    local info = assert(zar.execute_json("info_archive", string.format('{"archive":%q}', archive)))
    local _, encrypted = info:gsub('"header_encrypted":true', "")
    local _, plain = info:gsub('"header_encrypted":false', "")
    assert(encrypted == 2 and plain == 3)
end

local ok, err = xpcall(run, debug.traceback)
os.remove(input)
os.remove(archive)
assert(ok, err)
print("Lua rename tests passed")
