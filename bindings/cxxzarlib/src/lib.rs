#[allow(clippy::ptr_arg)]
#[cxx::bridge(namespace = "cxxzarlib")]
mod ffi {
    struct CommitPassword {
        commit: String,
        password: Vec<u8>,
    }

    struct RemoveCommitsOptions {
        output: String,
        has_output: bool,
        password: Vec<u8>,
        has_password: bool,
        passwords: Vec<CommitPassword>,
    }

    struct ArchiveRename {
        from: String,
        to: String,
    }

    struct RenameOptions {
        base: String,
        has_base: bool,
        password: Vec<u8>,
        has_password: bool,
        passwords: Vec<CommitPassword>,
        aead: String,
        encryption_scope: String,
    }

    extern "Rust" {
        fn execute_json(operation: &str, request_json: &str) -> Result<String>;
        fn remove_archive_commits(
            archive: &str,
            commits: &Vec<String>,
            options: &RemoveCommitsOptions,
        ) -> Result<bool>;
        fn rename_archive_entries(
            archive: &str,
            renames: &Vec<ArchiveRename>,
            options: &RenameOptions,
        ) -> Result<()>;
    }
}

fn password_set(
    default: Option<Vec<u8>>,
    entries: &[ffi::CommitPassword],
) -> Result<zarlib::operations::PasswordSet, String> {
    let mut passwords = zarlib::operations::PasswordSet::new(default);
    let mut seen = std::collections::HashSet::new();
    for entry in entries {
        let id = zarlib::operations::parse_commit_id(&entry.commit)
            .map_err(|error| error.to_string())?;
        if !seen.insert(id) {
            return Err(format!("duplicate password for commit {}", entry.commit));
        }
        passwords.insert_for_commit(id, entry.password.clone());
    }
    Ok(passwords)
}

fn remove_archive_commits(
    archive: &str,
    commits: &[String],
    options: &ffi::RemoveCommitsOptions,
) -> Result<bool, String> {
    std::panic::catch_unwind(|| {
        let default = options.has_password.then(|| options.password.clone());
        let passwords = password_set(default, &options.passwords)?;
        let output = options.has_output.then_some(options.output.as_str());
        zarlib::operations::remove_archive_commits_with_passwords(
            archive, commits, output, &passwords,
        )
        .map(|result| result.replay_validated)
        .map_err(|error| error.to_string())
    })
    .map_err(|_| "internal Rust panic".to_owned())?
}

fn rename_archive_entries(
    archive: &str,
    renames: &[ffi::ArchiveRename],
    options: &ffi::RenameOptions,
) -> Result<(), String> {
    std::panic::catch_unwind(|| {
        if renames.is_empty() {
            return Err("renames must not be empty".to_owned());
        }
        let paths = renames
            .iter()
            .map(|pair| {
                Ok((
                    zarlib::ArchivePath::new(pair.from.as_str()).map_err(|e| e.to_string())?,
                    zarlib::ArchivePath::new(pair.to.as_str()).map_err(|e| e.to_string())?,
                ))
            })
            .collect::<Result<Vec<_>, String>>()?;
        let aead = match options.aead.as_str() {
            "" | "aes-256-gcm" => zarlib::ContentAead::Aes256Gcm,
            "chacha20-poly1305" => zarlib::ContentAead::ChaCha20Poly1305,
            _ => return Err("invalid aead".to_owned()),
        };
        let scope = match options.encryption_scope.as_str() {
            "" | "header-and-data" => zarlib::EncryptionScope::HeaderAndData,
            "header" => zarlib::EncryptionScope::Header,
            "data" => zarlib::EncryptionScope::Data,
            _ => return Err("invalid encryption scope".to_owned()),
        };
        let passwords = password_set(
            options.has_password.then(|| options.password.clone()),
            &options.passwords,
        )?;
        let encryption = options
            .has_password
            .then_some((options.password.as_slice(), aead, scope));
        let result = if options.has_base {
            zarlib::operations::rename_overlay_entries_with_encryption(
                &options.base,
                archive,
                &paths,
                encryption,
                &passwords,
            )
        } else {
            zarlib::operations::rename_archive_entries_with_encryption(
                archive, &paths, encryption, &passwords,
            )
        };
        result.map_err(|error| error.to_string())
    })
    .map_err(|_| "internal Rust panic".to_owned())?
}

fn execute_json(operation: &str, request_json: &str) -> Result<String, String> {
    std::panic::catch_unwind(|| czarlib::execute_json(operation, request_json))
        .map_err(|_| "internal Rust panic".to_owned())?
}

#[cfg(test)]
mod tests {
    use super::{execute_json, ffi, remove_archive_commits, rename_archive_entries};

    #[test]
    fn reports_invalid_json() {
        let error = execute_json("info_archive", "{").unwrap_err();
        assert!(error.contains("invalid request JSON"));
    }

    #[test]
    fn reports_unknown_operation() {
        let error = execute_json("not_an_operation", "{}").unwrap_err();
        assert!(error.contains("unknown operation"));
    }

    #[test]
    fn rejects_duplicate_password_ids_even_with_different_case() {
        let options = ffi::RemoveCommitsOptions {
            output: String::new(),
            has_output: false,
            password: Vec::new(),
            has_password: false,
            passwords: vec![
                ffi::CommitPassword {
                    commit: "000000aA".into(),
                    password: vec![0, 255],
                },
                ffi::CommitPassword {
                    commit: "000000AA".into(),
                    password: vec![1],
                },
            ],
        };
        let error =
            remove_archive_commits("unused", &vec!["00000001".into()], &options).unwrap_err();
        assert!(error.contains("duplicate password"));
    }

    #[test]
    fn rename_overlay_uses_base_and_validates_options() {
        let directory = tempfile::tempdir().unwrap();
        let input = directory.path().join("input");
        let base = directory.path().join("base.zar");
        let overlay = directory.path().join("overlay.zar");
        let saved = directory.path().join("saved.zar");
        std::fs::write(&input, b"data").unwrap();
        zarlib::operations::create_archive(base.to_str().unwrap(), &[input]).unwrap();
        zarlib::operations::create_overlay_archive(&base, &overlay).unwrap();
        let renames = vec![ffi::ArchiveRename {
            from: "input".into(),
            to: "moved".into(),
        }];
        let mut options = ffi::RenameOptions {
            base: base.to_str().unwrap().into(),
            has_base: true,
            password: Vec::new(),
            has_password: false,
            passwords: Vec::new(),
            aead: "invalid".into(),
            encryption_scope: String::new(),
        };
        let before = std::fs::read(&overlay).unwrap();
        assert!(rename_archive_entries(overlay.to_str().unwrap(), &renames, &options).is_err());
        assert_eq!(std::fs::read(&overlay).unwrap(), before);
        options.aead.clear();
        rename_archive_entries(overlay.to_str().unwrap(), &renames, &options).unwrap();
        zarlib::operations::save_overlay_archive(
            &base,
            &overlay,
            &saved,
            zarlib::operations::EncodingOptions::default(),
            &zarlib::operations::PasswordSet::default(),
            None,
        )
        .unwrap();
        let files = zarlib::operations::extract_archive_to_memory(
            saved.to_str().unwrap(),
            None,
            None,
            None,
            0,
        )
        .unwrap();
        assert_eq!(files.get("moved").unwrap(), b"data");
    }
}
