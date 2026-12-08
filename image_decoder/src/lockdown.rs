//! The second filter of the decoder and of its probe.
//!
//! The launcher's filter lets through the one `execveat` that runs the
//! decoder: the call whose directory descriptor is the launcher's descriptor
//! of the decoder. A filter reads no path, and the kernel ignores the
//! descriptor of an absolute path, so that rule also lets through an
//! `execveat` of an absolute path. So each binary puts on a second filter
//! that refuses each `execveat`, as its first step, before it reads its
//! input. A second filter can only add limits, and the launcher's filter
//! lets through only this form of the `seccomp` call.

/// The number of the `seccomp` system call.
pub const SYS_SECCOMP: i64 = 317;
/// The number of the `execveat` system call.
pub const SYS_EXECVEAT: u32 = 322;
const SECCOMP_SET_MODE_FILTER: i64 = 1;
const LOAD_NUMBER: u16 = 0x20;
const JUMP_EQUAL: u16 = 0x15;
const RETURN: u16 = 0x06;
const ERRNO_EPERM: u32 = 0x0005_0001;
const ALLOW: u32 = 0x7fff_0000;

#[repr(C)]
struct Instruction {
    code: u16,
    jump_true: u8,
    jump_false: u8,
    k: u32,
}

#[repr(C)]
struct Program {
    len: u16,
    filter: *const Instruction,
}

unsafe extern "C" {
    fn syscall(number: i64, ...) -> i64;
}

/// Put on the filter that refuses each `execveat` with `EPERM`.
pub fn refuse_exec() -> Result<(), std::io::Error> {
    let instructions = [
        Instruction {
            code: LOAD_NUMBER,
            jump_true: 0,
            jump_false: 0,
            k: 0,
        },
        Instruction {
            code: JUMP_EQUAL,
            jump_true: 0,
            jump_false: 1,
            k: SYS_EXECVEAT,
        },
        Instruction {
            code: RETURN,
            jump_true: 0,
            jump_false: 0,
            k: ERRNO_EPERM,
        },
        Instruction {
            code: RETURN,
            jump_true: 0,
            jump_false: 0,
            k: ALLOW,
        },
    ];
    let program = Program {
        len: instructions.len() as u16,
        filter: instructions.as_ptr(),
    };
    let result = unsafe {
        syscall(
            SYS_SECCOMP,
            SECCOMP_SET_MODE_FILTER,
            0i64,
            &program as *const Program,
        )
    };
    if result == 0 {
        Ok(())
    } else {
        Err(std::io::Error::last_os_error())
    }
}
