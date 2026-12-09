#include "cxxzarlib/src/lib.rs.h"
#include "cxxzarlib/controls.hpp"
#include "rust/cxx.h"

#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;

namespace {

void require(bool condition, const std::string &message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

std::string invoke(const std::string &operation, const std::string &request) {
    try {
        auto response = cxxzarlib::execute_json(operation, request);
        return static_cast<std::string>(response);
    } catch (const rust::Error &error) {
        throw std::runtime_error(operation + " failed: " + error.what());
    }
}

void expect_error(const std::string &operation, const std::string &request,
                  const std::string &message_fragment) {
    try {
        (void)cxxzarlib::execute_json(operation, request);
        throw std::runtime_error(operation + " unexpectedly succeeded");
    } catch (const rust::Error &error) {
        require(std::string(error.what()).find(message_fragment) != std::string::npos,
                "expected error containing '" + message_fragment + "', got '" +
                    error.what() + "'");
    }
}

void test_request_validation() {
    expect_error("not_an_operation", "{}", "unknown operation");
    expect_error("info_archive", "{", "invalid request JSON");
    expect_error("info_archive", "[]", "request JSON must be an object");
}

void write_file(const fs::path &path, const std::string &contents) {
    std::ofstream file(path, std::ios::binary);
    require(file.good(), "could not open file for writing: " + path.string());
    file.write(contents.data(), static_cast<std::streamsize>(contents.size()));
    require(file.good(), "could not write file: " + path.string());
}

std::string read_file(const fs::path &path) {
    std::ifstream file(path, std::ios::binary);
    require(file.good(), "could not open file for reading: " + path.string());
    return std::string(std::istreambuf_iterator<char>(file), {});
}

void copy_file(const fs::path &source, const fs::path &destination) {
    fs::copy_file(source, destination);
}

void require_same_file(const fs::path &left, const fs::path &right) {
    require(read_file(left) == read_file(right),
            "files differ: " + left.string() + " and " + right.string());
}

void create_fixture() {
    fs::create_directories("input/nested");
    write_file("input/alpha.txt", "alpha contents");
    std::string bytes;
    for (unsigned index = 0; index < 128; ++index) {
        bytes.push_back(static_cast<char>(index));
    }
    write_file("input/nested/beta.bin", bytes);
    write_file("input/empty.txt", "");
}

void test_json_binary_passwords() {
    write_file("binary-password-input", "secret");
    invoke("create_archive", R"({"archive":"binary-password.zar","paths":["binary-password-input"],"password":[255,0,128]})");
    const auto listing = invoke("list_archive", R"({"archive":"binary-password.zar","passwords":{"00000001":[255,0,128]}})");
    require(listing.find("binary-password-input") != std::string::npos, "binary password did not unlock archive");
    expect_error("list_archive", R"({"archive":"binary-password.zar","password":[256]})", "bytes");
}

void test_progress_callbacks() {
    write_file("callback-input", "new");
    invoke("create_archive", R"({"archive":"callback.zar","paths":["callback-input"]})");
    fs::create_directories("callback-output");
    write_file("callback-output/callback-input", "old");
    const std::string request = R"({"archive":"callback.zar","destination":"callback-output","existing":"ask"})";
    std::atomic<int> events{0}, prompts{0};
    cxxzarlib::ArchiveCallbacks callbacks;
    callbacks.on_progress = [&](cxxzarlib::ProgressEvent, const std::string &, std::uint64_t) { ++events; };
    callbacks.confirm_overwrite = [&](const std::string &) {
        ++prompts;
        return cxxzarlib::OverwriteDecision::No;
    };
    cxxzarlib::execute_json_with_callbacks("extract_archive", request, callbacks);
    require(events > 0 && prompts == 1, "callbacks not invoked");
    require(read_file("callback-output/callback-input") == "old", "overwrite declined");
    callbacks.confirm_overwrite = [](const std::string &) { return cxxzarlib::OverwriteDecision::Yes; };
    cxxzarlib::execute_json_with_callbacks("extract_archive", request, callbacks);
    require(read_file("callback-output/callback-input") == "new", "overwrite accepted");
    callbacks.is_cancelled = [] { return true; };
    try {
        cxxzarlib::execute_json_with_callbacks("check_archive", R"({"archive":"callback.zar"})", callbacks);
        throw std::logic_error("cancellation was ignored");
    } catch (const std::runtime_error &error) {
        require(std::string(error.what()).find("cancel") != std::string::npos, "expected cancellation");
    }
    callbacks.is_cancelled = {};
    callbacks.on_progress = [](cxxzarlib::ProgressEvent, const std::string &, std::uint64_t) {
        throw std::logic_error("callback exception");
    };
    try {
        cxxzarlib::execute_json_with_callbacks("check_archive", R"({"archive":"callback.zar"})", callbacks);
        throw std::runtime_error("callback exception was ignored");
    } catch (const std::logic_error &error) {
        require(std::string(error.what()) == "callback exception", "expected callback exception");
    }
}

void test_encrypted_operations() {
    write_file("encrypted-first", "first");
    write_file("encrypted-second", "second");
    invoke("create_archive", R"({"archive":"encrypted-ops.zar","paths":["encrypted-first"],"password":"old"})");
    invoke("add_archive", R"({"archive":"encrypted-ops.zar","paths":["encrypted-second"],"password":"old"})");
    invoke("remove_archive", R"({"archive":"encrypted-ops.zar","paths":["encrypted-first"],"password":"old"})");
    invoke("join_archive", R"({"archive":"encrypted-ops.zar","from_id":"00000001","to_id":"00000003","password":"old","new_password":"joined"})");
    invoke("change_encryption_for_commits", R"({"archive":"encrypted-ops.zar","from_id":"00000004","to_id":"00000004","password":"joined","new_password":"new","strict":true})");
    auto listing = invoke("list_archive", R"({"archive":"encrypted-ops.zar","password":"new"})");
    require(listing.find("encrypted-second") != std::string::npos, "encrypted file missing");
    require(listing.find("encrypted-first") == std::string::npos, "removed file remains");
}

void test_overlay_workflow() {
    write_file("overlay-first.txt", "first");
    write_file("overlay-second.txt", "second");
    invoke("create_archive", R"({"archive":"overlay-base.zar","paths":["overlay-first.txt"]})");
    invoke("create_overlay_archive", R"({"base":"overlay-base.zar","overlay":"overlay.zar"})");
    invoke("add_overlay", R"({"base":"overlay-base.zar","overlay":"overlay.zar","paths":["overlay-second.txt"]})");
    invoke("remove_overlay_entries", R"({"base":"overlay-base.zar","overlay":"overlay.zar","paths":["overlay-first.txt"]})");
    invoke("update_overlay_custom_metadata", R"({"base":"overlay-base.zar","overlay":"overlay.zar","set":{"project":"cpp"}})");
    auto metadata = invoke("read_custom_metadata_with_overlay", R"({"base":"overlay-base.zar","overlay":"overlay.zar"})");
    require(metadata.find("\"project\":\"cpp\"") != std::string::npos, "overlay metadata missing");
    auto listing = invoke("list_archive_with_overlay", R"({"base":"overlay-base.zar","overlay":"overlay.zar"})");
    require(listing.find("overlay-second.txt") != std::string::npos, "overlay file missing");
    require(listing.find("overlay-first.txt") == std::string::npos, "removed base file remains");
    invoke("combine_archives", R"({"base":"overlay-base.zar","overlay":"overlay.zar","destination":"overlay-combined.zar"})");
    require(invoke("list_archive", R"({"archive":"overlay-combined.zar"})") == listing,
            "combined archive differs from overlay listing");
}

void test_detailed_inspection() {
    write_file("inspection.txt", "inspection");
    invoke("create_archive", R"({"archive":"inspection.zar","paths":["inspection.txt"],"save_modification_time":true})");
    auto listing = invoke("list_archive", R"({"archive":"inspection.zar","details":true})");
    require(listing.find("\"modified_unix_millis\":") != std::string::npos, "entry time missing");
    require(listing.find("\"compressed_size\":") != std::string::npos, "entry compression missing");
    auto info = invoke("info_archive", R"({"archive":"inspection.zar","include_blocks":true})");
    require(info.find("\"blocks\":[{") != std::string::npos, "block information missing");
    require(info.find("\"files_added_or_updated\":1") != std::string::npos, "header changes missing");
}

void test_create_list_check_info_extract() {
    auto created = invoke(
        "create_archive",
        R"({"archive":"sample.zar","paths":["input"],"block_size":65536})");
    require(created.find("\"block_size\":65536") != std::string::npos,
            "create response omitted block size");

    auto listing = invoke("list_archive", R"({"archive":"sample.zar"})");
    auto matches = invoke("grep_archive",
        R"({"archive":"sample.zar","file_filter":"*.txt","pattern":"alpha"})");
    require(matches.find("\"path\":\"input/alpha.txt\"") != std::string::npos,
            "grep omitted matching file");
    require(matches.find("\"is_match\":true") != std::string::npos,
            "grep omitted match marker");
    require(listing.find("\"path\":\"input/alpha.txt\"") != std::string::npos,
            "list omitted alpha file");
    require(listing.find("\"size\":14") != std::string::npos,
            "list omitted file size");
    require(listing.find("\"path\":\"input/nested\"") != std::string::npos,
            "list omitted nested directory");
    require(listing.find("\"path\":\"input/empty.txt\"") != std::string::npos,
            "list omitted empty file");

    auto report = invoke("check_archive", R"({"archive":"sample.zar"})");
    require(report.find("\"commits\":1") != std::string::npos,
            "check reported wrong commit count");
    require(report.find("\"logical_state_readable\":true") != std::string::npos,
            "check did not report readable logical state");
    require(report.find("\"encrypted_blocks\":0") != std::string::npos,
            "check reported encrypted blocks for plain archive");

    auto info = invoke("info_archive", R"({"archive":"sample.zar"})");
    require(info.find("\"id\":\"00000001\"") != std::string::npos,
            "info omitted commit ID");

    auto plan = invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"dry","dry_run":true})");
    require(plan.find("\"dry_run\":true") != std::string::npos,
            "extract dry-run response is missing flag");
    require(plan.find("dry/input/alpha.txt") != std::string::npos,
            "extract dry-run omitted output path");
    require(!fs::exists("dry"), "extract dry-run created its destination");

