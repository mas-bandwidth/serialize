#!/usr/bin/env python3
"""Compare v2.1.7 with the current header in the default, explicit
SERIALIZE_NO_FLOAT=0, and SERIALIZE_NO_FLOAT=1 modes. Requires the v2.1.7
Git object locally, Python 3, and a GCC/Clang-style CXX. No downloads.

Run from any directory with python3 tools/floatfree/wire.py. All generated
inputs and instrumented copies of the released runner stay in scratch space.
"""
from pathlib import Path
import os
import re
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BASE = "2f0c12554f8377df5425c7111e8c985e239dcd08"  # mas-bandwidth/serialize v2.1.7
CXX = shlex.split(os.environ.get("CXX", "c++"))
FLAGS = ["-std=c++11", "-O2", "-ffp-contract=off", "-DSERIALIZE_RELEASE", "-DNDEBUG"]
# Format 2.1 changed int_relative's bytes on purpose, so v2.1.7 is no reference for it: its
# records are counted and left out in main(), and the corpus, the control readers and the header's own tests
# pin the new bytes. Every other operation must still match the release exactly.
RELATIVE_OP = re.compile(r"^(?:operation\s+|param\s+step\s*=\s*)int_relative\b", re.M)
FLOAT_OP = re.compile(r"^(?:operation\s+|param\s+step\s*=\s*)(?:float|double|compressed_float)\b", re.M)


def released(path):
    return subprocess.check_output(["git", "show", f"{BASE}:{path}"], cwd=ROOT)


def records(text):
    # Match the released parser: a comment line is ignored, a blank ends a
    # record. Filter by operation, including steps inside sequences/objects.
    lines = []
    for line in text.splitlines() + [""]:
        if line.startswith("#"):
            continue
        if line.strip():
            lines.append(line.strip())
        elif lines:
            yield "\n".join(lines)
            lines = []


def nonfloat(text):
    return [r for r in records(text) if not FLOAT_OP.search(r)]


# The pinned runner contains unreachable float call sites. Trap them in the
# opt-out build so a filtering mistake cannot silently turn into a passing read.
GUARD = r"""
#if defined(WIRE_FLOAT_FREE)
#if !defined(SERIALIZE_NO_FLOAT) || SERIALIZE_NO_FLOAT != 1 || defined(serialize_float) || defined(serialize_double) || defined(serialize_compressed_float)
#error expected a float-free opt-out
#endif
#define serialize_float(...) abort()
#define serialize_double(...) abort()
#define serialize_compressed_float(...) abort()
#endif
"""

# Observe the actual reader before the terminality checks. Use a separate
# copy for the writer, including accepted noncanonical streams. The runner's
# original corpus assertions still run unchanged on the original steps.
CAPTURE = r"""
    if ( !accepted )
    {
        printf( "WIRE %s refused %d %s\n", vector.name, stoppedAt,
                serialize::refusal_name( stream.GetRefusal() ) );
    }
    else
    {
        Step copy[MaxSteps];
        memcpy( copy, steps, sizeof( Step ) * (size_t) numSteps );
        uint8_t wire[MaxBytes + 64];
        memset( wire, SlackFill, sizeof( wire ) );
        serialize::WriteStream writer( wire, (int64_t) sizeof( wire ) );
        if ( !run_steps( writer, copy, numSteps ) )
        {
            fail( vector, "wire comparison writer refused an accepted input" );
            return;
        }
        writer.Flush();
        const int64_t bytes = writer.GetBytesProcessed();
        if ( bytes < 0 || bytes > (int64_t) sizeof( wire ) )
        {
            fail( vector, "wire comparison reported an invalid output size" );
            return;
        }
        printf( "WIRE %s accepted %lld %lld ", vector.name,
                (long long) stream.GetBitsProcessed(), (long long) bytes );
        for ( int64_t i = 0; i < bytes; ++i )
            printf( "%02x", (unsigned) writer.GetData()[i] );
        printf( "\n" );
    }
"""


def instrument(source):
    # Only the immutable release runner is instrumented. Never rewrite either
    # library header or infer a pass from matching runner summary lines.
    for anchor, addition in [
        ('#include "serialize.h"', GUARD),
        ("const bool accepted = run_steps( stream, steps, numSteps, &stoppedAt );", CAPTURE),
    ]:
        if source.count(anchor) != 1:
            raise SystemExit(f"unexpected release runner at {anchor!r}")
        source = source.replace(anchor, anchor + "\n" + addition)
    return source


