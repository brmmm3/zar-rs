use super::*;
use ksni::{MenuItem, Tray as _};
use std::os::unix::fs::{PermissionsExt, symlink};
use zarlib::operations::{EncodingOptions, create_archive_with_encoding};

fn request(archive: PathBuf, mountpoint: Option<PathBuf>, cwd: PathBuf) -> Request {
    Request {
        archive,
        mountpoint,
        cwd,
        ask: false,
        to: None,
        password_file: None,
        password_for: Vec::new(),
    }
}

#[test]
fn runtime_directory_is_created_and_reused_only_when_private() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("runtime");
    fs::create_dir(&root).unwrap();
    fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();

    assert!(
        runtime_dir_from(None)
            .unwrap_err()
            .contains("XDG_RUNTIME_DIR")
    );
    let path = runtime_dir_from(Some(root.clone())).unwrap();
    assert_eq!(path, root.join("zarmount"));
    assert_eq!(
        fs::metadata(&path).unwrap().permissions().mode() & 0o777,
        0o700
    );
    assert_eq!(runtime_dir_from(Some(root.clone())).unwrap(), path);

    let public_root = temp.path().join("public");
    fs::create_dir(&public_root).unwrap();
    fs::set_permissions(&public_root, fs::Permissions::from_mode(0o755)).unwrap();
    assert!(
        runtime_dir_from(Some(public_root))
            .unwrap_err()
            .contains("private directory")
    );

    let linked_root = temp.path().join("linked");
    symlink(&root, &linked_root).unwrap();
    assert!(
        runtime_dir_from(Some(linked_root))
            .unwrap_err()
            .contains("private directory")
    );

    let invalid_child_root = temp.path().join("invalid-child");
    fs::create_dir(&invalid_child_root).unwrap();
    fs::set_permissions(&invalid_child_root, fs::Permissions::from_mode(0o700)).unwrap();
    fs::write(invalid_child_root.join("zarmount"), b"not a directory").unwrap();
    assert!(
        runtime_dir_from(Some(invalid_child_root))
            .unwrap_err()
            .contains("runtime directory must be private")
    );
}

#[test]
fn daemon_lock_is_exclusive_and_lock_path_cannot_be_a_symlink() {
    let temp = tempfile::tempdir().unwrap();
    let first = acquire_lock(temp.path()).unwrap();
    let error = acquire_lock(temp.path()).unwrap_err();
    assert_eq!(error.kind(), io::ErrorKind::WouldBlock);
    drop(first);
    assert!(acquire_lock(temp.path()).is_ok());

    let other = tempfile::tempdir().unwrap();
    fs::write(other.path().join("target"), b"").unwrap();
    symlink(other.path().join("target"), temp.path().join("linked.lock")).unwrap();
    fs::rename(
        temp.path().join("linked.lock"),
        temp.path().join("daemon.lock"),
    )
    .unwrap();
    assert_eq!(
        acquire_lock(temp.path()).unwrap_err().raw_os_error(),
        Some(libc::ELOOP)
    );
}

#[test]
fn request_reader_accepts_json_and_rejects_malformed_or_oversized_lines() {
    let (mut writer, reader) = UnixStream::pair().unwrap();
    let value = request("archive.zar".into(), None, "/work".into());
    serde_json::to_writer(&mut writer, &value).unwrap();
    writer.write_all(b"\n").unwrap();
    let parsed = read_request(&reader).unwrap();
    assert_eq!(parsed.archive, PathBuf::from("archive.zar"));
    assert_eq!(parsed.cwd, PathBuf::from("/work"));

    let (mut writer, reader) = UnixStream::pair().unwrap();
    writer.write_all(b"{not json}\n").unwrap();
    assert!(
        read_request(&reader)
            .unwrap_err()
            .contains("invalid daemon request")
    );

    let (writer, reader) = UnixStream::pair().unwrap();
    let worker = std::thread::spawn(move || {
        let mut writer = writer;
        writer.write_all(&vec![b'a'; 1024 * 1024 + 1]).unwrap();
    });
    assert!(
        read_request(&reader)
            .unwrap_err()
            .contains("invalid or oversized daemon request")
    );
    worker.join().unwrap();
}

#[test]
fn daemon_socket_rejects_non_socket_paths_and_reports_lock_contention() {
    let temp = tempfile::tempdir().unwrap();
    fs::write(temp.path().join("daemon.sock"), b"not a socket").unwrap();
    assert_eq!(
        serve(temp.path()).unwrap_err(),
        "daemon socket path is not a user-owned socket"
    );

    fs::remove_file(temp.path().join("daemon.sock")).unwrap();
    let _lock = acquire_lock(temp.path()).unwrap();
    assert!(
        serve(temp.path())
            .unwrap_err()
            .starts_with("cannot acquire daemon lock:")
    );
}

