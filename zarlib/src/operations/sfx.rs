//! Self-extracting ZAR container assembly and embedded-archive reading.
//!
//! An SFX file consists of a platform executable, one plain ZAR archive, and a
//! fixed 40-byte trailer. Callers choose a stub built for the target OS/CPU.

use super::common::{TEMP_FILE_ID, TemporaryFiles, unique_temp_file_id};
use crate::{CONTAINER_MAGIC, ContainerHeader};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

pub const SFX_TRAILER_SIZE: usize = 40;
const SFX_MAGIC: [u8; 8] = *b"ZARSFX\0\0";
const SFX_VERSION: u32 = 1;

/// Returns the packaged stub directory name for a supported operating system and architecture.
#[must_use]
pub fn sfx_platform_name(os: &str, architecture: &str) -> Option<&'static str> {
    match (os, architecture) {
        ("linux", "x86_64") => Some("linux-x86_64"),
        ("linux", "aarch64") => Some("linux-aarch64"),
        ("windows", "x86_64") => Some("windows-x86_64"),
        ("windows", "aarch64") => Some("windows-aarch64"),
        ("macos", "x86_64") => Some("macos-x86_64"),
        ("macos", "aarch64") => Some("macos-aarch64"),
        _ => None,
    }
}

/// Returns the packaged stub directory name for the current host, if supported.
#[must_use]
pub fn current_sfx_platform_name() -> Option<&'static str> {
    sfx_platform_name(std::env::consts::OS, std::env::consts::ARCH)
}

/// Returns the standard locations in which installed SFX stubs are searched.
#[must_use]
pub fn sfx_stub_search_roots(executable: &Path) -> Vec<PathBuf> {
    let Some(bin_dir) = executable.parent() else {
        return Vec::new();
    };
    let mut roots = vec![bin_dir.join("sfx-stubs")];
    if let Some(prefix) = bin_dir.parent() {
        roots.push(prefix.join("share/zar-rs/sfx-stubs"));
        if prefix.file_name().is_some_and(|name| name != "usr") {
            roots.push(prefix.join("usr/share/zar-rs/sfx-stubs"));
        }
        roots.push(prefix.join("Resources/sfx-stubs"));
    }
    roots
}

/// Location of the plain ZAR payload within a self-extracting executable.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SfxArchiveInfo {
    pub stub_size: u64,
    pub archive_offset: u64,
    pub archive_size: u64,
}

impl SfxArchiveInfo {
    fn encode(self) -> [u8; SFX_TRAILER_SIZE] {
        let mut bytes = [0_u8; SFX_TRAILER_SIZE];
        bytes[0..8].copy_from_slice(&self.archive_offset.to_le_bytes());
        bytes[8..16].copy_from_slice(&self.archive_size.to_le_bytes());
        bytes[16..24].copy_from_slice(&self.stub_size.to_le_bytes());
        bytes[24..28].copy_from_slice(&SFX_VERSION.to_le_bytes());
        // Bytes 28..32 are reserved and must be zero.
        bytes[32..40].copy_from_slice(&SFX_MAGIC);
        bytes
    }

    fn decode(
        bytes: &[u8; SFX_TRAILER_SIZE],
        file_size: u64,
    ) -> Result<Self, Box<dyn std::error::Error>> {
        if bytes[32..40] != SFX_MAGIC {
            return Err("invalid SFX trailer magic".into());
        }
        let version = u32::from_le_bytes(bytes[24..28].try_into().expect("fixed slice"));
        if version != SFX_VERSION {
            return Err(format!("unsupported SFX trailer version: {version}").into());
        }
        if bytes[28..32] != [0; 4] {
            return Err("invalid SFX trailer reserved bits".into());
        }
        let info = Self {
            archive_offset: u64::from_le_bytes(bytes[0..8].try_into().expect("fixed slice")),
            archive_size: u64::from_le_bytes(bytes[8..16].try_into().expect("fixed slice")),
            stub_size: u64::from_le_bytes(bytes[16..24].try_into().expect("fixed slice")),
        };
        if info.stub_size == 0 {
            return Err("invalid SFX trailer: empty stub".into());
        }
        if info.archive_offset != info.stub_size {
            return Err("invalid SFX trailer: archive does not follow the stub".into());
        }
        if info.archive_size < crate::CONTAINER_HEADER_SIZE {
            return Err("invalid SFX trailer: embedded archive is too small".into());
        }
        let archive_end = info
            .archive_offset
            .checked_add(info.archive_size)
            .ok_or("invalid SFX trailer: archive range overflow")?;
        let expected_end = file_size
            .checked_sub(SFX_TRAILER_SIZE as u64)
            .ok_or("invalid SFX trailer: file is too small")?;
        if archive_end != expected_end {
            return Err("invalid SFX trailer: archive range does not match file size".into());
        }
        Ok(info)
    }
}

