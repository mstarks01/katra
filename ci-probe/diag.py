"""Temporary: show why Node fails under the Landlock rule set."""
import shutil, subprocess, sys, tempfile
from pathlib import Path
from katra import sandbox

node = shutil.which("node")
print("node", node, Path(node).resolve())
dist = Path("diagram_reader/dist").resolve()
cases = {
    "console": [node, "-e", "console.log(1)"],
    "reader": [node, "--permission", f"--allow-fs-read={dist}/", str(dist / "read.mjs")],
}
for name, argv in cases.items():
    cmd = sandbox.command("diagram-reader", *argv, reads=(dist,))
    done = subprocess.run(cmd, input=b"flowchart LR\n  a --> b\n", capture_output=True, env={"PATH": "/usr/bin:/bin:" + str(Path(node).parent)}, cwd=dist)
    print(name, done.returncode, done.stdout[:300], done.stderr[-2000:])
    if shutil.which("strace"):
        out = Path(tempfile.mkdtemp()) / "trace"
        subprocess.run(["strace", "-f", "-o", str(out), *cmd], input=b"flowchart LR\n  a --> b\n", capture_output=True, env={"PATH": "/usr/bin:/bin:" + str(Path(node).parent)}, cwd=dist)
        lines = out.read_text().splitlines()
        bad = [l for l in lines if " = -1 E" in l and "ENOENT" not in l and "EAGAIN" not in l]
        print(name, "trace lines", len(lines))
        print("\n".join(bad[-80:]))
        print("\n".join(lines[-30:]))
    else:
        print("no strace")
