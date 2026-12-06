//! A probe that runs in the place of the image decoder, for the sandbox test
//! of `tests/test_image_decoder.py` only. The image holds no probe.
//!
//! It is a static binary like the decoder. It makes each reach of the table
//! of the decoder, and writes one JSON object: the errno of each refusal, or
//! `0` for a reach that worked, and the soft limit of its address space in
//! bytes. Its arguments are the path of `secret.key`,
//! the path of a Unix socket and a TCP port on loopback.

use std::ffi::CString;
use std::io::Error;
use std::net::TcpStream;
use std::os::unix::net::UnixStream;
use std::process::Command;

const SYS_OPEN: i64 = 2;
const SYS_CREAT: i64 = 85;
const SYS_OPENAT: i64 = 257;
const SYS_OPENAT2: i64 = 437;
const SYS_TRUNCATE: i64 = 76;
const SYS_UNLINK: i64 = 87;
const SYS_GETRLIMIT: i64 = 97;
const SYS_MAP_SHADOW_STACK: i64 = 453;
const RLIMIT_AS: i64 = 9;
const AT_FDCWD: i64 = -100;

unsafe extern "C" {
    fn syscall(number: i64, ...) -> i64;
}

/// The errno of a system call that gave `result`, or 0.
fn errno_of(result: i64) -> i32 {
    if result < 0 {
        Error::last_os_error().raw_os_error().unwrap_or(-1)
    } else {
        0
    }
}

fn errno_of_io<T>(result: std::io::Result<T>) -> i32 {
    match result {
        Ok(_) => 0,
        Err(error) => error.raw_os_error().unwrap_or(-1),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let secret = CString::new(args[1].as_str()).expect("a path with no NUL");
    let created = CString::new(format!("{}.new", args[1])).expect("a path with no NUL");
    // struct open_how: flags, mode, resolve.
    let how = [0u64; 3];
    let reaches = [
        ("open", errno_of(unsafe { syscall(SYS_OPEN, secret.as_ptr(), 0i64) })),
        (
            "openat",
            errno_of(unsafe { syscall(SYS_OPENAT, AT_FDCWD, secret.as_ptr(), 0i64) }),
        ),
        (
            "openat2",
            errno_of(unsafe {
                syscall(SYS_OPENAT2, AT_FDCWD, secret.as_ptr(), how.as_ptr(), 24i64)
            }),
        ),
        ("creat", errno_of(unsafe { syscall(SYS_CREAT, created.as_ptr(), 0o600i64) })),
        ("read the file", errno_of_io(std::fs::read(&args[1]))),
        ("truncate", errno_of(unsafe { syscall(SYS_TRUNCATE, secret.as_ptr(), 0i64) })),
        ("unlink", errno_of(unsafe { syscall(SYS_UNLINK, secret.as_ptr()) })),
        ("rename", errno_of_io(std::fs::rename(&args[1], format!("{}.moved", args[1])))),
        ("connect a Unix socket", errno_of_io(UnixStream::connect(&args[2]))),
        (
            "connect on loopback",
            errno_of_io(TcpStream::connect(("127.0.0.1", args[3].parse::<u16>().unwrap_or(1)))),
        ),
        ("start a process", errno_of_io(Command::new("/bin/true").status())),
        (
            "a call newer than fchmodat2",
            errno_of(unsafe { syscall(SYS_MAP_SHADOW_STACK, 0i64, 0i64, 0i64) }),
        ),
    ];
    let mut limit = [0u64; 2];
    unsafe { syscall(SYS_GETRLIMIT, RLIMIT_AS, limit.as_mut_ptr()) };
    let mut fields: Vec<String> = reaches
        .iter()
        .map(|(name, code)| format!("\"{name}\":{code}"))
        .collect();
    fields.push(format!("\"memory limit\":{}", limit[0]));
    println!("{{{}}}", fields.join(","));
}