def run_mode(work, mode, header, runner, flags, names):
    directory = work / mode
    directory.mkdir()
    (directory / "serialize.h").write_bytes(header)
    (directory / "wire.cpp").write_text(runner, encoding="utf-8")
    subprocess.run(CXX + FLAGS + flags + ["wire.cpp", "-o", "wire"], cwd=directory, check=True)
    result = subprocess.run([directory / "wire", work / "vectors.txt"], cwd=directory,
                            stdout=subprocess.PIPE, text=True)
    lines = result.stdout.splitlines()
    if result.returncode:
        print("\n".join(line for line in lines if not line.startswith("WIRE ")))
        raise SystemExit(f"{mode} conformance failed ({result.returncode})")
    rows = [line for line in lines if line.startswith("WIRE ")]
    if [line.split()[1] for line in rows] != names:
        raise SystemExit(f"{mode} missing, extra or out-of-order wire results")
    return rows


def main():
    with tempfile.TemporaryDirectory(prefix="serialize-wire-") as tmp:
        work = Path(tmp).resolve()
        base = released("serialize.h")
        source = released("conformance.cpp").decode()
        (work / "serialize.h").write_bytes(base)
        (work / "conformance.cpp").write_text(source, encoding="utf-8")
        (work / "tools/diff").mkdir(parents=True)
        (work / "tools/diff/diffgen.cpp").write_bytes(released("tools/diff/diffgen.cpp"))
        subprocess.run(CXX + FLAGS + ["tools/diff/diffgen.cpp", "-o", "diffgen"], cwd=work, check=True)
        subprocess.run([work / "diffgen", "1", "1500", "diff.txt"], cwd=work, check=True)
        generated = (work / "diff.txt").read_text(encoding="utf-8")
        sequences = nonfloat(generated)
        if len(list(records(generated))) != 1500 or not sequences:
            raise SystemExit("empty or incomplete differential sample")

        # Pin the full release population. Also include new checked-in vectors
        # without letting a deletion or an edit erase its release counterpart.
        paths = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", BASE,
                                         "--", "conformance"], cwd=ROOT, text=True).splitlines()
        corpus = [r for p in paths if p.endswith(".txt") for r in nonfloat(released(p).decode())]
        if len(corpus) != 323 or sum("expect refused " in r for r in corpus) != 125:
            raise SystemExit("v2.1.7 nonfloat corpus coverage changed")
        retired = [r for r in corpus if RELATIVE_OP.search(r)]
        if len(retired) != 49:
            raise SystemExit(f"{len(retired)} v2.1.7 int_relative records left out, expected 49")
        corpus = [r for r in corpus if not RELATIVE_OP.search(r)]
        sequences = [r for r in sequences if not RELATIVE_OP.search(r)]
        if not sequences:
            raise SystemExit("empty differential sample")
        pinned = set(corpus)
        additions = [r for p in sorted((ROOT / "conformance").glob("*.txt"))
                     for r in nonfloat(p.read_text(encoding="utf-8"))
                     if r not in pinned and not RELATIVE_OP.search(r)]
        vectors = corpus + additions + sequences
        names = [re.search(r"^name\s+(\S+)\s*$", r, re.M).group(1) for r in vectors]
        (work / "vectors.txt").write_text("\n\n".join(vectors) + "\n", encoding="utf-8")
        runner = instrument(source)
        current = (ROOT / "serialize.h").read_bytes()
        reference = run_mode(work, "release", base, runner, [], names)
        modes = [
            ("default", []),
            ("explicit-float", ["-DSERIALIZE_NO_FLOAT=0"]),
            ("float-free", ["-DSERIALIZE_NO_FLOAT=1", "-DWIRE_FLOAT_FREE"]),
        ]
        for mode, flags in modes:
            candidate = run_mode(work, mode, current, runner, flags, names)
            for before, after in zip(reference, candidate):
                if before != after:
                    raise SystemExit(f"{mode} wire mismatch\nv2.1.7: {before}\ncurrent: {after}")
            print(f"{mode} matches v2.1.7 on {len(corpus)} corpus vectors, "
                  f"{len(additions)} additions and {len(sequences)} generated sequences")


if __name__ == "__main__":
    main()
