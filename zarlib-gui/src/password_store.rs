#[cfg(test)]
use std::cell::RefCell;

const SERVICE: &str = "zarg";
const USERNAME: &str = "default-archive-password";

fn entry() -> keyring::Result<keyring::Entry> {
    keyring::Entry::new(SERVICE, USERNAME)
}

trait PasswordBackend {
    fn get_password(&self) -> keyring::Result<String>;
    fn set_password(&self, password: &str) -> keyring::Result<()>;
    fn delete_credential(&self) -> keyring::Result<()>;
}

#[cfg(not(test))]
struct KeyringBackend;

#[cfg(not(test))]
impl PasswordBackend for KeyringBackend {
    fn get_password(&self) -> keyring::Result<String> {
        entry()?.get_password()
    }

    fn set_password(&self, password: &str) -> keyring::Result<()> {
        entry()?.set_password(password)
    }

    fn delete_credential(&self) -> keyring::Result<()> {
        entry()?.delete_credential()
    }
}

#[cfg(test)]
thread_local! {
    static TEST_BACKEND: RefCell<Option<Box<dyn PasswordBackend>>> = const { RefCell::new(None) };
}

fn with_backend<T>(action: impl FnOnce(&dyn PasswordBackend) -> T) -> T {
    #[cfg(test)]
    {
        TEST_BACKEND.with(|backend| {
            let backend = backend.borrow();
            action(
                backend
                    .as_deref()
                    .expect("tests must install an in-memory password backend"),
            )
        })
    }
    #[cfg(not(test))]
    {
        action(&KeyringBackend)
    }
}

pub(crate) fn load_default_password() -> keyring::Result<Option<String>> {
    with_backend(|backend| load_password(|| backend.get_password()))
}

fn load_password(
    get_password: impl FnOnce() -> keyring::Result<String>,
) -> keyring::Result<Option<String>> {
    match get_password() {
        Ok(password) => Ok(Some(password)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(error) => Err(error),
    }
}

pub(crate) fn save_default_password(password: &str) -> keyring::Result<()> {
    with_backend(|backend| save_password(password, |password| backend.set_password(password)))
}

fn save_password(
    password: &str,
    set_password: impl FnOnce(&str) -> keyring::Result<()>,
) -> keyring::Result<()> {
    set_password(password)
}

pub(crate) fn remove_default_password() -> keyring::Result<()> {
    with_backend(|backend| remove_password(|| backend.delete_credential()))
}

fn remove_password(delete_credential: impl FnOnce() -> keyring::Result<()>) -> keyring::Result<()> {
    match delete_credential() {
        Err(keyring::Error::NoEntry) => Ok(()),
        result => result,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct MemoryBackend(RefCell<Option<String>>);

    impl PasswordBackend for MemoryBackend {
        fn get_password(&self) -> keyring::Result<String> {
            self.0.borrow().clone().ok_or(keyring::Error::NoEntry)
        }

        fn set_password(&self, password: &str) -> keyring::Result<()> {
            *self.0.borrow_mut() = Some(password.to_owned());
            Ok(())
        }

        fn delete_credential(&self) -> keyring::Result<()> {
            self.0
                .borrow_mut()
                .take()
                .map_or(Err(keyring::Error::NoEntry), |_| Ok(()))
        }
    }

    fn with_memory_backend<T>(action: impl FnOnce() -> T) -> T {
        let previous =
            TEST_BACKEND.with(|backend| backend.replace(Some(Box::new(MemoryBackend::default()))));
        let result = action();
        TEST_BACKEND.with(|backend| {
            backend.replace(previous);
        });
        result
    }

    #[test]
    fn default_password_operations_use_the_configured_backend() {
        let result = with_memory_backend(|| {
            let initially_missing = load_default_password()?;
            save_default_password("remembered")?;
            let stored = load_default_password()?;
            remove_default_password()?;
            let removed = load_default_password()?;
            Ok::<_, keyring::Error>((initially_missing, stored, removed))
        });
        assert_eq!(result.unwrap(), (None, Some("remembered".into()), None));
    }

    #[test]
    fn platform_keyring_entry_is_constructed_without_accessing_credentials() {
        assert!(entry().is_ok());
    }

    #[test]
    fn loading_distinguishes_password_absence_from_backend_errors() {
        let backend_error = || keyring::Error::Invalid("test".to_owned(), "backend".to_owned());
        assert_eq!(
            load_password(|| Ok("remembered".to_owned())).unwrap(),
            Some("remembered".to_owned())
        );
        assert_eq!(
            load_password(|| Err(keyring::Error::NoEntry)).unwrap(),
            None
        );
        assert!(matches!(
            load_password(|| Err(backend_error())),
            Err(keyring::Error::Invalid(_, _))
        ));
    }

    #[test]
    fn saving_passes_the_password_to_the_backend() {
        let mut stored = None;
        save_password("secret", |password| {
            stored = Some(password.to_owned());
            Ok(())
        })
        .unwrap();
        assert_eq!(stored.as_deref(), Some("secret"));
        assert!(
            save_password("secret", |_| {
                Err(keyring::Error::Invalid(
                    "test".to_owned(),
                    "backend".to_owned(),
                ))
            })
            .is_err()
        );
    }

    #[test]
    fn removing_an_absent_password_is_idempotent() {
        assert!(remove_password(|| Ok(())).is_ok());
        assert!(remove_password(|| Err(keyring::Error::NoEntry)).is_ok());
        assert!(matches!(
            remove_password(|| {
                Err(keyring::Error::Invalid(
                    "test".to_owned(),
                    "backend".to_owned(),
                ))
            }),
            Err(keyring::Error::Invalid(_, _))
        ));
    }
}