#[test]
fn mount_requests_validate_paths_and_password_specs_before_starting_fuse() {
    let temp = tempfile::tempdir().unwrap();
    let missing = request(
        temp.path().join("missing.zar"),
        None,
        temp.path().to_owned(),
    );
    let error = create_mount(missing, &mut Vec::new(), &mut 1, temp.path()).unwrap_err();
    assert!(error.contains("cannot open archive"));

    let archive = temp.path().join("not-an-archive.zar");
    fs::write(&archive, b"not a ZAR archive").unwrap();
    let nonempty = temp.path().join("nonempty");
    fs::create_dir(&nonempty).unwrap();
    fs::write(nonempty.join("file"), b"occupied").unwrap();
    let error = create_mount(
        request(archive.clone(), Some(nonempty), temp.path().to_owned()),
        &mut Vec::new(),
        &mut 1,
        temp.path(),
    )
    .unwrap_err();
    assert!(error.contains("mountpoint must be empty"));

    let mountpoint = temp.path().join("mount");
    let mut bad_password_spec = request(
        archive.clone(),
        Some(mountpoint.clone()),
        temp.path().to_owned(),
    );
    bad_password_spec.password_for.push("invalid".into());
    let error = create_mount(bad_password_spec, &mut Vec::new(), &mut 1, temp.path()).unwrap_err();
    assert!(error.contains("--password-for must be COMMIT_ID=PATH"));

    let mut empty_password_path = request(
        archive.clone(),
        Some(mountpoint.clone()),
        temp.path().to_owned(),
    );
    empty_password_path.password_for.push("00000001=".into());
    let error =
        create_mount(empty_password_path, &mut Vec::new(), &mut 1, temp.path()).unwrap_err();
    assert!(error.contains("--password-for requires a password file path"));

    let error = create_mount(
        request(archive, None, temp.path().to_owned()),
        &mut Vec::new(),
        &mut 1,
        temp.path(),
    )
    .unwrap_err();
    assert!(!error.is_empty());
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 3);
}

#[test]
fn mount_request_checks_id_overflow_after_normalizing_password_paths() {
    let temp = tempfile::tempdir().unwrap();
    let input = temp.path().join("input.txt");
    let archive = temp.path().join("archive.zar");
    fs::write(&input, b"archive contents").unwrap();
    create_archive_with_encoding(
        archive.to_str().unwrap(),
        std::slice::from_ref(&input),
        false,
        EncodingOptions::default(),
    )
    .unwrap();
    let mountpoint = temp.path().join("mount");
    let mut request = request(archive, Some(mountpoint.clone()), temp.path().to_owned());
    request.password_for.push("00000001=password.txt".into());

    let mut next_id = u64::MAX;
    let error = create_mount(request, &mut Vec::new(), &mut next_id, temp.path()).unwrap_err();
    assert_eq!(error, "too many mounts");
    assert!(mountpoint.is_dir());
    assert_eq!(fs::read_dir(mountpoint).unwrap().count(), 0);
}

#[test]
fn asked_mount_cleans_up_its_temporary_directory_when_dialog_fails() {
    let temp = tempfile::tempdir().unwrap();
    let runtime = temp.path().join("runtime");
    fs::create_dir(&runtime).unwrap();
    let archive = temp.path().join("archive.zar");
    fs::write(&archive, b"archive placeholder").unwrap();
    let mut request = request(archive, None, temp.path().to_owned());
    request.ask = true;

    let error = create_mount(request, &mut Vec::new(), &mut 1, &runtime).unwrap_err();
    assert!(error.contains("ask dialog failed"));
    assert_eq!(fs::read_dir(&runtime).unwrap().count(), 0);
}

#[test]
fn daemon_send_round_trips_request_and_response() {
    let (client, mut server) = UnixStream::pair().unwrap();
    let worker = std::thread::spawn(move || {
        let request = read_request(&server).unwrap();
        assert_eq!(request.archive, PathBuf::from("archive.zar"));
        serde_json::to_writer(
            &mut server,
            &Response {
                error: None,
                message: "mounted".into(),
            },
        )
        .unwrap();
        server.write_all(b"\n").unwrap();
    });
    let response = send(client, &request("archive.zar".into(), None, "/work".into())).unwrap();
    worker.join().unwrap();
    assert_eq!(response.message, "mounted");
    assert!(response.error.is_none());
}

#[test]
fn relative_daemon_paths_resolve_against_client_working_directory() {
    let cwd = Path::new("/work");
    assert_eq!(
        absolute("relative/file".into(), cwd),
        cwd.join("relative/file")
    );
    assert_eq!(
        absolute("/absolute/file".into(), cwd),
        PathBuf::from("/absolute/file")
    );
}