/// Reads and validates the fixed trailer. Ordinary executables return `None`;
/// a file with SFX magic but inconsistent metadata returns an error.
pub fn read_sfx_archive(path: &Path) -> Result<Option<SfxArchiveInfo>, Box<dyn std::error::Error>> {
    let mut file = File::open(path)?;
    let file_size = file.metadata()?.len();
    if file_size < SFX_TRAILER_SIZE as u64 {
        return Ok(None);
    }
    file.seek(SeekFrom::End(-(SFX_TRAILER_SIZE as i64)))?;
    let mut bytes = [0_u8; SFX_TRAILER_SIZE];
    file.read_exact(&mut bytes)?;
    if bytes[32..40] != SFX_MAGIC {
        return Ok(None);
    }
    SfxArchiveInfo::decode(&bytes, file_size).map(Some)
}

fn copy_region(
    reader: &mut File,
    writer: &mut File,
    offset: u64,
    size: u64,
) -> Result<(), Box<dyn std::error::Error>> {
    reader.seek(SeekFrom::Start(offset))?;
    let copied = io::copy(&mut reader.take(size), writer)?;
    if copied != size {
        return Err(io::Error::new(
            io::ErrorKind::UnexpectedEof,
            format!("embedded region is truncated: expected {size} bytes, copied {copied}"),
        )
        .into());
    }
    Ok(())
}

fn validate_embedded_magic(
    file: &mut File,
    info: SfxArchiveInfo,
) -> Result<(), Box<dyn std::error::Error>> {
    file.seek(SeekFrom::Start(info.archive_offset))?;
    let mut magic = [0_u8; 4];
    file.read_exact(&mut magic)?;
    if magic != CONTAINER_MAGIC {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "embedded ZAR archive has invalid magic",
        )
        .into());
    }
    Ok(())
}

/// Copies the embedded plain ZAR to a new file without loading it into memory.
/// The destination is removed if validation or copying fails.
pub fn materialize_sfx_archive(
    source: &Path,
    destination: &Path,
) -> Result<SfxArchiveInfo, Box<dyn std::error::Error>> {
    let info = read_sfx_archive(source)?.ok_or("not a self-extracting ZAR archive")?;
    let mut cleanup = TemporaryFiles(Vec::new());
    let result = (|| {
        let mut input = File::open(source)?;
        validate_embedded_magic(&mut input, info)?;
        let mut output = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(destination)?;
        cleanup.0.push(destination.to_path_buf());
        copy_region(
            &mut input,
            &mut output,
            info.archive_offset,
            info.archive_size,
        )?;
        output.sync_all()?;
        ContainerHeader::read_from(&mut File::open(destination)?)?;
        Ok(info)
    })();
    if result.is_ok() {
        cleanup.0.clear();
    }
    result
}