    (void)invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"restored"})");
    require(read_file("restored/input/alpha.txt") == "alpha contents",
            "extracted text file did not match");
    std::string expected_bytes;
    for (unsigned index = 0; index < 128; ++index) {
        expected_bytes.push_back(static_cast<char>(index));
    }
    require(read_file("restored/input/nested/beta.bin") == expected_bytes,
            "extracted binary file did not match");
    require(fs::exists("restored/input/empty.txt"),
            "extracted empty file is missing");
}

void test_options_filters_and_atomic_failures() {
    write_file("keep.txt", "keep");
    write_file("drop.bin", "drop");
    expect_error(
        "create_archive",
        R"({"archive":"bad-size.zar","paths":["keep.txt"],"block_size":1})",
        "block_size");
    expect_error(
        "create_archive",
        R"({"archive":"bad-level.zar","paths":["keep.txt"],"compression_level":23})",
        "compression_level");

    (void)invoke(
        "create_archive",
        R"({"archive":"filtered.zar","paths":["keep.txt","drop.bin"],"block_size":65536,"include_files":["*.txt"]})");
    auto listing = invoke("list_archive", R"({"archive":"filtered.zar"})");
    require(listing.find("\"path\":\"keep.txt\"") != std::string::npos,
            "filter omitted included file");
    require(listing.find("\"path\":\"drop.bin\"") == std::string::npos,
            "filter retained excluded file");

    expect_error(
        "create_archive",
        R"({"archive":"filtered.zar","paths":["keep.txt"],"block_size":65536})",
        "already exists");
    (void)invoke(
        "create_archive",
        R"({"archive":"filtered.zar","paths":["keep.txt","drop.bin"],"block_size":65536,"overwrite":true})");
    listing = invoke("list_archive", R"({"archive":"filtered.zar"})");
    require(listing.find("\"path\":\"drop.bin\"") != std::string::npos,
            "overwrite did not replace archive");
}

