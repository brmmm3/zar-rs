# Step-by-step: zarlib streaming API

This guide builds a one-way transfer of a ZAR archive over TCP, adding one
transport feature at a time: plaintext, verified TLS, username/password
authentication, and automatic recovery. The snippets focus on the transport;
the application must define its own request protocol, authorization rules,
and archive publication policy.

Add `zarlib` as a dependency. The examples below run on non-WASI targets, where
`zarlib::tls` and `zarlib::auth` are available.

## 1. Start with an unencrypted connection

`CompressedStream` compresses and checksums blocks in both directions. It does
not encrypt or authenticate them. Use it only on a trusted network. Here the
sender streams a previously-created archive; half-closing the TCP write side
marks the end of the stream.

Sender:

```rust,no_run
use std::{
    fs::File,
    io::{self, Write},
    net::{Shutdown, TcpStream},
    time::Duration,
};
use zarlib::operations::CompressedStream;

let socket = TcpStream::connect("127.0.0.1:7878")?;
socket.set_write_timeout(Some(Duration::from_secs(30)))?;
let mut stream = CompressedStream::new(socket);
io::copy(&mut File::open("backup.zar")?, &mut stream)?;
let socket = stream.finish()?; // flush the final partial block
socket.shutdown(Shutdown::Write)?; // signal end-of-stream
# Ok::<(), Box<dyn std::error::Error>>(())
```

Receiver:

```rust,no_run
use std::{
    fs::OpenOptions,
    io,
    net::TcpListener,
    time::Duration,
};
use zarlib::operations::CompressedStream;

let listener = TcpListener::bind("127.0.0.1:7878")?;
let (socket, _) = listener.accept()?;
socket.set_read_timeout(Some(Duration::from_secs(30)))?;
let mut stream = CompressedStream::new(socket);
let mut staged = OpenOptions::new()
    .write(true)
    .create_new(true)
    .open("backup.zar.partial")?;
io::copy(&mut stream, &mut staged)?;
staged.sync_all()?;
# Ok::<(), Box<dyn std::error::Error>>(())
```

Treat a truncated or invalid stream as a failed transfer and discard the staged
file. Validate the received archive before publishing it. Do not write directly
over an existing archive: an I/O or integrity error can leave partial output.
`CompressedStream` is a transport wrapper, not an archive reader.

To create an archive directly from readers instead of an existing `.zar`, use
the seekable archive-creation API:

```rust,no_run
use std::{fs::{File, OpenOptions}, io::{Read, Write}};
use zarlib::operations::{EncodingOptions, StreamInput, create_archive_from_readers};

let mut source = File::open("report.txt")?;
let mut inputs = [StreamInput { path: "report.txt", reader: &mut source }];
let mut archive = OpenOptions::new()
    .read(true).write(true).create_new(true).open("backup.zar")?;
create_archive_from_readers(&mut archive, &mut inputs, EncodingOptions::default(), None)?;
archive.flush()?;
# Ok::<(), Box<dyn std::error::Error>>(())
```

The archive destination must be empty and seekable. This API reads in bounded
blocks but does not deduplicate input files or preserve filesystem metadata.

## 2. Add verified TLS

Replace the raw TCP socket with a `zarlib::tls::Connection`; keep
`CompressedStream` around it. The client trusts only certificates in the
provided PEM CA file and verifies the expected DNS name or IP. Do not disable
certificate or name verification.

Client connection:

```rust,no_run
use std::{net::TcpStream, path::Path, time::Duration};
use zarlib::tls;

let config = tls::client_config(Path::new("trusted-ca.pem"))?;
let socket = TcpStream::connect("archive.example:7878")?;
socket.set_read_timeout(Some(Duration::from_secs(30)))?;
socket.set_write_timeout(Some(Duration::from_secs(30)))?;
let connection = tls::client(socket, config, "archive.example")?;
// Use CompressedStream::new(connection) as in step 1.
# Ok::<(), Box<dyn std::error::Error>>(())
```

Server connection:

```rust,no_run
use std::{net::TcpListener, path::Path, time::Duration};
use zarlib::tls;

let config = tls::server_config(Path::new("server-chain.pem"), Path::new("server-key.pem"))?;
let listener = TcpListener::bind("0.0.0.0:7878")?;
let (socket, _) = listener.accept()?;
socket.set_read_timeout(Some(Duration::from_secs(30)))?;
socket.set_write_timeout(Some(Duration::from_secs(30)))?;
let connection = tls::server(socket, config.clone())?;
// The TLS handshake happens on the first read or write.
// Use CompressedStream::new(connection) as in step 1.
# Ok::<(), Box<dyn std::error::Error>>(())
```

Set socket timeouts before wrapping it. TLS protects the connection and
authenticates the server; it does not authenticate clients by itself. TLS is
separate from optional encryption of archive contents.

## 3. Add username/password authentication

The zarlib authentication handshake requires a verified TLS connection.
Generate an Argon2id password record once, and protect the resulting user
database and password file:

```sh
cargo run --release -p zarlib --example streaming_user -- \
  alice password-file > users.txt
```

On the client, authenticate after the TLS handshake and before wrapping the
connection in `CompressedStream`:

