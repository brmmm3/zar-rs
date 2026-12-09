fn main() {
    let mut build = cxx_build::bridge("src/lib.rs");
    if std::env::var_os("ZAR_CXX_GCOV").as_deref() == Some(std::ffi::OsStr::new("1")) {
        build.flag("--coverage").flag("-fprofile-update=atomic");
    }
    build
        .file("src/stream.cpp")
        .file("src/controls.cpp")
        .include("include")
        .include("../czarlib/include")
        .flag_if_supported("-std=c++14")
        .warnings(true)
        .compile("cxxzarlib");

    println!("cargo:rerun-if-env-changed=ZAR_CXX_GCOV");
    println!("cargo:rerun-if-changed=src/lib.rs");
    println!("cargo:rerun-if-changed=src/stream.cpp");
    println!("cargo:rerun-if-changed=src/controls.cpp");
    println!("cargo:rerun-if-changed=src/controls_internal.hpp");
    println!("cargo:rerun-if-changed=include/cxxzarlib/stream.hpp");
    println!("cargo:rerun-if-changed=include/cxxzarlib/controls.hpp");
    println!("cargo:rerun-if-changed=../czarlib/include/czarlib.h");
}