void test_add_replace_remove_and_to() {
    write_file("input/alpha.txt", "replaced");
    write_file("input/nested/new.txt", "new");
    (void)invoke(
        "add_archive",
        R"({"archive":"sample.zar","paths":["input/alpha.txt","input/nested/new.txt"]})");

    auto files = invoke(
        "extract_archive_to_memory", R"({"archive":"sample.zar"})");
    require(files.find("\"input/alpha.txt\":[114,101,112,108,97,99,101,100]") !=
                std::string::npos,
            "memory extraction omitted replaced file contents");
    require(files.find("\"input/nested/new.txt\":[110,101,119]") !=
                std::string::npos,
            "memory extraction omitted added file contents");

    auto info = invoke("info_archive", R"({"archive":"sample.zar"})");
    require(info.find("\"id\":\"00000001\"") != std::string::npos,
            "add unexpectedly changed first commit ID");
    auto listing_to_commit = invoke(
        "list_archive",
        R"({"archive":"sample.zar","to":"00000001"})");
    require(listing_to_commit.find("input/nested/new.txt") == std::string::npos,
            "listing through --to included a later commit");
    expect_error(
        "list_archive",
        R"({"archive":"sample.zar","to":"ffffffff"})",
        "not found");

    copy_file("sample.zar", "sample-before-failed-remove.zar");
    expect_error(
        "remove_archive",
        R"({"archive":"sample.zar","paths":["missing"]})",
        "not found");
    require_same_file("sample.zar", "sample-before-failed-remove.zar");

    auto to_plan = invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"to","to":"00000001","dry_run":true})");
    require(to_plan.find("new.txt") == std::string::npos,
            "extraction plan through --to included a later commit");
    (void)invoke(
        "remove_archive",
        R"({"archive":"sample.zar","paths":["input/nested"]})");
    auto listing = invoke("list_archive", R"({"archive":"sample.zar"})");
    require(listing.find("input/nested") == std::string::npos,
            "recursive remove retained nested entries");
    require(listing.find("input/alpha.txt") != std::string::npos,
            "remove deleted an unrelated file");
    auto report = invoke("check_archive", R"({"archive":"sample.zar"})");
    require(report.find("\"commits\":3") != std::string::npos,
            "remove did not append its commit");
}