```rust,no_run
use std::path::Path;
use zarlib::{auth, tls};

let password = auth::read_password(Path::new("password-file"))?;
let mut connection = tls::client(socket, client_config, "archive.example")?;
auth::authenticate_client(&mut connection, "alice", &password)?;
let stream = zarlib::operations::CompressedStream::new(connection);
```

On the server, load the database once and share one limiter across connection
handlers. Authenticate each TLS connection before reading application data:

```rust,no_run
use std::{fs::File, io::BufReader, time::Duration};
use zarlib::{auth::{AttemptLimiter, Users, authenticate_server}, tls};

let users = Users::from_reader(BufReader::new(File::open("users.txt")?))?;
let limiter = AttemptLimiter::default();
let mut connection = tls::server(socket, server_config.clone())?;
let username = authenticate_server(&mut connection, &users, &limiter)?;
// Apply your application's authorization policy to `username` here.
let stream = zarlib::operations::CompressedStream::new(connection);
# Ok::<(), Box<dyn std::error::Error>>(())
```

The default limiter allows five attempts per user per 60-second fixed window,
including successful logins. Its state is in-memory and local to one process.
Authentication does not implement authorization: the application must decide
what each authenticated user may read or write. Never send these credentials
over plaintext TCP or log them.

## 4. Add automatic recovery

For transfers that should reconnect after transient network failures, use
`send_recoverable_stream` and `receive_recoverable_stream`. They implement a
separate `ZARREC01` protocol: **do not wrap these calls in `CompressedStream`**.
The connector closure is called for the initial connection and each reconnect,
so it must restore timeouts, TLS verification, and authentication every time.

Client sender (TLS and login are repeated by the connector):

```rust,no_run
use std::{
    fs::File,
    io,
    net::{SocketAddr, TcpStream},
    path::Path,
    time::Duration,
};
use zarlib::{auth, operations::{send_recoverable_stream, StreamRecoveryOptions}, tls};

let address: SocketAddr = "archive.example:7878".parse()?;
let config = tls::client_config(Path::new("trusted-ca.pem"))?;
let password = auth::read_password(Path::new("password-file"))?;
let timeout = Duration::from_secs(30);
send_recoverable_stream(
    &mut File::open("backup.zar")?,
    StreamRecoveryOptions::default(),
    || {
        let socket = TcpStream::connect_timeout(&address, timeout)?;
        socket.set_read_timeout(Some(timeout))?;
        socket.set_write_timeout(Some(timeout))?;
        let mut connection = tls::client(socket, config.clone(), "archive.example")
            .map_err(|error| io::Error::other(error.to_string()))?;
        auth::authenticate_client(&mut connection, "alice", &password)
            .map_err(|error| io::Error::other(error.to_string()))?;
        Ok(connection)
    },
)?;
# Ok::<(), Box<dyn std::error::Error>>(())
```

The receiver uses the corresponding API and accepts/authenticates a fresh
connection each time:

```rust,no_run
use std::{
    fs::{File, OpenOptions},
    io,
    net::TcpListener,
    path::Path,
    time::Duration,
};
use zarlib::{
    auth::{AttemptLimiter, Users, authenticate_server},
    operations::{receive_recoverable_stream, StreamRecoveryOptions},
    tls,
};

let config = tls::server_config(Path::new("server-chain.pem"), Path::new("server-key.pem"))?;
let users = Users::from_reader(File::open("users.txt")?)?;
let limiter = AttemptLimiter::default();
let listener = TcpListener::bind("0.0.0.0:7878")?;
let timeout = Duration::from_secs(30);
let mut staged = OpenOptions::new()
    .write(true)
    .create_new(true)
    .open("backup.zar.partial")?;
receive_recoverable_stream(&mut staged, StreamRecoveryOptions::default(), || {
    let (socket, _) = listener.accept()?;
    socket.set_read_timeout(Some(timeout))?;
    socket.set_write_timeout(Some(timeout))?;
    let mut connection = tls::server(socket, config.clone())
        .map_err(|error| io::Error::other(error.to_string()))?;
    authenticate_server(&mut connection, &users, &limiter)
        .map_err(|error| io::Error::other(error.to_string()))?;
    Ok(connection)
})?;
staged.sync_all()?;
# Ok::<(), Box<dyn std::error::Error>>(())
```

`StreamRecoveryOptions::default()` permits three reconnects, delayed by 100 ms;
set `max_reconnects` to zero to disable retries. Only transient connection
errors are retried. Protocol, authentication, source, and destination errors
are returned. Keep the source unchanged for the duration of a send. Recovery
state is in memory only and does not survive process restarts. A lost final
acknowledgement can leave the sender uncertain whether the receiver completed;
do not treat a sender error as proof the receiver wrote nothing. Stage output,
validate it, and publish it only after the receiver reports success.

## Choosing the API

- Use `CompressedStream` for a simple compressed, checksummed stream when the
  application owns connection setup and retry behavior.
- Add `zarlib::tls` to protect the connection and verify the server.
- Add `zarlib::auth` after TLS when the server also needs username/password
  authentication; enforce authorization in the application.
- Use the recoverable APIs instead of `CompressedStream` when an in-process
  transfer needs automatic block acknowledgement and retransmission.

For the CLI examples, wire formats, limitations, and language bindings, see
[Streaming support](./streaming.md).
