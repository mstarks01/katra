# 165. The diagram reader runs under a seccomp filter and the Node permission model

- **Status**: accepted
- **Date**: 2026-12-06
- **Effort**: [#2584](https://github.com/mstarks01/katra/issues/2584), item 1 of
  [#2549](https://github.com/mstarks01/katra/issues/2549);
  [#2614](https://github.com/mstarks01/katra/issues/2614) for the output limit
  and the calls that act on another process;
  [#2599](https://github.com/mstarks01/katra/issues/2599) for Landlock
- **Relates to**: [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md),
  whose reader this limits;
  [ADR 0160](0160-the-diagram-reader-ships-as-one-bundle.md), whose bundle is
  the only directory that the reader reads

## Context

`katra.diagrams.read_diagram` runs Node on `diagram_reader/dist/read.mjs`.
Node, jsdom and Mermaid parse diagram text that an attacker can supply. The
reader runs under the user of the service. It gets only `PATH`, a memory
limit and a time limit.

A probe script ran in the place of the reader, from a Python parent that
starts Node as `read_diagram` does. The parent held a fake key in its start
environment and listened on loopback. With no sandbox, the probe did each of
these:

- It read a `secret.key` file of the service user, `/etc/passwd`, and
  `/proc/<parent>/environ`, which held the fake key.
- It wrote a file in `/tmp` and in its working directory.
- It started `/bin/sh`, a worker thread, a WASI instance and the inspector.
- It connected to the parent's loopback port and to `1.1.1.1:443`, sent UDP,
  and resolved a DNS name.
- It sent signal 0 to the parent.

The service keeps no key in its environment: each key, the secret key and the
database password are in files that a `_FILE` variable names. But each of
those files has the user of the service as its owner, so the reader can read
them. In Kubernetes, the reader can also read the token of the service account.

A read file can leave the reader in two ways: through the network, and through
its output. The output is a structure of labels, and the labels reach the
report that the attacker sees. So a sandbox must stop the file read itself. A
sandbox that stops only the network does not stop the leak.

The container runs with `read_only`, `cap_drop: [ALL]` and
`no-new-privileges`, under the default seccomp profile of Docker (PR #2582).
The Kubernetes `securityContext` of `docs/First-Run.md` sets
`allowPrivilegeEscalation: false` and drops each capability. With this
decision, it also sets `seccompProfile` to `RuntimeDefault`.

### The options, measured

The tests ran offline on 2026-12-05, on Linux 6.8 (an unprivileged LXC
container), with the official Node 22.12.0 binary and the
bundle of `main`. Docker is not available on the test machine. A small
launcher, `dockerish`, put on the parts of Docker's default seccomp profile
that decide whether a sandbox tool can start: `clone` with a namespace flag,
`clone3`, `unshare`, `setns`, `mount`, `umount2`, `pivot_root` and `chroot`
fail, and `no_new_privs` is set. Each row marks a fact as **tested** on this
machine or **read** in the documentation.

The time is the median wall time of one read over 48 reads: 24 diagrams (the
20 diagrams of `evals/diagrams/` and 4 `architecture-beta` diagrams of
`evals/experiments/QA-2026-11-01-01/architecture/`), two rounds. Each sandbox
gave the same output, byte for byte, as the reader with no sandbox.

| Option | Files | Network | Processes | Time per read | Under the Docker settings of #2581 | Kubernetes with the guide's `securityContext` |
|---|---|---|---|---|---|---|
| No sandbox (now) | each file of the user (tested) | all (tested) | starts any; signals the service (tested) | 417 ms | yes | yes |
| bubblewrap: new user, PID and network namespaces, `/usr`, Node and the bundle bound read-only | only the binds (tested) | none (tested) | starts a process inside the sandbox; cannot see the service (tested) | 426 ms (tested) | **no**: "No permissions to create a new namespace" (tested under `dockerish`; read: the Docker profile allows these calls only with `CAP_SYS_ADMIN`) | only with `seccompProfile: Unconfined` on a node that allows user namespaces (read); the Pod Security Standard "restricted" forbids `Unconfined` (read) |
| Node permission model: `--experimental-permission --allow-fs-read=<dist>/` | each file outside `dist/` refused at the JavaScript API (tested); native code can go around it (read: the Node documentation says it "does not protect against malicious code") | all (tested) | child processes, workers, addons, WASI and the inspector refused (tested); signals the service (tested) | 417 ms (tested) | yes (tested) | yes: no kernel feature (read) |
| seccomp launcher: no `socket`, `socketpair`, `fork`, `vfork`, `clone` without `CLONE_THREAD`, `io_uring`, `ptrace`, `process_vm_*`, namespace or mount call; `kill` only to itself | each file of the user (tested) | none: `socket` fails (tested) | none started; no signal to the service (tested) | 418 ms with a C launcher, 428 ms with a Python launcher (tested) | yes (tested under `dockerish`) | yes: needs only `no_new_privs` and the `seccomp` call, which `RuntimeDefault` and `Unconfined` allow (read) |
| **The permission model and the seccomp launcher** | as the permission model (tested) | none (tested) | none (tested) | 418 ms (C) or 428 ms (Python) (tested) | yes (tested) | yes (read) |
| Landlock in the launcher | the bundle, Node and the system files of `SYSTEM_READS`; a native read of `secret.key` gives `EACCES` (tested on the CI runner) | TCP connect and bind refused from Landlock ABI 4, Linux 6.7 (read) | as the seccomp launcher; from ABI 6, no signal out of the sandbox (read) | 384 ms against 382 ms with no rule set (tested on the CI runner) | yes: Docker 29.4.2 under its default profile gives ABI 8 in the container (tested on the CI runner); the default profile of Docker allows the three `landlock_*` calls (read) | yes where the node's kernel has Landlock: the `RuntimeDefault` profiles of containerd and of containers/common allow the three calls (read) |
| A separate container with no network and no volume | none of the service (read) | none with `network_mode: none` (read) | only its own (read) | not measured | yes, as its own service | a sidecar shares the pod's network, so it needs its own pod, a NetworkPolicy and a CNI that enforces it (read) |
| Its own user in the container | the files of that user | all | as now | — | **no**: a user change needs `CAP_SETUID` or a setuid helper, and `cap_drop: [ALL]` and `no-new-privileges` refuse both (read) | no (read) |

The Landlock row came from tests of 2026-12-20 on the GitHub Actions runner
`ubuntu-26.04` (image 20261207.648): Linux 7.0.0-1024-azure, with `landlock`
in `/sys/kernel/security/lsm`, gives Landlock ABI 8. The test machine of the
table, whose kernel gives `EOPNOTSUPP`, does not turn Landlock on, so the test
of a native read skips on it with the reason "the version query gives off:
Operation not supported", and the test passes on the runner. Node 22.23.5
stops at its start under a rule set that refuses `/etc/ssl/openssl.cnf`: its
OpenSSL ignores a missing file, but not `EACCES` (tested on the runner).

Two more facts came from the tests:

- **The environment of the service.** A child of the service could read
  `/proc/<service>/environ` (tested). After the service set
  `PR_SET_DUMPABLE` to 0, the same read failed with `EACCES` (tested). The
  call also stops a read of `/proc/<service>/mem` by a process of the same
  user (read).
- **Node 22.12.0.** That version knows only `--experimental-permission`, and
  it refuses `--permission` (tested). It writes an `ExperimentalWarning` to
  stderr on each read (tested). From Node 22.13.0 the flag is `--permission`
  (read); Node 22.22.1 refused each probe in the same way (tested). With the
  permission model, a missing `xhr-sync-worker.js` still gives exit code 3
  (tested). `dist/` holds no symbolic link, which the model follows (read).

## Decision

**`read_diagram` runs Node through a seccomp launcher, with the Node
permission model, and the service is not dumpable.**

- **The launcher** is a Python file that `read_diagram` runs as
  `python -I -S <launcher> node ...`. It sets `no_new_privs`, puts on the
  filter of the table, and then runs Node with `execve`. The filter refuses
  each network socket, each new process, `io_uring`, `ptrace`, the memory of
  another process, each namespace and mount call, and each call that acts on
  another process, a process group or a user. The signals include those that
  the kernel sends for a file, so the filter refuses each `fcntl` and `ioctl`
  command that sets the owner of a file's signals or the signal of an
  `O_ASYNC` file. `_REFUSED_COMMANDS` holds these commands, and also the
  `ioctl` commands `TIOCSPGRP` and `TIOCSTI` of a terminal and the `prctl`
  option `PR_SCHED_CORE`, which acts on the core scheduling of another
  process. It also holds the `ioctl` commands `FS_IOC_SETFLAGS`,
  `FS_IOC_FSSETXATTR`, `FS_IOC_SETVERSION`, `FS_IOC_ENABLE_VERITY` and
  `FS_IOC_SET_ENCRYPTION_POLICY`, which change a file or a folder.
- **The rule: each call that changes another process is limited to the
  reader** (rulings 34 and 37). The closed list
  `PROCESS_TARGETS` holds each call that names its target by a process ID in
  an argument that the filter reads: the signals, `prlimit64`,
  `setpriority`, `ioprio_set`, the `sched_set*` calls, `migrate_pages` and
  `move_pages`. The filter lets each one through only where it names the
  reader: by its process ID, or by 0 where 0 names the caller. A signal takes
  no 0, because `kill` with 0 names the process group of the caller, and that
  group holds the service. `setpriority` and `ioprio_set` go through only
  with `PRIO_PROCESS` and `IOPRIO_WHO_PROCESS`, so the filter refuses each
  process group and each user. `READER_DENIED` refuses each other call that
  can act on another process: the pidfd calls, `kcmp`, `get_robust_list`,
  `perf_event_open`, `bpf`, `keyctl` and the quota calls. The reader makes
  none of them. The filter reads no thread ID, so a thread of the reader that
  names itself by its thread ID gets `EPERM` from a call of the list. A trace
  of the reader on the diagrams of `evals/diagrams/` found no such call.
- **The reader writes no file.** Node and V8 write some files that the
  permission model does not check: a trace log of `node:trace_events` and a
  heap snapshot near the heap limit go to the working directory. So the
  filter gives `EPERM` to each `open` and `openat` that has a write flag:
  `O_WRONLY`, `O_RDWR`, `O_CREAT`, `O_TRUNC` or `O_APPEND`. The filter cannot
  read the flags of `openat2`, which are in a struct, so `openat2` gets
  `ENOSYS`, and the C library and libuv use `openat`. `READER_DENIED` refuses
  with `EPERM` each call that makes, renames, links, deletes or empties a
  file or a folder. It also refuses each call that changes the mode, the
  owner, the times or the extended attributes of a file. `_REFUSED_COMMANDS`
  refuses the `ioctl` commands that change a file through a descriptor that
  is open only to read. A filter reads no path, so the rule holds for each
  path, also for `/dev/null`. A read of each diagram of `evals/diagrams/`
  makes no such call. Node does not return from the start of a trace whose
  log it cannot open, so such a reader runs to the time limit, and the read
  is a refusal.
- **Each filter refuses each call newer than `fchmodat2`.** A `deny` table
  refuses only the calls that it names, and a later kernel adds calls that
  can change a file or act on another process, such as `file_setattr`. So
  each filter gives `ENOSYS` to each number above `NEWEST_CALL`, the number
  of `fchmodat2` (Linux 6.6). A parser then gets the answer of a kernel that
  has no such call. A trace of the reader on each diagram of
  `evals/diagrams/` with Node 22.22.1 and glibc 2.43 shows no call above
  `fchmodat2`. The table of the filter holds no number above `NEWEST_CALL`.
- **A call that only reads a fact of another process goes through** (ruling
  37). Such a call, for example `sched_getaffinity` or `getpriority`, changes
  nothing, and `/proc` shows the same facts to each process of the user. Each
  thread of Node reads its own CPUs with `sched_getaffinity` by its thread ID.
- **The closed list has a test against the system call table.**
  `tests/fixtures/x86_64_system_calls.tsv` holds the x86_64 table of Linux
  7.0, from `asm/unistd_64.h` of `linux-libc-dev` 7.0.0, with what each call
  can do to another process: `acts`, `reads`, `own` or `none`. The test fails
  where a call that `acts`, at or below `NEWEST_CALL`, has no rule of the
  reader. A new kernel table goes into the file with a row for each new
  call.
- **One runner for each parser.** `katra.sandbox_runner.run` runs a parser
  through the launcher, writes its input, and keeps its stdout and its stderr
  up to the limits of the caller. Past a limit or past the time limit, it
  kills the parser. The reader's stdout limit is 32 bytes for each byte of
  the diagram, with 4,096 bytes more. The largest reading measured is 18.3
  bytes for each byte: a flowchart of 102,396 bytes with one short node ID
  on each line. A reader past the limit, or a last line too deep for the JSON
  parser, gives a refusal of cause `reader`, as each other output with no
  reading does. Python builds the
  filter with `ctypes`, so the image needs no compiler and no new stage.
  The filter holds the system call numbers of x86_64. On another
  architecture the launcher refuses to run, and the read raises
  `DiagramReaderMissing`.
- **Node** runs with `--permission` and `--allow-fs-read=<dist>/`, where
  `<dist>` is the real path of the bundle's directory, because Node checks
  each read at the real path of the file. It gets no `--allow-child-process`,
  `--allow-worker`, `--allow-addons` or `--allow-wasi`. `.node-version` and
  the `node` stage of the `Dockerfile` pin Node 22.23.5, the newest Node 22
  release. Node 22.13.0 is the first release that knows `--permission`, so
  the docs state Node 22.13 or newer, and an older Node is an install fault.
- **The environment of Node** is the environment that `read_diagram` gives:
  `PATH` alone. Python's start adds `LC_CTYPE` under the C locale, so the
  launcher removes it before `execve`.
- **The service** sets `PR_SET_DUMPABLE` to 0 at its start, so that no
  process of the same user can read its environment or its memory. The
  service is the web app of the image. The smoke command and the eval
  harness also read diagrams, but they are maintainer tools that run from a
  checkout, and they stay dumpable.
- **Landlock is a third limit where the kernel has it** (#2599). Before the
  filter, the launcher asks the kernel for its Landlock ABI with
  `landlock_create_ruleset` and the version flag. `katra.sandbox.landlock`
  is the one reader of the answer:

  | Answer | State | What the launcher does |
  |---|---|---|
  | an ABI version, 1 or more | `on` | puts on the rule set |
  | `EOPNOTSUPP`: the kernel holds Landlock and does not turn it on at boot | `off` | runs Node under the two other limits |
  | `ENOSYS`: the kernel has no such call, or a seccomp profile hides it | `absent` | runs Node under the two other limits |
  | `EPERM`: a seccomp profile of the host or of its container refuses the call | `refused` | runs Node under the two other limits |
  | each other answer | `unknown` | exits with code 125 |

  The rule set lets the reader read the real path of the bundle's directory,
  read and run Node, and read and run the system files of `SYSTEM_READS`:
  `/usr`, `/lib`, `/lib64`, `/etc/ld.so.cache` and `/etc/ssl`. The loader and
  the shared libraries of Node are there, and Node's OpenSSL reads its
  configuration in `/etc/ssl`. No file of the service user is there. The
  rule set handles the rights of the row of `LANDLOCK_RIGHTS` for the ABI:
  each file right from ABI 1, TCP bind and connect from ABI 4, and the
  signal and abstract socket scopes from ABI 6. A newer ABI gets the row of
  ABI 6. No rule lets a write, a TCP port or a signal through. The image
  decoder gets no rule set, because its filter refuses each `open`.
- **The administrator sees the limits in force** (rulings of 2026-12-20 on
  #2599). `katra.diagrams.reader_limits` reads the answer of the kernel and
  writes one line. Where the launcher cannot put on its limits, the line says
  that the reader does not run. The web app logs the line at its start, and the Diagram
  reader section of the Settings page shows it. Only an administrator opens
  the Settings page.
- **A launcher fault is an install fault.** Where the launcher cannot put on
  the filter, it exits with code 125 and runs no command, and the read raises
  `DiagramReaderMissing`. The same is true where the kernel gives a Landlock
  ABI and the rule set does not go on, and where the answer is `unknown`. The
  read never runs Node with no filter, and never runs Node with no rule set
  on a kernel that gives an ABI. `katra.host_needs.kernel_accepts_limits`
  checks each parser under its own limits, so a rule set that does not go on
  leaves image upload on.
- **One filter table for each parser.** The row of a parser in
  `CONFINEMENTS` gives the mode of its filter and its table. A `deny` table
  holds the system calls that the filter refuses, and the rules for `clone`,
  for the calls of `PROCESS_TARGETS` and for the commands of
  `_REFUSED_COMMANDS` are the same for each `deny` table. An `allow` table
  holds the only calls that the filter lets through, and the filter refuses
  each other call with `EPERM`.
- **One test for each limit.** A probe runs through `read_diagram` in the
  place of the bundle, and the check holds that the reader cannot open
  `secret.key`, open a socket, start a process, signal the service or write
  a trace log or a heap snapshot beside its bundle. The
  image job runs the same check in the built image with the #2581 settings.
  A second test runs a Python program under the filter alone, so that the
  filter has a test of its own with no permission model of Node. That
  program also sets the CPU limit, the nice value, the CPUs, the I/O priority
  and the scheduling policy of its parent, and of itself, it opens, makes,
  renames, links, deletes and changes a file, and it makes a call newer than
  `fchmodat2`.

The Kubernetes pod of the deployment guide sets `seccompProfile` to
`RuntimeDefault`, so that the runtime's default profile sits under the
launcher's filter, as Docker gives it to each container. The guide states
what the reader can reach, and that a cluster must not set a seccomp profile
that refuses the `seccomp` call.

## Consequences

- A fault in jsdom or Mermaid that runs JavaScript cannot read a file outside
  `dist/`, write a file, open a socket, start a process or signal the service.
- A fault that runs native code, for example through a V8 fault, goes around
  the permission model. Where the kernel has Landlock, the kernel still
  refuses each read outside the bundle, Node and the system files. Where the
  kernel has no Landlock, the fault can read each file of the service user,
  and its output can carry the file to the report. The seccomp filter still
  stops the network, each new process, each call that acts on the service
  and each file write.
- The rule set adds about 2 ms to each read: on the CI runner, the median
  of 48 reads (the 24 diagrams of the table, two rounds) is 384 ms with the
  rule set against 382 ms with no rule set, and each reading is the same.
  Under the rule set, Node gets `EACCES` from `/proc/meminfo`,
  `/proc/self/maps`, `/proc/self/cgroup`, `/proc/version_signature`,
  `/dev/null` and `/`, and it reads each diagram (tested).
- Each read takes about 15 ms more, for the start of the Python launcher:
  the median of 72 reads with Node 22.23.5 is 431 ms against 416 ms.
- The filter is tied to x86_64. An arm64 image needs its own table of
  numbers before it can read a diagram.
- The image decoder of the image-upload map (#2573) can use the same
  launcher for the network and the processes. That decoder is a Rust
  binary (#2589) with no permission model, so it needs its own file limit:
  it reads the image on stdin and writes the PNG on stdout, it is a static
  binary, and it needs its own filter table that also refuses `open` and
  `openat`, with a test of that table. Its row is an `allow` row, because a
  deny table leaves open each call that it does not name. The decoder adds a
  second filter at its start that refuses each `execveat`, because the
  launcher's rule for its own `execveat` cannot read the path.
- `PR_SET_DUMPABLE` 0 stops core dumps of the service, and a debugger of the
  same user cannot attach to it.
- The reader stays a `deny` filter. An allow list was rejected: Node and V8
  make many more calls than the decoder, so a Node or glibc update would stop
  each read until the list changes.
- A native fault in the reader can read facts of the service that `/proc`
  shows, such as its CPUs and its nice value, but it cannot change them.

## Counterargument

Node's documentation says that the permission model does not protect against
malicious code. A code-execution fault is malicious code. So this decision
limits the file read only for a fault that stays in JavaScript. The labels of
the output carry a file to the attacker, so a native fault still leaks
`secret.key`, each key file and the job store. Only a boundary that the
kernel enforces stops that read:

- bubblewrap does it, at about 9 ms for each read, but the default seccomp profile
  of Docker refuses it, and to allow it weakens the whole container.
- Landlock does it with no namespace, but the host of each deployment
  decides whether the kernel has it. So the decision adds it where the
  kernel has it, and the administrator sees where it does not.
- A separate container does it on each runtime, but it adds a service, a
  socket protocol, and in Kubernetes a pod and a NetworkPolicy.

The decision takes the two layers that work under each runtime of the guide.
A separate container stays the option for the item-4 split of the web process
from the job workers (#2549), which changes the deployment anyway.

## Considered options

- **bubblewrap.** Rejected: under the default seccomp profile of Docker, and
  under `RuntimeDefault` in Kubernetes, it cannot make a namespace. The
  container would need `seccomp=unconfined` or a custom profile.
- **The Node permission model alone.** Rejected: it does not limit the
  network, and the service stays open to a signal.
- **The seccomp launcher alone.** Rejected: the reader can still read each
  file of the user, and the output carries it out.
- **Landlock on each host, with a refusal of each read where the kernel has
  none.** Rejected (ruling of 2026-12-20 on #2599): the reader works without
  Landlock, and the Settings page and the start log name the limits in
  force.
- **Landlock rules for `dist/` and Node alone.** Rejected: Node cannot start
  without its loader and its shared libraries, and its OpenSSL stops where
  `/etc/ssl/openssl.cnf` gives `EACCES` (tested).
- **A separate container.** Deferred to the item-4 split, for the cost above.
- **Its own user.** Rejected: the #2581 settings refuse the change of user.
- **A C launcher.** Rejected for now: it saves 10 ms for each read, but the
  image then needs a compiler stage and a new layer.