void test_join_and_suffix_preservation() {
    write_file("input/one.txt", "one");
    (void)invoke(
        "add_archive",
        R"({"archive":"sample.zar","paths":["input/one.txt"]})");
    write_file("input/two.txt", "two");
    (void)invoke(
        "add_archive",
        R"({"archive":"sample.zar","paths":["input/two.txt"]})");

    auto before = invoke("info_archive", R"({"archive":"sample.zar"})");
    require(before.find("\"id\":\"00000005\"") != std::string::npos,
            "fixture did not have expected suffix commit");
    (void)invoke(
        "join_archive",
        R"({"archive":"sample.zar","from_id":"00000003","to_id":"00000004"})");
    auto after = invoke("info_archive", R"({"archive":"sample.zar"})");
    require(after.find("\"id\":\"00000005\"") != std::string::npos,
            "join failed to preserve suffix commit");
    auto listing = invoke("list_archive", R"({"archive":"sample.zar"})");
    require(listing.find("input/one.txt") != std::string::npos,
            "join lost first joined file");
    require(listing.find("input/two.txt") != std::string::npos,
            "join lost second joined file");
}

void test_undo_retains_the_first_commit() {
    write_file("undo-first.txt", "first");
    write_file("undo-second.txt", "second");
    (void)invoke(
        "create_archive",
        R"({"archive":"undo.zar","paths":["undo-first.txt"]})");
    (void)invoke(
        "add_archive",
        R"({"archive":"undo.zar","paths":["undo-second.txt"]})");
    (void)invoke("undo_archive", R"({"archive":"undo.zar","commits":1})");
    auto check = invoke("check_archive", R"({"archive":"undo.zar"})");
    require(check.find("\"commits\":1") != std::string::npos,
            "undo did not remove the trailing commit");
    expect_error(
        "undo_archive",
        R"({"archive":"undo.zar","commits":1})",
        "first commit must be retained");
}

