"""Check the default and float-free serialize.h surfaces with GCC or Clang.

Use -dD so even unexpanded macro bodies are visible. Line markers select the
library's tokens, excluding the compiler's builtins and the standard headers.
This is a lexical regression check, not type inference or an instruction scan.
"""
import argparse
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MARKER = re.compile(r'^#\s*(?:line\s+)?(\d+)\s+"([^"]+)"')
# Preprocessing removes comments. Skip quoted literals, then match identifiers
# and floating literals (including hex exponents, but never 0xdeadbeef).
FLOAT = re.compile(r"""
    "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*'
  | (?P<token>
        \b(?:float|double|__fp16|__float128|_Float(?:16|32|64|128)x?
            |float(?:16|32|64|128)?_t|double_t|NAN|INFINITY|HUGE_VAL[FL]?
            |(?:serialize|read|write)_(?:double|float|compressed_float(?:_precomputed)?)
            |SERIALIZE_FLOAT_FORCE_ROUND
            |(?:__builtin_)?(?:ceil|floor|trunc|round|sqrt|fabs|pow|fma|fmod
               |ldexp|frexp|exp|log|sin|cos|isfinite|isnan|isinf|strtod|atof)[fl]?)\b
      | (?<!\w)(?:
            0[xX][\da-fA-F']*(?:\.[\da-fA-F']*)?[pP][+-]?\d[\d']*
          | (?:\d[\d']*\.[\d']*|\.\d[\d']*)(?:[eE][+-]?\d[\d']*)?
          | \d[\d']*[eE][+-]?\d[\d']*
        )[fFlL]?
    )
""", re.VERBOSE)


def scan(output):
    owned = False
    saw_macro = saw_body = False
    hits = []
    for line in output.splitlines():
        marker = MARKER.match(line)
        if marker:
            number = int(marker[1])
            owned = marker[2] in ("serialize.h", "./serialize.h", str(ROOT / "serialize.h"))
            continue
        if owned:
            saw_macro |= bool(re.match(r"#define\s+SERIALIZE_VERSION_MAJOR\b", line))
            saw_body |= bool(re.search(r"\bclass\s+BitWriter\b", line))
            hits.extend((number, m["token"]) for m in FLOAT.finditer(line) if m["token"])
            number += 1
    if not (saw_macro and saw_body):
        raise ValueError("missing serialize.h macro or class in preprocessor output")
    return hits


def check(output, enabled):
    hits = scan(output)
    if enabled:
        missing = {"float", "double", "serialize_float", "write_double"} - {t for _, t in hits}
        if missing:
            raise ValueError("enabled control missing " + ", ".join(sorted(missing)))
    elif hits:
        raise ValueError("\n".join(f"serialize.h:{n}: unexpected {t}" for n, t in hits[:20]))


def self_test():
    fixture = '''# 0 "<built-in>"
#define BUILTIN 1.0
# 1 "serialize.h"
#define SERIALIZE_VERSION_MAJOR 2
# 1 "/usr/include/math.h" 1 3 4
double sqrt(double);
#define HUGE_VAL 1e300
# 42 "serialize.h" 2
class BitWriter {};
#define VERSION "2.1.7 float \\"double\\""
int REFUSAL_NON_FINITE_FLOAT = 0xdeadbeef;
'''
    check(fixture, False)
    check(fixture + "float f; double d;\n#define serialize_float f\n#define write_double d\n", True)
    for token in ("float", "double", ".5", "1.f", "1e-3", "0x1.fp+4", "ceil", "floorf",
                  "__builtin_sqrt", "write_float", "serialize_compressed_float"):
        if scan(fixture + "#define UNUSED(x) " + token) != [(45, token)]:
            raise ValueError("missed macro token " + token)
    for text, enabled in [("", False), (fixture, True), (fixture + "float f;", False)]:
        try:
            check(text, enabled)
        except ValueError:
            continue
        raise ValueError("accepted broken control")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run only synthetic scanner tests")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        print("float-free scanner self-test passed")
        return
    compiler = shlex.split(os.environ.get("CXX", "c++"))
    for mode, flags, enabled in (
        ("default", [], True),
        ("SERIALIZE_NO_FLOAT=0", ["-DSERIALIZE_NO_FLOAT=0"], True),
        ("SERIALIZE_NO_FLOAT=1", ["-DSERIALIZE_NO_FLOAT=1"], False),
        ("opt-out + embedded", ["-DSERIALIZE_NO_FLOAT=1", "-DSERIALIZE_ENABLE_TESTS=1"], False),
    ):
        output = subprocess.check_output(
            compiler + ["-std=c++11", "-E", "-dD", "-x", "c++", *flags, "serialize.h"],
            cwd=ROOT, text=True)
        check(output, enabled)
        if mode == "opt-out + embedded":
            for test in ("test_serialize_fixed", "test_golden_wire_format", "test_past_end_poison"):
                if f'"{test}"' not in output:
                    raise ValueError("missing embedded test invocation " + test)
        print(f"{mode}: " +
              ("enabled control passed" if enabled else "zero floating-point tokens"))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
