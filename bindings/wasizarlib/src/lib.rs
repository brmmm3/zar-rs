/// Execute a pyzarlib-compatible archive operation with JSON input and output.
///
/// File paths are resolved by the WASI runtime and must be available through
/// its preopened directories.
pub fn execute_json(operation: &str, request_json: &str) -> Result<String, String> {
    czarlib::execute_json(operation, request_json)
}

#[cfg(all(target_os = "wasi", feature = "streaming"))]
mod component {
    use std::cell::RefCell;
    use std::io::{self, Read, Seek, SeekFrom, Write};
    use zarlib::operations::{
        COMPRESSED_STREAM_BLOCK_SIZE, CompressedStream, EncodingOptions, PasswordSet,
        StreamBlockId, StreamEncryption, StreamInput, create_archive_from_readers_with_entries,
        extract_single_file_to_writer, parse_commit_id,
    };
    use zarlib::{ArchivePath, ContentAead, EncryptionScope};
    use zeroize::Zeroizing;

    #[cfg(all(not(feature = "recovery"), not(feature = "controls")))]
    wit_bindgen::generate!({
        path: "wit",
        world: "wasizarlib",
    });

    #[cfg(all(feature = "recovery", not(feature = "controls")))]
    wit_bindgen::generate!({
        path: "wit",
        world: "wasizarlib-recovery",
    });

    #[cfg(all(feature = "controls", not(feature = "recovery")))]
    wit_bindgen::generate!({
        path: "wit",
        world: "wasizarlib-controls",
    });

    #[cfg(all(feature = "controls", feature = "recovery"))]
    wit_bindgen::generate!({
        path: "wit",
        world: "wasizarlib-recovery-controls",
    });

    struct Wasizarlib;

    #[cfg(feature = "controls")]
    struct ControlProgress {
        handle: u32,
        interactive: bool,
        error: std::sync::Mutex<Option<String>>,
    }

    #[cfg(feature = "controls")]
    impl ControlProgress {
        fn failed(&self) -> bool {
            self.error
                .lock()
                .expect("control error lock poisoned")
                .is_some()
        }

        fn record(&self, error: String) {
            let mut first = self.error.lock().expect("control error lock poisoned");
            if first.is_none() {
                *first = Some(error);
            }
        }

        fn event(&self, kind: u32, message: &str, value: u64) {
            if !self.failed()
                && let Err(error) =
                    zar::wasizarlib::archive_controls::event(self.handle, kind, message, value)
            {
                self.record(error);
            }
        }

        fn summary(&self, kind: u32, summary: &zarlib::operations::InputSummary) {
            self.event(
                kind,
                &format!(
                    concat!(
                        "{{\"files\":{},\"empty_files\":{},\"tiny_files\":{},",
                        "\"small_files\":{},\"big_files\":{},\"directories\":{},",
                        "\"symlinks\":{},\"named_pipes\":{},\"devices\":{},",
                        "\"other_special\":{},\"total_bytes\":{}}}"
                    ),
                    summary.files,
                    summary.empty_files,
                    summary.tiny_files,
                    summary.small_files,
                    summary.big_files,
                    summary.directories,
                    summary.symlinks,
                    summary.named_pipes,
                    summary.devices,
                    summary.other_special,
                    summary.total_bytes,
                ),
                0,
            );
        }
    }