void test_remove_selected_commits() {
    write_file("selected-first.txt", "first");
    write_file("selected-second.txt", "second");
    (void)invoke("create_archive",
                 R"({"archive":"selected.zar","paths":["selected-first.txt"]})");
    (void)invoke("add_archive",
                 R"({"archive":"selected.zar","paths":["selected-second.txt"]})");
    rust::Vec<rust::String> commits;
    commits.push_back(rust::String("00000002"));
    cxxzarlib::RemoveCommitsOptions options{};
    options.has_output = true;
    options.output = rust::String("selected-output.zar");
    require(cxxzarlib::remove_archive_commits("selected.zar", commits, options),
            "retained history was not replay-validated");
    require(invoke("check_archive", R"({"archive":"selected.zar"})").find("\"commits\":2")
                != std::string::npos, "source archive changed");
    require(invoke("check_archive", R"({"archive":"selected-output.zar"})").find("\"commits\":1")
                != std::string::npos, "wrong retained commit count");
    commits.clear();
    commits.push_back(rust::String("bad"));
    try {
        (void)cxxzarlib::remove_archive_commits("selected.zar", commits, options);
        throw std::runtime_error("invalid commit unexpectedly accepted");
    } catch (const rust::Error &) {
    }
}

void test_rename_entries() {
    write_file("rename-first", "first");
    write_file("rename-second", "second");
    (void)invoke("create_archive",
                 R"({"archive":"rename.zar","paths":["rename-first","rename-second"]})");
    rust::Vec<cxxzarlib::ArchiveRename> renames;
    cxxzarlib::ArchiveRename first{};
    first.from = rust::String("rename-first");
    first.to = rust::String("new-first");
    renames.push_back(std::move(first));
    cxxzarlib::ArchiveRename second{};
    second.from = rust::String("rename-second");
    second.to = rust::String("new-second");
    renames.push_back(std::move(second));
    cxxzarlib::RenameOptions options{};
    cxxzarlib::rename_archive_entries("rename.zar", renames, options);
    auto current = invoke("extract_archive_to_memory", R"({"archive":"rename.zar"})");
    require(current.find(R"("new-first":[102,105,114,115,116])") != std::string::npos,
            "renamed file contents missing");
    auto previous = invoke("extract_archive_to_memory",
                           R"({"archive":"rename.zar","to":"00000001"})");
    require(previous.find(R"("rename-first":[102,105,114,115,116])") != std::string::npos,
            "history changed after rename");
    auto before = read_file("rename.zar");
    renames.clear();
    cxxzarlib::ArchiveRename invalid{};
    invalid.from = rust::String("../bad");
    invalid.to = rust::String("invalid");
    renames.push_back(std::move(invalid));
    try {
        cxxzarlib::rename_archive_entries("rename.zar", renames, options);
        throw std::runtime_error("invalid rename unexpectedly accepted");
    } catch (const rust::Error &) {
    }
    require(read_file("rename.zar") == before, "invalid rename changed archive");
    renames.clear();
    cxxzarlib::ArchiveRename encrypted{};
    encrypted.from = rust::String("new-first");
    encrypted.to = rust::String("encrypted");
    renames.push_back(std::move(encrypted));
    options.has_password = true;
    options.password.push_back(0);
    options.password.push_back(255);
    options.password.push_back(42);
    options.aead = rust::String("chacha20-poly1305");
    cxxzarlib::rename_archive_entries("rename.zar", renames, options);
    renames.clear();
    cxxzarlib::ArchiveRename again{};
    again.from = rust::String("encrypted");
    again.to = rust::String("final");
    renames.push_back(std::move(again));
    cxxzarlib::rename_archive_entries("rename.zar", renames, options);
    auto info = invoke("info_archive", R"({"archive":"rename.zar"})");
    require(info.find("\"header_encrypted\":true") != std::string::npos,
            "binary password did not encrypt rename commit");
}

