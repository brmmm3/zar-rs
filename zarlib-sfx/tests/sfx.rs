use std::ffi::OsStr;
use std::io::Write;
use std::path::Path;
use std::process::{Command, Output, Stdio};
use zarlib::operations::{
    EncodingOptions, create_archive, create_archive_with_password, write_self_extracting_archive,
};

fn stub() -> &'static Path {
    Path::new(env!("CARGO_BIN_EXE_zarc-sfx"))
}

fn run(package: &Path, arguments: &[&OsStr]) -> Output {
    Command::new(package).args(arguments).output().unwrap()
}

fn run_with_input(package: &Path, arguments: &[&OsStr], input: &[u8]) -> Output {
    let mut child = Command::new(package)
        .args(arguments)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    child.wait_with_output().unwrap()
}

fn package(source: &Path, archive: &Path, output: &Path) {
    write_self_extracting_archive(output, archive, stub(), false).unwrap();
    assert!(source.is_file());
}

#[test]
fn minimal_stub_supports_info_list_and_extract() {
    let temporary = tempfile::tempdir().unwrap();
    let source = temporary.path().join("input.txt");
    let archive = temporary.path().join("archive.zar");
    let package_path = temporary.path().join("package");
    std::fs::write(&source, b"minimal stub payload").unwrap();
    create_archive(archive.to_str().unwrap(), std::slice::from_ref(&source)).unwrap();
    package(&source, &archive, &package_path);

    let info = run(
        &package_path,
        &[OsStr::new("--no-config"), OsStr::new("Info")],
    );
    assert!(info.status.success(), "{info:?}");
    let info = String::from_utf8(info.stdout).unwrap();
    assert!(info.contains("commit 00000001"), "{info}");
    assert!(info.contains("1 commit(s)"), "{info}");

    let list = run(&package_path, &[OsStr::new("List")]);
    assert!(list.status.success(), "{list:?}");
    let list = String::from_utf8(list.stdout).unwrap();
    assert!(list.contains("input.txt\t20 bytes"), "{list}");

    let destination = temporary.path().join("output");
    let extracted = run(
        &package_path,
        &[
            OsStr::new("Extract"),
            OsStr::new("--output"),
            destination.as_os_str(),
        ],
    );
    assert!(extracted.status.success(), "{extracted:?}");
    assert_eq!(
        std::fs::read(destination.join("input.txt")).unwrap(),
        b"minimal stub payload"
    );

    let default_destination = temporary.path().join("default");
    std::fs::create_dir(&default_destination).unwrap();
    let default_extract = Command::new(&package_path)
        .current_dir(&default_destination)
        .output()
        .unwrap();
    assert!(default_extract.status.success(), "{default_extract:?}");
    assert_eq!(
        std::fs::read(default_destination.join("input.txt")).unwrap(),
        b"minimal stub payload"
    );

    let unsupported = run(&package_path, &[OsStr::new("check")]);
    assert_eq!(unsupported.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&unsupported.stderr).contains("only extract, info, and list"));
}

#[test]
fn minimal_stub_supports_encrypted_zar_commands() {
    let temporary = tempfile::tempdir().unwrap();
    let source = temporary.path().join("secret.txt");
    let archive = temporary.path().join("encrypted.zar");
    let package_path = temporary.path().join("encrypted-package");
    std::fs::write(&source, b"encrypted minimal payload").unwrap();
    create_archive_with_password(
        archive.to_str().unwrap(),
        std::slice::from_ref(&source),
        false,
        EncodingOptions::default(),
        Some(b"test password"),
    )
    .unwrap();
    package(&source, &archive, &package_path);

    let info = run_with_input(
        &package_path,
        &[OsStr::new("Info"), OsStr::new("--password-stdin")],
        b"test password\n",
    );
    assert!(info.status.success(), "{info:?}");
    assert!(String::from_utf8_lossy(&info.stdout).contains("commit 00000001"));

    let list = run_with_input(
        &package_path,
        &[OsStr::new("List"), OsStr::new("--password-stdin")],
        b"test password\n",
    );
    assert!(list.status.success(), "{list:?}");
    assert!(String::from_utf8_lossy(&list.stdout).contains("secret.txt"));

    let destination = temporary.path().join("output");
    let extracted = run_with_input(
        &package_path,
        &[
            OsStr::new("Extract"),
            OsStr::new("--password-stdin"),
            OsStr::new("--output"),
            destination.as_os_str(),
        ],
        b"test password\n",
    );
    assert!(extracted.status.success(), "{extracted:?}");
    assert_eq!(
        std::fs::read(destination.join("secret.txt")).unwrap(),
        b"encrypted minimal payload"
    );
}

#[test]
fn direct_stub_requires_an_embedded_zar() {
    let output = run(stub(), &[OsStr::new("Info")]);
    assert_eq!(output.status.code(), Some(4));
    assert!(String::from_utf8_lossy(&output.stderr).contains("not a self-extracting ZAR archive"));

    let help = run(stub(), &[OsStr::new("--help")]);
    assert!(help.status.success(), "{help:?}");
    assert!(String::from_utf8_lossy(&help.stdout).contains("Only the embedded ZAR format"));
}
