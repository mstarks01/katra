"""Temporary: time reads with and without the Landlock rule set."""
import statistics, sys, tempfile, time
from pathlib import Path
from katra import diagrams, sandbox

print(sandbox.landlock(), diagrams.reader_limits())
texts = [p.read_text() for p in sorted(Path("evals/diagrams").glob("*.mmd"))]
texts += [p.read_text() for p in sorted(Path("evals/experiments/QA-2026-11-01-01/architecture").glob("*.mmd"))][:4]
src = Path(sandbox.__file__).read_text()
off = src.replace('\nif __name__ == "__main__":', '\nlandlock = lambda: Landlock("absent", 38)\n\nif __name__ == "__main__":')
copy = Path(tempfile.mkdtemp()) / "sandbox.py"
copy.write_text(off)
real = sandbox.__file__
times = {"landlock": [], "none": []}
same = True
for _ in range(2):
    for text in texts:
        got = {}
        for name, path in (("landlock", real), ("none", str(copy))):
            sandbox.__file__ = path
            start = time.perf_counter()
            got[name] = diagrams.read_diagram(text)
            times[name].append(time.perf_counter() - start)
        same &= got["landlock"] == got["none"]
        if type(got["landlock"]).__name__ != "DiagramStructure":
            print("not a structure:", got["landlock"])
sandbox.__file__ = real
for name, values in times.items():
    print(name, "reads", len(values), "median ms", round(statistics.median(values) * 1000, 1))
print("same output:", same)