void test_encrypt_decrypt_commit_range() {
    write_file("transform-first.txt", "first");
    write_file("transform-second.txt", "second");
    (void)invoke(
        "create_archive",
        R"({"archive":"transform.zar","paths":["transform-first.txt"]})");
    (void)invoke(
        "add_archive",
        R"({"archive":"transform.zar","paths":["transform-second.txt"]})");
    (void)invoke(
        "encrypt_archive_commits",
        R"({"archive":"transform.zar","from_id":"00000002","to_id":"00000002","output":"transform-copy.zar","new_password":"new-password","aead":"chacha20-poly1305","encryption_scope":"header-and-data","strict":true})");

    auto info = invoke("info_archive", R"({"archive":"transform-copy.zar"})");
    require(info.find("\"header_encrypted\":true") != std::string::npos,
            "encryption did not encrypt the commit header");
    require(info.find("\"data_encrypted\":true") != std::string::npos,
            "encryption did not encrypt commit data");
    require(
        invoke(
            "check_archive",
            R"({"archive":"transform-copy.zar","password":"new-password"})")
                .find("\"commits\":2") != std::string::npos,
        "encrypted copy failed validation");

    (void)invoke(
        "decrypt_archive_commits",
        R"({"archive":"transform-copy.zar","from_id":"00000002","to_id":"00000002","password":"new-password","strict":true})");
    info = invoke("info_archive", R"({"archive":"transform-copy.zar"})");
    require(info.find("\"header_encrypted\":true") == std::string::npos,
            "decryption left a commit header encrypted");
    require(info.find("\"data_encrypted\":true") == std::string::npos,
            "decryption left commit data encrypted");
}