#[test]
fn tray_metadata_icon_and_menu_actions_are_consistent() {
    let (sender, receiver) = mpsc::channel();
    let mut tray = Tray {
        mounts: vec![(7, "archive.zar".into())],
        actions: sender,
    };
    assert_eq!(tray.id(), "zarmount");
    assert_eq!(tray.title(), "ZAR archive mounts");
    assert_eq!(tray.icon_name(), "application-x-zar");
    let icon = tray.icon_pixmap().pop().unwrap();
    assert!(icon.width > 0 && icon.height > 0);
    assert_eq!(icon.data.len(), (icon.width * icon.height * 4) as usize);

    let mut menu = tray.menu().into_iter();
    let MenuItem::Submenu(archive) = menu.next().unwrap() else {
        panic!("mount action should be nested under its archive");
    };
    assert_eq!(archive.label, "archive.zar");
    for item in archive.submenu {
        let MenuItem::Standard(item) = item else {
            panic!("mount submenu should contain standard actions");
        };
        (item.activate)(&mut tray, None);
    }
    assert!(matches!(receiver.try_recv(), Ok(Action::Open(7))));
    assert!(matches!(receiver.try_recv(), Ok(Action::Unmount(7))));

    assert!(matches!(menu.next(), Some(MenuItem::Separator)));
    for expected in [Action::Settings, Action::About, Action::Exit] {
        let Some(MenuItem::Standard(item)) = menu.next() else {
            panic!("global tray actions should be standard menu items");
        };
        (item.activate)(&mut tray, None);
        match expected {
            Action::Settings => assert!(matches!(receiver.try_recv(), Ok(Action::Settings))),
            Action::About => assert!(matches!(receiver.try_recv(), Ok(Action::About))),
            Action::Exit => assert!(matches!(receiver.try_recv(), Ok(Action::Exit))),
            _ => unreachable!(),
        }
    }
    assert!(menu.next().is_none());
}

#[test]
fn tray_menu_handles_empty_mounts_and_closed_action_receivers() {
    let (sender, receiver) = mpsc::channel();
    drop(receiver);
    let mut tray = Tray {
        mounts: Vec::new(),
        actions: sender,
    };
    let menu = tray.menu();
    assert!(!matches!(menu.first(), Some(MenuItem::Separator)));
    for item in menu {
        let MenuItem::Standard(item) = item else {
            panic!("global tray actions should be standard items");
        };
        (item.activate)(&mut tray, None);
    }

    let (sender, receiver) = mpsc::channel();
    drop(receiver);
    let mut tray = Tray {
        mounts: vec![(3, "archive.zar".into())],
        actions: sender,
    };
    let MenuItem::Submenu(archive) = tray.menu().remove(0) else {
        panic!("mount actions should be nested under the archive");
    };
    for item in archive.submenu {
        let MenuItem::Standard(item) = item else {
            panic!("mount actions should be standard items");
        };
        (item.activate)(&mut tray, None);
    }
}

#[test]
fn client_uses_existing_daemon_and_propagates_server_errors() {
    let temp = tempfile::tempdir().unwrap();
    let runtime = temp.path().join("runtime");
    fs::create_dir(&runtime).unwrap();
    fs::set_permissions(&runtime, fs::Permissions::from_mode(0o700)).unwrap();
    let socket_dir = runtime_dir_from(Some(runtime)).unwrap();
    let socket = socket_dir.join("daemon.sock");
    let listener = UnixListener::bind(&socket).unwrap();
    let server = std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let request = read_request(&stream).unwrap();
        assert_eq!(request.archive, PathBuf::from("archive.zar"));
        serde_json::to_writer(
            &mut stream,
            &Response {
                error: None,
                message: "mounted".into(),
            },
        )
        .unwrap();
        stream.write_all(b"\n").unwrap();

        let (mut stream, _) = listener.accept().unwrap();
        let _request = read_request(&stream).unwrap();
        serde_json::to_writer(
            &mut stream,
            &Response {
                error: Some("mount failed".into()),
                message: String::new(),
            },
        )
        .unwrap();
        stream.write_all(b"\n").unwrap();
    });
    let cli = || Cli {
        archive: "archive.zar".into(),
        mountpoint: None,
        ask: false,
        foreground: false,
        to: None,
        password_file: None,
        password_for: Vec::new(),
    };
    assert_eq!(client_at(cli(), &socket_dir).unwrap(), "mounted");
    assert_eq!(client_at(cli(), &socket_dir).unwrap_err(), "mount failed");
    server.join().unwrap();
}

#[test]
fn client_reports_daemon_startup_failure_and_creates_private_log() {
    let temp = tempfile::tempdir().unwrap();
    let runtime = temp.path().join("runtime");
    fs::create_dir(&runtime).unwrap();
    fs::set_permissions(&runtime, fs::Permissions::from_mode(0o700)).unwrap();
    let socket_dir = runtime_dir_from(Some(runtime)).unwrap();
    let cli = Cli {
        archive: "archive.zar".into(),
        mountpoint: None,
        ask: false,
        foreground: false,
        to: None,
        password_file: None,
        password_for: Vec::new(),
    };

    let error = client_at(cli, &socket_dir).unwrap_err();
    assert!(error.starts_with("daemon failed to start:"));
    let metadata = fs::metadata(socket_dir.join("daemon.log")).unwrap();
    assert_eq!(metadata.permissions().mode() & 0o777, 0o600);
}
