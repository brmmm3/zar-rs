use std::ffi::{OsStr, OsString};
use std::io::{self, IsTerminal, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use zarlib::operations::{
    CollisionPolicy, ExistingPolicy, ExtractionOptions, FilterSet, PasswordSet, PreparedExtraction,
    Progress, parse_commit_id,
};
use zarlib::{ContentAead, TocEntry};
use zeroize::Zeroizing;

const HELP: &str = "Minimal ZAR-only self-extracting archive stub

Usage:
  <package> [extract] [OPTIONS]
  <package> info [OPTIONS]
  <package> list [OPTIONS]

Commands (case-insensitive):
  extract, e, x  Extract the embedded ZAR (default)
  info, i        Show embedded commit information
  list, l        List embedded archive entries

Common options:
  --password                 Prompt for the default archive password
  --password-stdin           Read the default password from redirected stdin
  --password-for COMMIT_ID   Prompt for a commit-specific password (repeatable)
  -h, --help                 Show this help

Extract options:
  -o, --output DIR           Destination directory (default: .)
  --overwrite                Overwrite existing files
  --existing POLICY          error, overwrite, skip, or ask
  --collision POLICY         error, rename, first, latest, or ask
  --to COMMIT_ID             Extract through a specific commit
  --dry-run                  Plan without writing files
  --metadata                 Restore supported metadata
  --symlinks                 Restore safe symbolic links
  --allow-external-link-targets
  --devices                  Restore supported device entries
  --strip-top-level          Remove the first path component
  --recheck-block-checksums auto|always|never

Only the embedded ZAR format is supported; foreign archives are not accepted.";

#[derive(Default)]
struct CommonOptions {
    password: bool,
    password_stdin: bool,
    password_for: Vec<String>,
}

struct ExtractOptions {
    common: CommonOptions,
    output: PathBuf,
    to: Option<String>,
    collision: CollisionPolicy,
    existing: ExistingPolicy,
    dry_run: bool,
    metadata: bool,
    symlinks: bool,
    allow_external_link_targets: bool,
    devices: bool,
    strip_top_level: bool,
    validate_on_read: bool,
}

impl Default for ExtractOptions {
    fn default() -> Self {
        Self {
            common: CommonOptions::default(),
            output: PathBuf::from("."),
            to: None,
            collision: CollisionPolicy::Error,
            existing: ExistingPolicy::Error,
            dry_run: false,
            metadata: false,
            symlinks: false,
            allow_external_link_targets: false,
            devices: false,
            strip_top_level: false,
            validate_on_read: true,
        }
    }
}

#[derive(Default)]
struct InfoOptions {
    common: CommonOptions,
    verbose: u8,
}

#[derive(Default)]
struct ListOptions {
    common: CommonOptions,
    to: Option<String>,
}

enum Action {
    Extract(ExtractOptions),
    Info(InfoOptions),
    List(ListOptions),
    Help,
    Version,
}

fn take_value(arguments: &[OsString], index: &mut usize, option: &str) -> Result<OsString, String> {
    *index += 1;
    arguments
        .get(*index)
        .cloned()
        .ok_or_else(|| format!("{option} requires a value"))
}

fn take_string(arguments: &[OsString], index: &mut usize, option: &str) -> Result<String, String> {
    take_value(arguments, index, option)?
        .into_string()
        .map_err(|_| format!("{option} value must be valid UTF-8"))
}

fn is_help(option: &OsStr) -> bool {
    option == "--help" || option == "-h"
}

fn parse_common(
    arguments: &[OsString],
    index: &mut usize,
    common: &mut CommonOptions,
) -> Result<bool, String> {
    let option = arguments[*index].to_string_lossy();
    match option.as_ref() {
        "--no-config" => {}
        "--password" => common.password = true,
        "--password-stdin" => common.password_stdin = true,
        "--password-for" => {
            common
                .password_for
                .push(take_string(arguments, index, "--password-for")?);
        }
        _ => return Ok(false),
    }
    *index += 1;
    Ok(true)
}

fn validate_common(common: &CommonOptions) -> Result<(), String> {
    if common.password && common.password_stdin {
        return Err("--password and --password-stdin cannot be used together".into());
    }
    if common.password_stdin && !common.password_for.is_empty() {
        return Err("--password-stdin and --password-for cannot be used together".into());
    }
    Ok(())
}

fn parse_existing(value: &str) -> Result<ExistingPolicy, String> {
    match value {
        "error" => Ok(ExistingPolicy::Error),
        "overwrite" => Ok(ExistingPolicy::Overwrite),
        "skip" => Ok(ExistingPolicy::Skip),
        "ask" => Ok(ExistingPolicy::Ask),
        _ => Err(format!("invalid existing-file policy: {value}")),
    }
}

fn parse_collision(value: &str) -> Result<CollisionPolicy, String> {
    match value {
        "error" => Ok(CollisionPolicy::Error),
        "rename" => Ok(CollisionPolicy::Rename),
        "first" => Ok(CollisionPolicy::First),
        "latest" => Ok(CollisionPolicy::Latest),
        "ask" => Ok(CollisionPolicy::Ask),
        _ => Err(format!("invalid collision policy: {value}")),
    }
}

fn parse_extract(arguments: &[OsString], mut index: usize) -> Result<Action, String> {
    let mut options = ExtractOptions::default();
    let mut existing_selected = false;
    while index < arguments.len() {
        let option = arguments[index].to_string_lossy();
        if is_help(&arguments[index]) {
            return Ok(Action::Help);
        }
        if parse_common(arguments, &mut index, &mut options.common)? {
            continue;
        }
        match option.as_ref() {
            "-o" | "--output" => {
                options.output = PathBuf::from(take_value(arguments, &mut index, "--output")?);
            }
            "--overwrite" => {
                if existing_selected {
                    return Err("existing-file policy was specified more than once".into());
                }
                options.existing = ExistingPolicy::Overwrite;
                existing_selected = true;
            }
            "--existing" => {
                if existing_selected {
                    return Err("existing-file policy was specified more than once".into());
                }
                options.existing =
                    parse_existing(&take_string(arguments, &mut index, "--existing")?)?;
                existing_selected = true;
            }
            "--collision" => {
                options.collision =
                    parse_collision(&take_string(arguments, &mut index, "--collision")?)?;
            }
            "--to" => options.to = Some(take_string(arguments, &mut index, "--to")?),
            "--dry-run" => options.dry_run = true,
            "--metadata" | "--preserve-metadata" => options.metadata = true,
            "--symlinks" => options.symlinks = true,
            "--allow-external-link-targets" => options.allow_external_link_targets = true,
            "--devices" => options.devices = true,
            "--strip-top-level" => options.strip_top_level = true,
            "--no-progress" => {}
            "--recheck-block-checksums" => {
                let mode = take_string(arguments, &mut index, "--recheck-block-checksums")?;
                options.validate_on_read = match mode.as_str() {
                    "auto" | "always" => true,
                    "never" => false,
                    _ => return Err(format!("invalid checksum mode: {mode}")),
                };
            }
            _ => return Err(format!("unsupported extract argument: {option}")),
        }
        index += 1;
    }
    if options.allow_external_link_targets && !options.symlinks {
        return Err("--allow-external-link-targets requires --symlinks".into());
    }
    validate_common(&options.common)?;
    Ok(Action::Extract(options))
}

fn parse_info(arguments: &[OsString], mut index: usize) -> Result<Action, String> {
    let mut options = InfoOptions::default();
    while index < arguments.len() {
        let option = arguments[index].to_string_lossy();
        if is_help(&arguments[index]) {
            return Ok(Action::Help);
        }
        if parse_common(arguments, &mut index, &mut options.common)? {
            continue;
        }
        match option.as_ref() {
            "-v" | "--verbose" => options.verbose = options.verbose.saturating_add(1),
            _ if option.starts_with('-')
                && option.len() > 2
                && option[1..].chars().all(|character| character == 'v') =>
            {
                options.verbose = options.verbose.saturating_add((option.len() - 1) as u8);
            }
            _ => return Err(format!("unsupported info argument: {option}")),
        }
        index += 1;
    }
    validate_common(&options.common)?;
    Ok(Action::Info(options))
}

fn parse_list(arguments: &[OsString], mut index: usize) -> Result<Action, String> {
    let mut options = ListOptions::default();
    while index < arguments.len() {
        let option = arguments[index].to_string_lossy();
        if is_help(&arguments[index]) {
            return Ok(Action::Help);
        }
        if parse_common(arguments, &mut index, &mut options.common)? {
            continue;
        }
        match option.as_ref() {
            "--to" => options.to = Some(take_string(arguments, &mut index, "--to")?),
            _ => return Err(format!("unsupported list argument: {option}")),
        }
        index += 1;
    }
    validate_common(&options.common)?;
    Ok(Action::List(options))
}

fn parse_action(arguments: &[OsString]) -> Result<Action, String> {
    let mut command_index = 0;
    while arguments
        .get(command_index)
        .is_some_and(|argument| argument == "--no-config")
    {
        command_index += 1;
    }
    let Some(first) = arguments.get(command_index) else {
        return parse_extract(arguments, 0);
    };
    let command = first.to_string_lossy().to_ascii_lowercase();
    match command.as_str() {
        "extract" | "e" | "x" => parse_extract(arguments, command_index + 1),
        "info" | "i" => parse_info(arguments, command_index + 1),
        "list" | "l" => parse_list(arguments, command_index + 1),
        "help" | "--help" | "-h" => Ok(Action::Help),
        "--version" => Ok(Action::Version),
        _ if command.starts_with('-') => parse_extract(arguments, 0),
        _ => Err(format!(
            "unsupported command `{command}`; only extract, info, and list are available"
        )),
    }
}

fn normalize_secret(
    mut value: Zeroizing<String>,
) -> Result<Zeroizing<String>, Box<dyn std::error::Error>> {
    while value.ends_with(['\n', '\r']) {
        value.pop();
    }
    if value.is_empty() {
        return Err("password must not be empty".into());
    }
    Ok(value)
}

fn prompt_secret(prompt: &str) -> Result<Zeroizing<String>, Box<dyn std::error::Error>> {
    if !io::stdin().is_terminal() {
        return Err("password entry requires an interactive terminal".into());
    }
    normalize_secret(Zeroizing::new(rpassword::prompt_password(prompt)?))
}

fn read_secret_stdin() -> Result<Zeroizing<String>, Box<dyn std::error::Error>> {
    if io::stdin().is_terminal() {
        return Err("password from standard input requires redirected input".into());
    }
    let mut value = Zeroizing::new(String::new());
    io::stdin().read_line(&mut value)?;
    normalize_secret(value)
}

fn password_set(options: &CommonOptions) -> Result<PasswordSet, Box<dyn std::error::Error>> {
    validate_common(options).map_err(|error| -> Box<dyn std::error::Error> { error.into() })?;
    let default = if options.password_stdin {
        Some(read_secret_stdin()?)
    } else if options.password {
        Some(prompt_secret("Default archive password: ")?)
    } else {
        None
    };
    let mut passwords = PasswordSet::new(default.as_ref().map(|value| value.as_bytes().to_vec()));
    for id in &options.password_for {
        let commit_id = parse_commit_id(id)?;
        let password = prompt_secret(&format!("Password for commit {id}: "))?;
        passwords.insert_for_commit(commit_id, password.as_bytes().to_vec());
    }
    Ok(passwords)
}

fn read_answer(prompt: &str) -> io::Result<String> {
    eprint!("{prompt}");
    io::stderr().flush()?;
    let mut answer = String::new();
    io::stdin().read_line(&mut answer)?;
    Ok(answer)
}

struct ConsoleProgress;

impl Progress for ConsoleProgress {
    fn message(&self, _message: &str) {}
    fn advance(&self, _amount: u64) {}

    fn is_interactive(&self) -> bool {
        io::stdin().is_terminal()
    }

    fn confirm_overwrite(
        &self,
        prompt: &str,
    ) -> Result<zarlib::operations::OverwriteDecision, Box<dyn std::error::Error>> {
        let answer = read_answer(prompt)?;
        Ok(match answer.trim().to_ascii_lowercase().as_str() {
            "y" | "yes" => zarlib::operations::OverwriteDecision::Yes,
            "a" | "always" => zarlib::operations::OverwriteDecision::Always,
            "never" => zarlib::operations::OverwriteDecision::Never,
            _ => zarlib::operations::OverwriteDecision::No,
        })
    }

    fn confirm(&self, prompt: &str) -> Result<bool, Box<dyn std::error::Error>> {
        let answer = read_answer(prompt)?;
        Ok(matches!(
            answer.trim().to_ascii_lowercase().as_str(),
            "y" | "yes"
        ))
    }
}

fn display_size(size: u64) -> String {
    const UNITS: [&str; 5] = ["B", "KiB", "MiB", "GiB", "TiB"];
    let mut value = size as f64;
    let mut unit = 0;
    while value >= 1024.0 && unit < UNITS.len() - 1 {
        value /= 1024.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{size} B")
    } else {
        format!("{value:.2} {}", UNITS[unit])
    }
}

fn format_commit_summary(commit: &zarlib::operations::CommitInfo) -> String {
    let scope = match (commit.header_encrypted, commit.data_encrypted) {
        (false, false) => "none",
        (false, true) => "data",
        (true, false) => "header",
        (true, true) => "header-and-data",
    };
    let algorithm = commit
        .encryption_algorithm
        .map_or("none", |algorithm| match algorithm {
            ContentAead::Aes256Gcm => "aes-256-gcm",
            ContentAead::ChaCha20Poly1305 => "chacha20-poly1305",
        });
    format!(
        "commit {:08x} size={} header={} data={} uncompressed={} ratio={} encryption={} algorithm={}",
        u32::from_le_bytes(commit.id),
        display_size(commit.size),
        display_size(u64::from(commit.header_size)),
        display_size(commit.data_size),
        commit
            .uncompressed_size
            .map(display_size)
            .unwrap_or_else(|| "unavailable (encrypted header)".to_owned()),
        commit
            .ratio_percent
            .map(|ratio| format!("{ratio:.2}%"))
            .unwrap_or_else(|| "n/a".to_owned()),
        scope,
        algorithm,
    )
}

fn archive_name(path: &Path) -> Result<&str, Box<dyn std::error::Error>> {
    path.to_str()
        .ok_or_else(|| "archive path must be valid UTF-8".into())
}

fn run_info(archive: &Path, options: &InfoOptions) -> Result<(), Box<dyn std::error::Error>> {
    let passwords = password_set(&options.common)?;
    let commits = zarlib::operations::info_archive_with_passwords(
        archive_name(archive)?,
        options.verbose > 0,
        &passwords,
    )?;
    for commit in &commits {
        println!("{}", format_commit_summary(commit));
        if let Some(name) = &commit.name {
            println!("  name: {name}");
        }
        if let Some(description) = &commit.description {
            for (index, line) in description.lines().enumerate() {
                if index == 0 {
                    println!("  description: {line}");
                } else {
                    println!("               {line}");
                }
            }
        }
        println!(
            "  cross-commit references: {}",
            commit.cross_commit_references.as_ref().map_or_else(
                || "unavailable (encrypted header)".to_owned(),
                |references| references.len().to_string()
            )
        );
    }
    println!("{} commit(s)", commits.len());
    Ok(())
}

fn run_list(archive: &Path, options: &ListOptions) -> Result<(), Box<dyn std::error::Error>> {
    let passwords = password_set(&options.common)?;
    let toc = zarlib::operations::list_archive_with_passwords(
        archive_name(archive)?,
        options.to.as_deref(),
        &passwords,
    )?;
    for (path, entry) in toc.iter() {
        match entry {
            TocEntry::Directory => println!("{path}/"),
            TocEntry::File(file) => println!("{path}\t{} bytes", file.size),
            TocEntry::Symlink { target } => println!("{path} -> {target}"),
            TocEntry::WindowsReparsePoint { tag, .. } => {
                println!("{path} [Windows reparse point {tag:#010x}]");
            }
            TocEntry::NamedPipe => println!("{path} [named pipe]"),
            TocEntry::UnixSocket => println!("{path} [unix socket]"),
            TocEntry::Device { kind, major, minor } => {
                println!("{path} [{kind:?} device {major}:{minor}]");
            }
        }
    }
    Ok(())
}

fn run_extract(archive: &Path, options: &ExtractOptions) -> Result<(), Box<dyn std::error::Error>> {
    let passwords = password_set(&options.common)?;
    let progress = ConsoleProgress;
    let prepared = PreparedExtraction::new_complete_with_progress(
        archive_name(archive)?,
        options.to.as_deref(),
        &passwords,
        Some(&progress),
    )?;
    let settings = ExtractionOptions {
        dry_run: options.dry_run,
        to: options.to.as_deref(),
        collision_policy: options.collision,
        existing_policy: options.existing,
        restore_metadata: options.metadata,
        restore_symlinks: options.symlinks,
        allow_external_link_targets: options.allow_external_link_targets,
        restore_devices: options.devices,
        strip_top_level: options.strip_top_level,
    };
    let plan = prepared.extract_with_block_validation(
        &options.output,
        settings,
        Some(&progress),
        &FilterSet::default(),
        options.validate_on_read,
    )?;
    if options.dry_run {
        for directory in &plan.directories {
            println!("Would create {}", directory.display());
        }
        for (path, _, _) in &plan.files {
            println!("Would extract {}", path.display());
        }
    } else {
        println!("Extracted ZAR archive to {}", options.output.display());
    }
    Ok(())
}

fn main() -> ExitCode {
    let arguments = std::env::args_os().skip(1).collect::<Vec<_>>();
    let action = match parse_action(&arguments) {
        Ok(action) => action,
        Err(error) => {
            eprintln!("zarc-sfx: {error}\n\n{HELP}");
            return ExitCode::from(2);
        }
    };
    match action {
        Action::Help => {
            println!("{HELP}");
            return ExitCode::SUCCESS;
        }
        Action::Version => {
            println!("zarc-sfx {}", env!("CARGO_PKG_VERSION"));
            return ExitCode::SUCCESS;
        }
        _ => {}
    }

    let result: Result<(), Box<dyn std::error::Error>> = (|| {
        let executable = std::env::current_exe()?;
        if zarlib::operations::read_sfx_archive(&executable)?.is_none() {
            return Err("not a self-extracting ZAR archive".into());
        }
        let temporary = tempfile::tempdir()?;
        let archive = temporary.path().join("embedded.zar");
        zarlib::operations::materialize_sfx_archive(&executable, &archive)?;
        match action {
            Action::Extract(options) => run_extract(&archive, &options)?,
            Action::Info(options) => run_info(&archive, &options)?,
            Action::List(options) => run_list(&archive, &options)?,
            Action::Help | Action::Version => unreachable!("help was handled above"),
        }
        Ok(())
    })();
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("zarc-sfx: {error}");
            ExitCode::from(4)
        }
    }
}