void test_extract_policies_memory_and_encryption() {
    fs::create_directories("existing/input");
    write_file("existing/input/alpha.txt", "keep existing");
    expect_error(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"existing"})",
        "already exists");

    (void)invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"existing","existing":"skip"})");
    require(read_file("existing/input/alpha.txt") == "keep existing",
            "skip policy overwrote an existing file");
    (void)invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"existing","existing":"overwrite"})");
    require(read_file("existing/input/alpha.txt") == "replaced",
            "overwrite policy did not replace existing file");

    auto plan = invoke(
        "extract_archive",
        R"({"archive":"sample.zar","destination":"filtered-dry","dry_run":true,"include_files":["*.txt"]})");
    require(plan.find("input/alpha.txt") != std::string::npos,
            "extract filter omitted included file");
    require(plan.find("beta.bin") == std::string::npos,
            "extract filter retained excluded file");

    auto memory = invoke(
        "extract_archive_to_memory",
        R"({"archive":"sample.zar","offset":1,"size_limit":3,"include_files":["*.txt"],"exclude_files":["input/empty.txt"]})");
    require(memory.find("\"input/alpha.txt\":[101,112,108]") !=
                std::string::npos,
            "memory offset/size limit was not applied");
    memory = invoke(
        "extract_archive_to_memory",
        R"({"archive":"sample.zar","offset":1000})");
    require(memory.find("\"input/alpha.txt\":[]") != std::string::npos,
            "large memory offset did not return empty content");
    require(memory.find("\"input/empty.txt\":[]") != std::string::npos,
            "empty file was not returned by memory extraction");

    auto encrypted = invoke(
        "create_archive",
        R"({"archive":"encrypted.zar","paths":["input/alpha.txt"],"block_size":65536,"password":"secret"})");
    require(encrypted.find("\"aead\":\"aes-256-gcm\"") != std::string::npos,
            "encrypted create response omitted default AEAD");
    auto checked = invoke(
        "check_archive",
        R"({"archive":"encrypted.zar","password":"secret"})");
    require(checked.find("\"commits\":1") != std::string::npos,
            "encrypted check failed");
    auto unlocked_list = invoke(
        "list_archive",
        R"({"archive":"encrypted.zar","password":"secret"})");
    require(unlocked_list.find("input/alpha.txt") != std::string::npos,
            "encrypted listing failed");
    auto unlocked_memory = invoke(
        "extract_archive_to_memory",
        R"({"archive":"encrypted.zar","password":"secret"})");
    require(unlocked_memory.find(
                "\"input/alpha.txt\":[114,101,112,108,97,99,101,100]") !=
                std::string::npos,
            "encrypted in-memory extraction failed");
    expect_error(
        "check_archive",
        R"({"archive":"encrypted.zar","password":"wrong"})",
        "authentication");
    auto locked = invoke(
        "extract_archive",
        R"({"archive":"encrypted.zar","destination":"locked"})");
    require(locked.find("input/alpha.txt") == std::string::npos,
            "locked extraction exposed an entry from an unreadable header");
    require(!fs::exists("locked/input/alpha.txt"),
            "locked extraction restored an encrypted file");
    copy_file("encrypted.zar", "encrypted-before-failed-add.zar");
    expect_error(
        "add_archive",
        R"({"archive":"encrypted.zar","paths":["keep.txt"]})",
        "encrypted");
    require_same_file("encrypted.zar", "encrypted-before-failed-add.zar");

    encrypted = invoke(
        "create_archive",
        R"({"archive":"chacha.zar","paths":["input/alpha.txt"],"block_size":65536,"password":"secret","aead":"chacha20-poly1305"})");
    require(encrypted.find("\"aead\":\"chacha20-poly1305\"") !=
                std::string::npos,
            "ChaCha create response omitted AEAD");
    checked = invoke(
        "check_archive",
        R"({"archive":"chacha.zar","password":"secret"})");
    require(checked.find("\"commits\":1") != std::string::npos,
            "ChaCha check failed");
    unlocked_memory = invoke(
        "extract_archive_to_memory",
        R"({"archive":"chacha.zar","password":"secret"})");
    require(unlocked_memory.find(
                "\"input/alpha.txt\":[114,101,112,108,97,99,101,100]") !=
                std::string::npos,
            "ChaCha in-memory extraction failed");
    (void)invoke(
        "extract_archive",
        R"({"archive":"chacha.zar","destination":"chacha-restored","password":"secret"})");
    require(read_file("chacha-restored/input/alpha.txt") == "replaced",
            "ChaCha filesystem extraction failed");

    (void)invoke(
        "add_archive",
        R"({"archive":"chacha.zar","paths":["input/alpha.txt"],"block_size":65536,"password":"second-secret","passwords":{"00000001":"secret"},"aead":"aes-256-gcm","encryption_scope":"data"})");
    unlocked_memory = invoke(
        "extract_archive_to_memory",
        R"({"archive":"chacha.zar","passwords":{"00000001":"secret","00000002":"second-secret"}})");
    require(unlocked_memory.find(
                "\"input/alpha.txt\":[114,101,112,108,97,99,101,100]") !=
                std::string::npos,
            "per-commit password extraction failed");
    auto info = invoke("info_archive", R"({"archive":"chacha.zar"})");
    require(info.find("\"data_encrypted\":true") != std::string::npos,
            "info omitted data encryption state");
}

void test_concurrent_calls() {
    std::vector<std::thread> workers;
    std::vector<std::string> failures(4);
    for (unsigned index = 0; index < failures.size(); ++index) {
        workers.emplace_back([index, &failures] {
            try {
                const auto source = "thread-" + std::to_string(index) + ".bin";
                const auto archive = "thread-" + std::to_string(index) + ".zar";
                const auto contents = "payload-" + std::to_string(index);
                write_file(source, contents);
                const auto create_request =
                    "{\"archive\":\"" + archive + "\",\"paths\":[\"" +
                    source + "\"],\"block_size\":65536}";
                (void)invoke("create_archive", create_request);
                auto checked = invoke(
                    "check_archive", "{\"archive\":\"" + archive + "\"}");
                require(checked.find("\"commits\":1") != std::string::npos,
                        "concurrent check reported wrong commit count");
                auto memory = invoke(
                    "extract_archive_to_memory",
                    "{\"archive\":\"" + archive + "\"}");
                std::string expected = "\"" + source + "\":[";
                for (std::size_t offset = 0; offset < contents.size(); ++offset) {
                    if (offset != 0) {
                        expected += ',';
                    }
                    expected += std::to_string(
                        static_cast<unsigned char>(contents[offset]));
                }
                expected += ']';
                require(memory.find(expected) != std::string::npos,
                        "concurrent memory extraction differed");
            } catch (const std::exception &error) {
                failures[index] = error.what();
            }
        });
    }
    for (auto &worker : workers) {
        worker.join();
    }
    for (const auto &failure : failures) {
        require(failure.empty(), failure);
    }
}