    #[cfg(feature = "controls")]
    impl zarlib::operations::Progress for ControlProgress {
        fn message(&self, message: &str) {
            self.event(0, message, 0);
        }
        fn advance(&self, amount: u64) {
            self.event(1, "", amount);
        }
        fn set_total(&self, total: u64) {
            self.event(2, "", total);
        }
        fn start_phase(&self, message: &str, total: u64) {
            self.event(3, message, total);
        }
        fn reset_phase(&self, message: &str, total: u64) {
            self.event(4, message, total);
        }
        fn add_summary(&self, summary: &zarlib::operations::InputSummary) {
            self.summary(5, summary);
        }
        fn extract_summary(&self, summary: &zarlib::operations::InputSummary) {
            self.summary(6, summary);
        }
        fn warning(&self, message: &str) {
            self.event(7, message, 0);
        }
        fn is_interactive(&self) -> bool {
            self.interactive
        }
        fn is_cancelled(&self) -> bool {
            if self.failed() {
                return true;
            }
            match zar::wasizarlib::archive_controls::is_cancelled(self.handle) {
                Ok(cancelled) => cancelled,
                Err(error) => {
                    self.record(error);
                    true
                }
            }
        }
        fn confirm_overwrite(
            &self,
            prompt: &str,
        ) -> Result<zarlib::operations::OverwriteDecision, Box<dyn std::error::Error>> {
            use zar::wasizarlib::archive_controls::OverwriteDecision as HostDecision;
            use zarlib::operations::OverwriteDecision;
            match zar::wasizarlib::archive_controls::confirm_overwrite(self.handle, prompt) {
                Ok(HostDecision::Yes) => Ok(OverwriteDecision::Yes),
                Ok(HostDecision::No) => Ok(OverwriteDecision::No),
                Ok(HostDecision::Always) => Ok(OverwriteDecision::Always),
                Ok(HostDecision::Never) => Ok(OverwriteDecision::Never),
                Err(error) => {
                    self.record(error);
                    Err("overwrite callback failed".into())
                }
            }
        }
    }

    #[cfg(feature = "controls")]
    impl exports::zar::wasizarlib::controlled_operations::Guest for Wasizarlib {
        fn execute(
            operation: String,
            request_json: String,
            handle: u32,
            interactive: bool,
        ) -> Result<String, String> {
            let control = ControlProgress {
                handle,
                interactive,
                error: std::sync::Mutex::new(None),
            };
            let result =
                czarlib::execute_json_with_progress(&operation, &request_json, Some(&control));
            match control
                .error
                .into_inner()
                .expect("control error lock poisoned")
            {
                Some(error) => Err(format!("archive control callback failed: {error}")),
                None => result,
            }
        }
    }

    #[cfg(feature = "controls")]
    impl exports::zar::wasizarlib::bounded_operations::Guest for Wasizarlib {
        fn inspect_reader(
            archive: u32,
            operation: String,
            options_json: String,
        ) -> Result<String, String> {
            czarlib::execute_reader_json(&operation, &options_json, &mut HostStream(archive))
        }

        fn inspect_reader_with_controls(
            archive: u32,
            operation: String,
            options_json: String,
            controls: u32,
        ) -> Result<String, String> {
            let progress = ControlProgress {
                handle: controls,
                interactive: false,
                error: std::sync::Mutex::new(None),
            };
            let result = czarlib::execute_reader_json_with_progress(
                &operation,
                &options_json,
                &mut HostStream(archive),
                Some(&progress),
            );
            match progress
                .error
                .into_inner()
                .expect("control error lock poisoned")
            {
                Some(error) => Err(format!("archive control callback failed: {error}")),
                None => result,
            }
        }
    }

    struct CompressedTransport {
        stream: RefCell<CompressedStream<HostStream>>,
        readable: bool,
        writable: bool,
    }

    const IO_CHUNK: usize = 64 * 1024;

    struct HostStream(u32);

