//! A probe that runs in the place of the image decoder, for the sandbox test
//! of `tests/test_image_decoder.py` only. The image holds no probe.
//!
//! It is a static binary like the decoder, and it puts on the second filter
//! of the decoder as its first step. It makes each reach that the
//! filter of the decoder refuses, and two memory maps, one inside and one
//! outside the limit of the address space. It writes one JSON object: the
//! errno of each reach, or `0` for a reach that worked. Its arguments are the
//! path of `secret.key`, the path of a Unix socket, a TCP port on loopback
//! and the process ID of its parent.

#[path = "../lockdown.rs"]
mod lockdown;

use std::ffi::CString;
use std::io::Error;
use std::net::TcpStream;
use std::os::unix::net::UnixStream;
use std::process::Command;
use std::ptr::null;

const SYS_OPEN: i64 = 2;
const SYS_MMAP: i64 = 9;
const SYS_EXECVE: i64 = 59;
const SYS_TRUNCATE: i64 = 76;
const SYS_CREAT: i64 = 85;
const SYS_UNLINK: i64 = 87;
const SYS_SETPRIORITY: i64 = 141;
const SYS_SCHED_SETAFFINITY: i64 = 203;
const SYS_OPENAT: i64 = 257;
const SYS_NEWFSTATAT: i64 = 262;
const SYS_PRLIMIT64: i64 = 302;
const SYS_MEMFD_CREATE: i64 = 319;
const SYS_BPF: i64 = 321;
const SYS_SECCOMP: i64 = lockdown::SYS_SECCOMP;
const SYS_EXECVEAT: i64 = lockdown::SYS_EXECVEAT as i64;
const SYS_OPENAT2: i64 = 437;
const SYS_MAP_SHADOW_STACK: i64 = 453;
const AT_FDCWD: i64 = -100;
const AT_EMPTY_PATH: i64 = 0x1000;
const RLIMIT_AS: i64 = 9;
const PROT_READ_WRITE: i64 = 3;
const MAP_PRIVATE_ANONYMOUS: i64 = 0x22;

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

/// The errno of an anonymous memory map of `bytes`, or 0.
fn map(bytes: i64) -> i32 {
    errno_of(unsafe {
        syscall(
            SYS_MMAP,
            0i64,
            bytes,
            PROT_READ_WRITE,
            MAP_PRIVATE_ANONYMOUS,
            -1i64,
            0i64,
        )
    })
}

fn main() {
    lockdown::refuse_exec().expect("the second filter of the decoder");
    let args: Vec<String> = std::env::args().collect();
    let secret = CString::new(args[1].as_str()).expect("a path with no NUL");
    let created = CString::new(format!("{}.new", args[1])).expect("a path with no NUL");
    let parent: i64 = args[4].parse().expect("the process ID of the parent");
    let program = CString::new("/bin/true").expect("a path with no NUL");
    let empty = CString::new("").expect("no NUL");
    let argv = [program.as_ptr(), null()];
    let envp = [null::<i8>()];
    // struct open_how: flags, mode, resolve.
    let how = [0u64; 3];
    let mut status = [0u8; 256];
    let mut limit = [0u64; 2];
    let mask = [u64::MAX; 1];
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
        (
            "stat the file",
            errno_of(unsafe {
                syscall(SYS_NEWFSTATAT, AT_FDCWD, secret.as_ptr(), status.as_mut_ptr(), 0i64)
            }),
        ),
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
            "execve",
            errno_of(unsafe {
                syscall(SYS_EXECVE, program.as_ptr(), argv.as_ptr(), envp.as_ptr())
            }),
        ),
        (
            "execveat of stdin",
            errno_of(unsafe {
                syscall(
                    SYS_EXECVEAT,
                    0i64,
                    empty.as_ptr(),
                    argv.as_ptr(),
                    envp.as_ptr(),
                    AT_EMPTY_PATH,
                )
            }),
        ),
        (
            // The launcher's descriptor of the probe has a small number that
            // the probe does not know, so the probe tries each number up to
            // 63. An absolute path ignores the descriptor.
            "execveat of an absolute path",
            (0..64i64)
                .map(|descriptor| {
                    errno_of(unsafe {
                        syscall(
                            SYS_EXECVEAT,
                            descriptor,
                            program.as_ptr(),
                            argv.as_ptr(),
                            envp.as_ptr(),
                            0i64,
                        )
                    })
                })
                .find(|code| *code != 1)
                .unwrap_or(1),
        ),
        (
            "a seccomp call with a flag",
            errno_of(unsafe { syscall(SYS_SECCOMP, 1i64, 8i64, null::<u8>()) }),
        ),
        (
            "read the limits of the parent",
            errno_of(unsafe {
                syscall(SYS_PRLIMIT64, parent, RLIMIT_AS, null::<u64>(), limit.as_mut_ptr())
            }),
        ),
        (
            "set the CPUs of itself",
            errno_of(unsafe { syscall(SYS_SCHED_SETAFFINITY, 0i64, 8i64, mask.as_ptr()) }),
        ),
        (
            "set the priority of itself",
            errno_of(unsafe { syscall(SYS_SETPRIORITY, 0i64, 0i64, 0i64) }),
        ),
        (
            "make a memory file",
            errno_of(unsafe { syscall(SYS_MEMFD_CREATE, empty.as_ptr(), 0i64) }),
        ),
        ("bpf", errno_of(unsafe { syscall(SYS_BPF, 0i64, null::<u8>(), 0i64) })),
        (
            "a call newer than fchmodat2",
            errno_of(unsafe { syscall(SYS_MAP_SHADOW_STACK, 0i64, 0i64, 0i64) }),
        ),
        ("map 64 MiB", map(64 << 20)),
        ("map 600 MiB", map(600 << 20)),
    ];
    let fields: Vec<String> = reaches
        .iter()
        .map(|(name, code)| format!("\"{name}\":{code}"))
        .collect();
    println!("{{{}}}", fields.join(","));
}