void test_custom_metadata() {
    (void)invoke(
        "create_archive",
        R"({"archive":"metadata.zar","paths":["input/alpha.txt"]})");
    require(invoke("read_custom_metadata", R"({"archive":"metadata.zar"})") == "{}",
            "new archive should have no custom metadata");
    (void)invoke(
        "update_custom_metadata",
        R"({"archive":"metadata.zar","set":{"author":"Jane","revision":3,"ratio":1.5}})");
    auto metadata = invoke("read_custom_metadata", R"({"archive":"metadata.zar"})");
    require(metadata.find(R"("author":"Jane")") != std::string::npos,
            "metadata read omitted author");
    require(metadata.find(R"("revision":3)") != std::string::npos,
            "metadata read omitted integer value");
    require(metadata.find(R"("ratio":1.5)") != std::string::npos,
            "metadata read omitted float value");

    (void)invoke(
        "update_custom_metadata",
        R"({"archive":"metadata.zar","set":{"revision":4},"remove":["author"]})");
    metadata = invoke("read_custom_metadata", R"({"archive":"metadata.zar"})");
    require(metadata.find(R"("author")") == std::string::npos,
            "metadata removal did not hide author");
    require(metadata.find(R"("revision":4)") != std::string::npos,
            "metadata update did not replace revision");
    require(invoke("check_archive", R"({"archive":"metadata.zar"})")
                .find(R"("commits":3)") != std::string::npos,
            "metadata updates did not append commits");
    expect_error(
        "update_custom_metadata",
        R"({"archive":"metadata.zar","set":{"invalid":true}})",
        "metadata values must");
}

}

int main(int argc, char **argv) {
    const auto unique = std::chrono::steady_clock::now()
                           .time_since_epoch()
                           .count();
    const auto temporary =
        fs::temp_directory_path() / ("cxxzarlib-test-" + std::to_string(unique));
    const auto original = fs::current_path();
    try {
        fs::create_directories(temporary);
        fs::current_path(temporary);
        if (argc == 2 && std::string(argv[1]) == "--binary-password-only") {
            test_json_binary_passwords();
            fs::current_path(original);
            fs::remove_all(temporary);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--progress-only") {
            test_progress_callbacks();
            fs::current_path(original);
            fs::remove_all(temporary);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--rename-only") {
            test_rename_entries();
            fs::current_path(original);
            fs::remove_all(temporary);
            std::cout << "cxxzarlib rename test passed\n";
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--inspection-only") {
            test_detailed_inspection();
            fs::current_path(original);
            fs::remove_all(temporary);
            std::cout << "cxxzarlib inspection test passed\n";
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--encrypted-operations-only") {
            test_encrypted_operations();
            fs::current_path(original);
            fs::remove_all(temporary);
            std::cout << "cxxzarlib encrypted operations test passed\n";
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "--overlay-only") {
            test_overlay_workflow();
            fs::current_path(original);
            fs::remove_all(temporary);
            std::cout << "cxxzarlib overlay test passed\n";
            return 0;
        }
        create_fixture();
        test_request_validation();
        test_json_binary_passwords();
        test_progress_callbacks();
        test_detailed_inspection();
        test_encrypted_operations();
        test_overlay_workflow();
        test_create_list_check_info_extract();
        test_custom_metadata();
        test_options_filters_and_atomic_failures();
        test_add_replace_remove_and_to();
        test_join_and_suffix_preservation();
        test_undo_retains_the_first_commit();
        test_remove_selected_commits();
        test_rename_entries();
        test_encrypt_decrypt_commit_range();
        test_extract_policies_memory_and_encryption();
        test_concurrent_calls();
        fs::current_path(original);
        fs::remove_all(temporary);
        std::cout << "cxxzarlib C++ API tests passed\n";
    } catch (const std::exception &error) {
        fs::current_path(original);
        std::cerr << "cxxzarlib C++ API test failed: " << error.what() << '\n';
        return 1;
    }
    return 0;
}
