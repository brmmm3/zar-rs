$Env:RUSTFLAGS="-C target-cpu=x86-64-v3"
cargo build --release --bin zarc
cargo build --release --bin zarg