/// Assembles `stub + archive + trailer` and atomically publishes `output`.
/// If `stub` is itself an SFX file, only its original stub is reused.
pub fn write_self_extracting_archive(
    output: &Path,
    archive: &Path,
    stub: &Path,
    overwrite: bool,
) -> Result<SfxArchiveInfo, Box<dyn std::error::Error>> {
    if output.exists() && !overwrite {
        return Err(format!("archive already exists: {}", output.display()).into());
    }
    if output.file_name().is_none() {
        return Err("archive path has no filename".into());
    }
    if super::transform::paths_refer_to_same_file(archive, output)?
        || super::transform::paths_refer_to_same_file(stub, output)?
        || super::transform::paths_refer_to_same_file(archive, stub)?
    {
        return Err("SFX output, archive, and stub must be different files".into());
    }
    let parent = output
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    if !parent.is_dir() {
        return Err(format!("archive parent is not a directory: {}", parent.display()).into());
    }

    let mut plain = File::open(archive)?;
    ContainerHeader::read_from(&mut plain)?;
    let archive_size = plain.metadata()?.len();
    let stub_metadata = stub.metadata()?;
    let stub_size = read_sfx_archive(stub)?.map_or(stub_metadata.len(), |info| info.stub_size);
    if stub_size == 0 {
        return Err("SFX stub is empty".into());
    }
    let info = SfxArchiveInfo {
        stub_size,
        archive_offset: stub_size,
        archive_size,
    };

    let id = TEMP_FILE_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let unique_id = unique_temp_file_id()?;
    let stem = output
        .file_name()
        .ok_or("archive path has no filename")?
        .to_string_lossy();
    let temporary = parent.join(format!(".{stem}.zarc-sfx-{unique_id}-{id}.tmp"));
    let mut cleanup = TemporaryFiles(Vec::new());
    let mut output_file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(&temporary)?;
    cleanup.0.push(temporary.clone());
    let mut stub_file = File::open(stub)?;
    copy_region(&mut stub_file, &mut output_file, 0, stub_size)?;
    copy_region(&mut plain, &mut output_file, 0, archive_size)?;
    output_file.write_all(&info.encode())?;
    output_file.sync_all()?;
    drop(output_file);

    if read_sfx_archive(&temporary)? != Some(info) {
        return Err("assembled SFX archive failed trailer validation".into());
    }
    let mut assembled = File::open(&temporary)?;
    validate_embedded_magic(&mut assembled, info)?;
    std::fs::set_permissions(&temporary, stub_metadata.permissions())?;
    if overwrite {
        super::transform::replace_archive(&temporary, output)?;
    } else {
        super::create::publish_new_archive(&temporary, output)?;
    }
    drop(cleanup);
    Ok(info)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::operations::{create_archive, extract_archive};
    use std::path::PathBuf;

    #[test]
    fn maps_supported_sfx_platforms() {
        assert_eq!(sfx_platform_name("linux", "x86_64"), Some("linux-x86_64"));
        assert_eq!(sfx_platform_name("linux", "aarch64"), Some("linux-aarch64"));
        assert_eq!(
            sfx_platform_name("windows", "x86_64"),
            Some("windows-x86_64")
        );
        assert_eq!(
            sfx_platform_name("windows", "aarch64"),
            Some("windows-aarch64")
        );
        assert_eq!(sfx_platform_name("macos", "x86_64"), Some("macos-x86_64"));
        assert_eq!(sfx_platform_name("macos", "aarch64"), Some("macos-aarch64"));
        assert_eq!(sfx_platform_name("freebsd", "x86_64"), None);
    }

    #[test]
    fn finds_portable_and_system_stub_roots() {
        let roots = sfx_stub_search_roots(Path::new("/usr/bin/zarc"));
        assert_eq!(
            roots,
            vec![
                PathBuf::from("/usr/bin/sfx-stubs"),
                PathBuf::from("/usr/share/zar-rs/sfx-stubs"),
                PathBuf::from("/usr/Resources/sfx-stubs")
            ]
        );
    }

    fn fixture() -> (tempfile::TempDir, PathBuf, PathBuf, PathBuf) {
        let directory = tempfile::tempdir().unwrap();
        let input = directory.path().join("input.txt");
        let archive = directory.path().join("plain.zar");
        let stub = directory.path().join("stub");
        std::fs::write(&input, b"self-extracting payload").unwrap();
        create_archive(archive.to_str().unwrap(), std::slice::from_ref(&input)).unwrap();
        std::fs::write(&stub, b"\x7fELF-test-stub").unwrap();
        (directory, input, archive, stub)
    }

    #[test]
    fn assembles_materializes_and_extracts_sfx() {
        let (directory, _input, archive, stub) = fixture();
        let output = directory.path().join("package");
        let plain_bytes = std::fs::read(&archive).unwrap();
        let info = write_self_extracting_archive(&output, &archive, &stub, false).unwrap();

        assert_eq!(info.stub_size, std::fs::metadata(&stub).unwrap().len());
        assert_eq!(info.archive_offset, info.stub_size);
        assert_eq!(info.archive_size, plain_bytes.len() as u64);
        let bytes = std::fs::read(&output).unwrap();
        assert_eq!(&bytes[..info.stub_size as usize], b"\x7fELF-test-stub");
        assert_eq!(
            &bytes[info.archive_offset as usize..info.archive_offset as usize + plain_bytes.len()],
            plain_bytes
        );
        assert_eq!(read_sfx_archive(&archive).unwrap(), None);
        assert_eq!(read_sfx_archive(&output).unwrap(), Some(info));

        let existing = directory.path().join("existing.zar");
        std::fs::write(&existing, b"keep existing destination").unwrap();
        assert!(materialize_sfx_archive(&output, &existing).is_err());
        assert_eq!(
            std::fs::read(&existing).unwrap(),
            b"keep existing destination"
        );

        let embedded = directory.path().join("embedded.zar");
        assert_eq!(materialize_sfx_archive(&output, &embedded).unwrap(), info);
        assert_eq!(std::fs::read(&embedded).unwrap(), plain_bytes);
        let destination = directory.path().join("extracted");
        extract_archive(embedded.to_str().unwrap(), &destination, false).unwrap();
        assert_eq!(
            std::fs::read(destination.join("input.txt")).unwrap(),
            b"self-extracting payload"
        );

        let before = std::fs::read(&output).unwrap();
        assert!(write_self_extracting_archive(&output, &archive, &stub, false).is_err());
        assert_eq!(std::fs::read(&output).unwrap(), before);
    }

    #[test]
    fn reuses_original_stub_and_preserves_executable_permissions() {
        let (directory, _input, archive, stub) = fixture();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&stub, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        let first = directory.path().join("first");
        let first_info = write_self_extracting_archive(&first, &archive, &stub, false).unwrap();
        let second = directory.path().join("second");
        let second_info = write_self_extracting_archive(&second, &archive, &first, false).unwrap();
        assert_eq!(second_info.stub_size, first_info.stub_size);
        assert_eq!(
            &std::fs::read(&second).unwrap()[..first_info.stub_size as usize],
            &std::fs::read(&first).unwrap()[..first_info.stub_size as usize]
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_ne!(
                std::fs::metadata(&second).unwrap().permissions().mode() & 0o111,
                0
            );
        }
    }

    #[test]
    fn rejects_invalid_trailers_and_embedded_magic() {
        let (directory, _input, archive, stub) = fixture();
        let output = directory.path().join("package");
        let info = write_self_extracting_archive(&output, &archive, &stub, false).unwrap();
        let mut bytes = std::fs::read(&output).unwrap();
        let trailer = bytes.len() - SFX_TRAILER_SIZE;
        bytes[trailer..trailer + 8].copy_from_slice(&u64::MAX.to_le_bytes());
        std::fs::write(&output, bytes).unwrap();
        assert!(read_sfx_archive(&output).is_err());

        let valid = directory.path().join("valid");
        write_self_extracting_archive(&valid, &archive, &stub, false).unwrap();
        let mut file = OpenOptions::new().write(true).open(&valid).unwrap();
        file.seek(SeekFrom::Start(info.archive_offset)).unwrap();
        file.write_all(b"NOPE").unwrap();
        drop(file);
        assert!(materialize_sfx_archive(&valid, &directory.path().join("bad.zar")).is_err());
    }
}