    impl Read for HostStream {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            if buf.is_empty() {
                return Ok(0);
            }
            let max = buf.len().min(IO_CHUNK);
            let data =
                zar::wasizarlib::streams::read(self.0, max as u32).map_err(io::Error::other)?;
            if data.len() > max {
                return Err(io::Error::other("host read exceeded requested size"));
            }
            buf[..data.len()].copy_from_slice(&data);
            Ok(data.len())
        }
    }

    impl Write for HostStream {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if buf.is_empty() {
                return Ok(0);
            }
            let bytes = &buf[..buf.len().min(IO_CHUNK)];
            let count =
                zar::wasizarlib::streams::write(self.0, bytes).map_err(io::Error::other)? as usize;
            if count > bytes.len() {
                return Err(io::Error::other("host write exceeded supplied size"));
            }
            Ok(count)
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    impl Seek for HostStream {
        fn seek(&mut self, position: SeekFrom) -> io::Result<u64> {
            use zar::wasizarlib::streams::SeekPosition;
            let position = match position {
                SeekFrom::Start(n) => SeekPosition::Start(n),
                SeekFrom::Current(n) => SeekPosition::Current(n),
                SeekFrom::End(n) => SeekPosition::End(n),
            };
            zar::wasizarlib::streams::seek(self.0, position).map_err(io::Error::other)
        }
    }

    #[cfg(feature = "recovery")]
    type CleanupErrors = std::rc::Rc<RefCell<Vec<String>>>;

    #[cfg(feature = "recovery")]
    struct RecoveryTransport {
        handle: u32,
        cleanup_errors: CleanupErrors,
    }

    #[cfg(feature = "recovery")]
    fn recovery_error(error: zar::wasizarlib::recovery_streams::Failure) -> io::Error {
        use zar::wasizarlib::recovery_streams::ErrorKind;
        let kind = match error.kind {
            ErrorKind::Fatal => io::ErrorKind::Other,
            ErrorKind::UnexpectedEof => io::ErrorKind::UnexpectedEof,
            ErrorKind::BrokenPipe => io::ErrorKind::BrokenPipe,
            ErrorKind::ConnectionAborted => io::ErrorKind::ConnectionAborted,
            ErrorKind::ConnectionReset => io::ErrorKind::ConnectionReset,
            ErrorKind::ConnectionRefused => io::ErrorKind::ConnectionRefused,
            ErrorKind::NotConnected => io::ErrorKind::NotConnected,
            ErrorKind::TimedOut => io::ErrorKind::TimedOut,
            ErrorKind::WouldBlock => io::ErrorKind::WouldBlock,
        };
        io::Error::new(kind, error.message)
    }

    #[cfg(feature = "recovery")]
    impl Read for RecoveryTransport {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            if buf.is_empty() {
                return Ok(0);
            }
            let max = buf.len().min(IO_CHUNK);
            let data = zar::wasizarlib::recovery_streams::read(self.handle, max as u32)
                .map_err(recovery_error)?;
            if data.len() > max {
                return Err(io::Error::other("host read exceeded requested size"));
            }
            buf[..data.len()].copy_from_slice(&data);
            Ok(data.len())
        }
    }

    #[cfg(feature = "recovery")]
    impl Write for RecoveryTransport {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if buf.is_empty() {
                return Ok(0);
            }
            let bytes = &buf[..buf.len().min(IO_CHUNK)];
            let count = zar::wasizarlib::recovery_streams::write(self.handle, bytes)
                .map_err(recovery_error)? as usize;
            if count > bytes.len() {
                return Err(io::Error::other("host write exceeded supplied size"));
            }
            Ok(count)
        }

        fn flush(&mut self) -> io::Result<()> {
            zar::wasizarlib::recovery_streams::flush(self.handle).map_err(recovery_error)
        }
    }

    #[cfg(feature = "recovery")]
    impl Drop for RecoveryTransport {
        fn drop(&mut self) {
            if let Err(error) = zar::wasizarlib::recovery_streams::close(self.handle) {
                self.cleanup_errors.borrow_mut().push(error);
            }
        }
    }

    #[cfg(feature = "recovery")]
    fn recoverable_transfer(
        endpoint: u32,
        connector: u32,
        options: exports::zar::wasizarlib::recoverable::Options,
        sending: bool,
    ) -> Result<(), exports::zar::wasizarlib::recoverable::Failure> {
        use exports::zar::wasizarlib::recoverable::Failure;
        use zarlib::operations::{
            StreamRecoveryOptions, receive_recoverable_stream, send_recoverable_stream,
        };
        let cleanup_errors: CleanupErrors = Default::default();
        let options = StreamRecoveryOptions {
            max_reconnects: options.max_reconnects as usize,
            reconnect_delay: std::time::Duration::from_millis(options.reconnect_delay_ms),
        };
        let connect = || {
            let handle =
                zar::wasizarlib::recovery_streams::connect(connector).map_err(recovery_error)?;
            Ok(RecoveryTransport {
                handle,
                cleanup_errors: cleanup_errors.clone(),
            })
        };
        let result = if sending {
            send_recoverable_stream(&mut HostStream(endpoint), options, connect)
        } else {
            receive_recoverable_stream(&mut HostStream(endpoint), options, connect)
        };
        let errors = std::mem::take(&mut *cleanup_errors.borrow_mut());
        match (result, errors.is_empty()) {
            (Ok(()), true) => Ok(()),
            (result, _) => Err(Failure {
                transfer_error: result.err().map(|error| error.to_string()),
                cleanup_errors: errors,
            }),
        }
    }

    #[cfg(feature = "recovery")]
    impl exports::zar::wasizarlib::recoverable::Guest for Wasizarlib {
        fn send(
            source: u32,
            connector: u32,
            options: exports::zar::wasizarlib::recoverable::Options,
        ) -> Result<(), exports::zar::wasizarlib::recoverable::Failure> {
            recoverable_transfer(source, connector, options, true)
        }

        fn receive(
            destination: u32,
            connector: u32,
            options: exports::zar::wasizarlib::recoverable::Options,
        ) -> Result<(), exports::zar::wasizarlib::recoverable::Failure> {
            recoverable_transfer(destination, connector, options, false)
        }
    }

    fn block_id(
        id: exports::zar::wasizarlib::operations::StreamBlockId,
    ) -> Result<StreamBlockId, String> {
        let stream_id = id
            .stream_id
            .try_into()
            .map_err(|_| "stream ID must contain exactly 16 bytes".to_string())?;
        Ok(StreamBlockId {
            stream_id,
            block_index: id.block_index,
        })
    }

    fn exported_block_id(id: StreamBlockId) -> exports::zar::wasizarlib::operations::StreamBlockId {
        exports::zar::wasizarlib::operations::StreamBlockId {
            stream_id: id.stream_id.to_vec(),
            block_index: id.block_index,
        }
    }

    impl exports::zar::wasizarlib::operations::GuestCompressedStream for CompressedTransport {
        fn read(&self, max_bytes: u32) -> Result<Vec<u8>, String> {
            if !self.readable {
                return Err("transport is not readable".into());
            }
            let mut output = vec![0; (max_bytes as usize).min(COMPRESSED_STREAM_BLOCK_SIZE)];
            let n = self
                .stream
                .borrow_mut()
                .read(&mut output)
                .map_err(|error| error.to_string())?;
            output.truncate(n);
            Ok(output)
        }

        fn write(&self, bytes: Vec<u8>) -> Result<u32, String> {
            if !self.writable {
                return Err("transport is not writable".into());
            }
            if bytes.len() > COMPRESSED_STREAM_BLOCK_SIZE {
                return Err("write exceeds the 1 MiB transfer limit".into());
            }
            self.stream
                .borrow_mut()
                .write(&bytes)
                .map(|n| n as u32)
                .map_err(|error| error.to_string())
        }

        fn flush(&self) -> Result<(), String> {
            self.stream
                .borrow_mut()
                .flush()
                .map_err(|error| error.to_string())
        }

        fn last_written_block(
            &self,
        ) -> Option<exports::zar::wasizarlib::operations::StreamBlockId> {
            self.stream
                .borrow()
                .last_written_block()
                .map(exported_block_id)
        }

        fn last_read_block(&self) -> Option<exports::zar::wasizarlib::operations::StreamBlockId> {
            self.stream
                .borrow()
                .last_read_block()
                .map(exported_block_id)
        }

        fn next_write_block(&self) -> Option<exports::zar::wasizarlib::operations::StreamBlockId> {
            self.stream
                .borrow()
                .next_write_block()
                .map(exported_block_id)
        }
    }

    impl exports::zar::wasizarlib::operations::Guest for Wasizarlib {
        type CompressedStream = CompressedTransport;

        fn execute(operation: String, request_json: String) -> Result<String, String> {
            super::execute_json(&operation, &request_json)
        }

        fn remove_archive_commits(
            archive: String,
            commits: Vec<String>,
            output: Option<String>,
            password: Option<Vec<u8>>,
            passwords: Vec<exports::zar::wasizarlib::operations::CommitPasswordBytes>,
        ) -> Result<bool, String> {
            let mut set = PasswordSet::new(password);
            let mut seen = std::collections::HashSet::new();
            for entry in passwords {
                let id = parse_commit_id(&entry.commit).map_err(|error| error.to_string())?;
                if !seen.insert(id) {
                    return Err(format!("duplicate password for commit {}", entry.commit));
                }
                set.insert_for_commit(id, entry.password);
            }
            zarlib::operations::remove_archive_commits_with_passwords(
                &archive,
                &commits,
                output.as_deref(),
                &set,
            )
            .map(|result| result.replay_validated)
            .map_err(|error| error.to_string())
        }

        fn rename_archive_entries(
            archive: String,
            renames: Vec<exports::zar::wasizarlib::operations::ArchiveRename>,
            base: Option<String>,
            password: Option<Vec<u8>>,
            passwords: Vec<exports::zar::wasizarlib::operations::CommitPasswordBytes>,
            algorithm: Option<exports::zar::wasizarlib::operations::Aead>,
            scope: Option<exports::zar::wasizarlib::operations::EncryptionScope>,
        ) -> Result<(), String> {
            use exports::zar::wasizarlib::operations::{Aead, EncryptionScope as WitScope};
            let password = password.map(Zeroizing::new);
            let passwords = passwords
                .into_iter()
                .map(|entry| (entry.commit, Zeroizing::new(entry.password)))
                .collect::<Vec<_>>();
            if renames.is_empty() {
                return Err("renames must not be empty".into());
            }
            let paths = renames
                .into_iter()
                .map(|entry| {
                    Ok((
                        ArchivePath::new(entry.source).map_err(|e| e.to_string())?,
                        ArchivePath::new(entry.destination).map_err(|e| e.to_string())?,
                    ))
                })
                .collect::<Result<Vec<_>, String>>()?;
            let algorithm = match algorithm.unwrap_or(Aead::Aes256Gcm) {
                Aead::Aes256Gcm => ContentAead::Aes256Gcm,
                Aead::Chacha20Poly1305 => ContentAead::ChaCha20Poly1305,
            };
            let scope = match scope.unwrap_or(WitScope::HeaderAndData) {
                WitScope::Data => EncryptionScope::Data,
                WitScope::Header => EncryptionScope::Header,
                WitScope::HeaderAndData => EncryptionScope::HeaderAndData,
            };
            let mut set = PasswordSet::new(password.as_ref().map(|p| p.to_vec()));
            let mut seen = std::collections::HashSet::new();
            for (commit, secret) in passwords {
                let id = parse_commit_id(&commit).map_err(|error| error.to_string())?;
                if !seen.insert(id) {
                    return Err(format!("duplicate password for commit {commit}"));
                }
                set.insert_for_commit(id, secret.to_vec());
            }
            let encryption = password
                .as_ref()
                .map(|value| (value.as_slice(), algorithm, scope));
            let result = match base.as_deref() {
                Some(base) => zarlib::operations::rename_overlay_entries_with_encryption(
                    base, &archive, &paths, encryption, &set,
                ),
                None => zarlib::operations::rename_archive_entries_with_encryption(
                    &archive, &paths, encryption, &set,
                ),
            };
            result.map_err(|error| error.to_string())
        }

        fn open_compressed_stream(
            handle: u32,
            readable: bool,
            writable: bool,
            legacy: bool,
            next_write: Option<exports::zar::wasizarlib::operations::StreamBlockId>,
            next_read: Option<exports::zar::wasizarlib::operations::StreamBlockId>,
        ) -> Result<exports::zar::wasizarlib::operations::CompressedStream, String> {
            if !readable && !writable {
                return Err("transport must be readable or writable".into());
            }
            if legacy && (next_write.is_some() || next_read.is_some()) {
                return Err("legacy streams cannot resume with block IDs".into());
            }
            let stream = if legacy {
                CompressedStream::new_legacy(HostStream(handle))
            } else {
                CompressedStream::resume(
                    HostStream(handle),
                    next_write.map(block_id).transpose()?,
                    next_read.map(block_id).transpose()?,
                )
            };
            Ok(exports::zar::wasizarlib::operations::CompressedStream::new(
                CompressedTransport {
                    stream: RefCell::new(stream),
                    readable,
                    writable,
                },
            ))
        }

        fn create_from_streams(
            archive: u32,
            inputs: Vec<exports::zar::wasizarlib::operations::StreamInput>,
            options: exports::zar::wasizarlib::operations::CreateOptions,
        ) -> Result<(), String> {
            Self::create_from_streams_with_entries(archive, inputs, options, "{}".to_owned())
        }

        fn create_from_streams_with_entries(
            archive: u32,
            inputs: Vec<exports::zar::wasizarlib::operations::StreamInput>,
            options: exports::zar::wasizarlib::operations::CreateOptions,
            entries_json: String,
        ) -> Result<(), String> {
            use exports::zar::wasizarlib::operations::{CreateOptionsBytes, EncryptionBytes};
            Self::create_from_streams_bytes(
                archive,
                inputs,
                CreateOptionsBytes {
                    block_size: options.block_size,
                    compression_level: options.compression_level,
                    encryption: options.encryption.map(|value| EncryptionBytes {
                        password: value.password.into_bytes(),
                        algorithm: value.algorithm,
                        scope: value.scope,
                    }),
                },
                entries_json,
            )
        }

        fn create_from_streams_bytes(
            archive: u32,
            inputs: Vec<exports::zar::wasizarlib::operations::StreamInput>,
            options: exports::zar::wasizarlib::operations::CreateOptionsBytes,
            entries_json: String,
        ) -> Result<(), String> {
            use exports::zar::wasizarlib::operations::{Aead, EncryptionScope as Scope};
            let encryption_parts = options.encryption.map(|value| {
                (
                    Zeroizing::new(value.password),
                    match value.algorithm {
                        Aead::Aes256Gcm => ContentAead::Aes256Gcm,
                        Aead::Chacha20Poly1305 => ContentAead::ChaCha20Poly1305,
                    },
                    match value.scope {
                        Scope::Data => EncryptionScope::Data,
                        Scope::Header => EncryptionScope::Header,
                        Scope::HeaderAndData => EncryptionScope::HeaderAndData,
                    },
                )
            });
            let (entries, metadata) = czarlib::parse_stream_entries_json(&entries_json)?;
            let encryption = encryption_parts
                .as_ref()
                .map(|(password, algorithm, scope)| StreamEncryption {
                    password: password.as_slice(),
                    algorithm: *algorithm,
                    scope: *scope,
                });
            let mut readers: Vec<_> = inputs
                .iter()
                .map(|input| HostStream(input.handle))
                .collect();
            let mut streams: Vec<_> = inputs
                .iter()
                .zip(&mut readers)
                .map(|(input, reader)| StreamInput {
                    path: &input.path,
                    reader,
                })
                .collect();
            create_archive_from_readers_with_entries(
                &mut HostStream(archive),
                &mut streams,
                &entries,
                &metadata,
                EncodingOptions {
                    block_size: options.block_size as usize,
                    compression_level: options.compression_level,
                },
                encryption,
            )
            .map_err(|error| error.to_string())
        }

        fn extract_to_stream(
            archive: u32,
            path: String,
            output: u32,
            password: Option<String>,
            passwords: Vec<exports::zar::wasizarlib::operations::CommitPassword>,
            to: Option<String>,
        ) -> Result<u64, String> {
            use exports::zar::wasizarlib::operations::CommitPasswordBytes;
            Self::extract_to_stream_bytes(
                archive,
                path,
                output,
                password.map(String::into_bytes),
                passwords
                    .into_iter()
                    .map(|entry| CommitPasswordBytes {
                        commit: entry.commit,
                        password: entry.password.into_bytes(),
                    })
                    .collect(),
                to,
            )
        }

        fn extract_to_stream_bytes(
            archive: u32,
            path: String,
            output: u32,
            password: Option<Vec<u8>>,
            passwords: Vec<exports::zar::wasizarlib::operations::CommitPasswordBytes>,
            to: Option<String>,
        ) -> Result<u64, String> {
            let passwords: Vec<_> = passwords
                .into_iter()
                .map(|entry| (entry.commit, Zeroizing::new(entry.password)))
                .collect();
            let mut set = PasswordSet::new(password);
            for (commit, password) in passwords {
                let id = parse_commit_id(&commit).map_err(|error| error.to_string())?;
                set.insert_for_commit(id, password.to_vec());
            }
            extract_single_file_to_writer(
                &mut HostStream(archive),
                &path,
                &mut HostStream(output),
                &set,
                to.as_deref(),
            )
            .map_err(|error| error.to_string())
        }
    }

    export!(Wasizarlib);
}

#[cfg(all(target_os = "wasi", not(feature = "streaming")))]
mod component {
    wit_bindgen::generate!({
        path: "wit/legacy",
        world: "wasizarlib",
    });

    struct Wasizarlib;

    impl exports::zar::wasizarlib::operations::Guest for Wasizarlib {
        fn execute(operation: String, request_json: String) -> Result<String, String> {
            super::execute_json(&operation, &request_json)
        }
    }

    export!(Wasizarlib);
}

#[cfg(test)]
mod tests {
    use super::execute_json;

    #[test]
    fn execute_json_reports_invalid_requests() {
        assert!(
            execute_json("check_archive", "not-json")
                .unwrap_err()
                .starts_with("invalid request JSON:")
        );
    }
}
