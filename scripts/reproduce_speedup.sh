#!/usr/bin/env bash
set -euo pipefail

# End-to-end reproduction script for Apple Silicon ngspice optimizations.
# Clones upstream ngspice (8077acf), applies patches/ngspice-apple-silicon.patch
# to an isolated worktree, builds both golden and opt with identical -O3 flags,
# runs 5 iterations per deck (discarding run 1 as warmup), and verifies Gate 1 accuracy.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_DIR="${WORK_DIR:-$REPO_ROOT/work}"
RUNS="${RUNS:-5}"
REBUILD="${REBUILD:-0}"
UPSTREAM_COMMIT="8077acf"

export PATH="/opt/homebrew/opt/bison/bin:/opt/homebrew/opt/libtool/libexec/gnubin:/opt/homebrew/bin:/usr/local/bin:$PATH"

NCPU="$(sysctl -n hw.ncpu 2>/dev/null || nproc)"
PY="${PYTHON:-python3}"

mkdir -p "$WORK_DIR/benchmarks" "$WORK_DIR/results"

echo "============================================================================"
echo "  ngspice Apple Silicon Speedup Reproduction & Verification Suite"
echo "============================================================================"
echo "Host       : $(hostname)"
echo "CPU        : $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m) ($NCPU cores)"
echo "Memory     : $(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1024 / 1024 / 1024 )) GB"
echo "Compiler   : $(clang --version | head -n 1)"
echo "Work Dir   : $WORK_DIR"
echo "Runs/deck  : $RUNS (run 1 discarded as warmup)"
echo ""

# Ensure numpy is available for Gate 1 waveform interpolation
if ! "$PY" -c "import numpy" >/dev/null 2>&1; then
  if [ -x "$WORK_DIR/.venv/bin/python" ]; then
    PY="$WORK_DIR/.venv/bin/python"
  elif command -v uv >/dev/null 2>&1; then
    echo ">>> Creating local Python venv with numpy via uv..."
    uv venv "$WORK_DIR/.venv" >/dev/null
    uv pip install --python "$WORK_DIR/.venv/bin/python" numpy >/dev/null
    PY="$WORK_DIR/.venv/bin/python"
  else
    echo "ERROR: numpy is required for Gate 1 verification (install numpy or uv)." >&2
    exit 1
  fi
fi

# 1. Clone upstream ngspice & create patched worktree
if [ ! -d "$WORK_DIR/ngspice/.git" ]; then
  echo ">>> Cloning upstream ngspice..."
  git clone https://git.code.sf.net/p/ngspice/ngspice "$WORK_DIR/ngspice" \
    || git clone https://github.com/danchitnis/ngspice-sf-mirror.git "$WORK_DIR/ngspice"
  (
    cd "$WORK_DIR/ngspice"
    git checkout "$UPSTREAM_COMMIT"
    ./autogen.sh >/dev/null 2>&1
  )
fi

if [ ! -d "$WORK_DIR/ngspice-opt" ]; then
  echo ">>> Creating opt worktree and applying patch..."
  (
    cd "$WORK_DIR/ngspice"
    git worktree add "$WORK_DIR/ngspice-opt" -b opt "$UPSTREAM_COMMIT"
  )
  (
    cd "$WORK_DIR/ngspice-opt"
    git apply "$REPO_ROOT/patches/ngspice-apple-silicon.patch"
    ./autogen.sh >/dev/null 2>&1
  )
fi

# 2. Build golden and opt with identical production flags
LIBOMP_PREFIX="${LIBOMP_PREFIX:-/opt/homebrew/opt/libomp}"
COMMON_FLAGS=(
  --enable-klu
  --enable-xspice
  --enable-openmp
  --disable-debug
  --without-x
  --with-readline=no
  "CFLAGS=-O3 -mcpu=native -Xpreprocessor -fopenmp -I${LIBOMP_PREFIX}/include"
  "LDFLAGS=-L${LIBOMP_PREFIX}/lib -lomp"
)

GOLDEN_BIN="$WORK_DIR/build-golden/src/ngspice"
OPT_BIN="$WORK_DIR/build-opt/src/ngspice"

if [ "$REBUILD" = "1" ] || [ ! -x "$GOLDEN_BIN" ]; then
  echo ">>> Building build-golden (unmodified upstream, -O3 -mcpu=native, KLU, OpenMP, XSPICE)..."
  mkdir -p "$WORK_DIR/build-golden"
  (
    cd "$WORK_DIR/build-golden"
    [ -f Makefile ] || ../ngspice/configure "${COMMON_FLAGS[@]}" >/dev/null
    make -j"$NCPU" >/dev/null
  )
fi

if [ "$REBUILD" = "1" ] || [ ! -x "$OPT_BIN" ]; then
  echo ">>> Building build-opt (patched opt branch, identical flags)..."
  mkdir -p "$WORK_DIR/build-opt"
  (
    cd "$WORK_DIR/build-opt"
    [ -f Makefile ] || ../ngspice-opt/configure "${COMMON_FLAGS[@]}" >/dev/null
    make -j"$NCPU" >/dev/null
  )
fi

# 3. Generate benchmark decks
echo ">>> Generating benchmark decks..."
"$PY" "$SCRIPT_DIR/generate_benchmarks.py" "$WORK_DIR/benchmarks"
"$PY" - "$WORK_DIR/benchmarks" << 'PYGEN'
import os, sys
bdir = sys.argv[1]
txt = open(os.path.join(bdir, "deck_a_bsim4.cir")).read()
txt16 = txt.replace(".control\n", ".control\nset num_threads=16\n", 1)
open(os.path.join(bdir, "deck_a_bsim4_16t.cir"), "w").write(txt16)
PYGEN

# 4. Run 5 back-to-back iterations per deck & verify Gate 1 numerical accuracy
echo ""
echo ">>> Running $RUNS iterations per deck (golden vs opt) & verifying Gate 1 accuracy..."
"$PY" - "$GOLDEN_BIN" "$OPT_BIN" "$WORK_DIR/benchmarks" "$WORK_DIR/results" "$RUNS" << 'PYBENCH'
import os, re, sys, json, subprocess, statistics
import numpy as np

golden_bin, opt_bin, bench_dir, res_dir, runs = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])

DECKS = [
    ("Deck A (2T default)",    "deck_a_2t",  os.path.join(bench_dir, "deck_a_bsim4.cir")),
    ("Deck A (16T multicore)", "deck_a_16t", os.path.join(bench_dir, "deck_a_bsim4_16t.cir")),
    ("Deck B (3D RC Mesh)",    "deck_b",     os.path.join(bench_dir, "deck_b_rc_mesh.cir")),
    ("Deck C (Stiff Buck)",    "deck_c",     os.path.join(bench_dir, "deck_c_stiff.cir")),
]

PATTERNS = {
    "trantime":      r"Transient analysis time\s*=\s*([0-9.eE+-]+)",
    "tranload":      r"Transient load time\s*=\s*([0-9.eE+-]+)",
    "tranlutime":    r"Transient factor time\s*=\s*([0-9.eE+-]+)",
    "transolvetime": r"Transient solve time\s*=\s*([0-9.eE+-]+)",
    "trantrunc":     r"Transient trunc time\s*=\s*([0-9.eE+-]+)",
    "traniter":      r"Transient iterations\s*=\s*(\d+)",
    "tranpoints":    r"Transient timepoints\s*=\s*(\d+)",
    "accepted":      r"Accepted timepoints\s*=\s*(\d+)",
    "rejected":      r"Rejected timepoints\s*=\s*(\d+)",
}

def run_once(binary, deck_path, out_dat):
    if os.path.exists(out_dat):
        os.remove(out_dat)
    env = os.environ.copy()
    env["OUTFILE"] = out_dat
    p = subprocess.run([binary, "-b", deck_path], env=env, capture_output=True, text=True, check=True)
    out = p.stdout + "\n" + p.stderr
    metrics = {}
    for k, pat in PATTERNS.items():
        m = re.search(pat, out)
        if not m:
            raise RuntimeError(f"Metric {k} missing for {binary} on {deck_path}:\n{out[-1000:]}")
        metrics[k] = int(m.group(1)) if k in ("traniter", "tranpoints", "accepted", "rejected") else float(m.group(1))
    return metrics

def verify_waveforms(g_dat, o_dat):
    with open(g_dat) as f:
        hdr_g = f.readline().strip().split()
    with open(o_dat) as f:
        hdr_o = f.readline().strip().split()
    assert hdr_g == hdr_o, f"Header mismatch: {hdr_g} vs {hdr_o}"
    g = np.loadtxt(g_dat, skiprows=1)
    o = np.loadtxt(o_dat, skiprows=1)
    assert np.all(np.isfinite(o)), "NaN/Inf detected!"
    tg, vg = g[:, 0], g[:, 1:]
    to, vo = o[:, 0], o[:, 1:]
    assert abs(tg[-1] - to[-1]) <= 1e-9 * max(1.0, abs(tg[-1])), f"End time mismatch {tg[-1]} vs {to[-1]}"
    _, idx_o = np.unique(to, return_index=True)
    to_u, vo_u = to[idx_o], vo[idx_o]
    mask = (tg >= max(tg[0], to_u[0])) & (tg <= min(tg[-1], to_u[-1]))
    t_grid, vg_grid = tg[mask], vg[mask]
    max_abs, max_rms, worst_node = 0.0, 0.0, ""
    for c in range(vg.shape[1]):
        vo_i = np.interp(t_grid, to_u, vo_u[:, c])
        diff = vo_i - vg_grid[:, c]
        ae = float(np.max(np.abs(diff)))
        re_rms = float(np.linalg.norm(diff) / max(float(np.linalg.norm(vg_grid[:, c])), 1e-12))
        if ae > max_abs:
            max_abs = ae
            worst_node = hdr_g[c + 1]
        if re_rms > max_rms:
            max_rms = re_rms
    passed = (max_abs <= 1e-4) and (max_rms <= 1e-4)
    return {
        "nodes": vg.shape[1],
        "golden_pts": len(tg),
        "opt_pts": len(to),
        "max_abs_err": max_abs,
        "max_rel_rms": max_rms,
        "worst_node": worst_node,
        "passed": passed,
    }

def stats(vals):
    return {
        "median": statistics.median(vals),
        "mean": statistics.mean(vals),
        "stdev": statistics.stdev(vals) if len(vals) > 1 else 0.0,
        "raw": vals,
    }

summary = {}
all_passed = True

for label, key, deck_path in DECKS:
    g_dat = os.path.join(res_dir, f"{key}_golden.dat")
    o_dat = os.path.join(res_dir, f"{key}_opt.dat")
    g_runs, o_runs = [], []
    print(f"--- Benchmarking {label} ({runs} runs each, discarding run 1 warmup) ---")
    for r in range(runs):
        gm = run_once(golden_bin, deck_path, g_dat)
        if r > 0:
            g_runs.append(gm)
    for r in range(runs):
        om = run_once(opt_bin, deck_path, o_dat)
        if r > 0:
            o_runs.append(om)

    acc = verify_waveforms(g_dat, o_dat)
    if not acc["passed"]:
        all_passed = False

    rec = {"label": label, "golden": {}, "opt": {}, "accuracy": acc}
    for k in ("trantime", "tranload", "tranlutime", "transolvetime", "trantrunc"):
        rec["golden"][k] = stats([x[k] for x in g_runs])
        rec["opt"][k]    = stats([x[k] for x in o_runs])
    for k in ("traniter", "tranpoints", "accepted", "rejected"):
        rec["golden"][k] = g_runs[-1][k]
        rec["opt"][k]    = o_runs[-1][k]
    rec["speedup_trantime"]   = rec["golden"]["trantime"]["median"]   / rec["opt"]["trantime"]["median"]
    rec["speedup_tranload"]   = rec["golden"]["tranload"]["median"]   / max(rec["opt"]["tranload"]["median"], 1e-9)
    rec["speedup_tranlutime"] = rec["golden"]["tranlutime"]["median"] / max(rec["opt"]["tranlutime"]["median"], 1e-9)
    rec["speedup_transolve"]  = rec["golden"]["transolvetime"]["median"] / max(rec["opt"]["transolvetime"]["median"], 1e-9)
    summary[key] = rec

out_json = os.path.join(res_dir, "benchmark_summary.json")
with open(out_json, "w") as f:
    json.dump(summary, f, indent=2)

print("\n============================================================================")
print("  PERFORMANCE COMPARISON TABLE (Median +/- StdDev over measured runs)")
print("============================================================================")
print(f"{'Benchmark':<24} | {'Golden trantime':>18} | {'Opt trantime':>18} | {'Speedup':>8} | {'Hot Subsys Speedup':>20}")
print("-" * 98)
for key, rec in summary.items():
    gt = rec["golden"]["trantime"]
    ot = rec["opt"]["trantime"]
    if key.startswith("deck_a"):
        sub = f"tranload {rec['speedup_tranload']:.2f}x"
    elif key == "deck_b":
        sub = f"tranlutime {rec['speedup_tranlutime']:.2f}x"
    else:
        sub = f"transolve {rec['speedup_transolve']:.2f}x"
    print(f"{rec['label']:<24} | {gt['median']:7.3f} +/- {gt['stdev']:5.3f}s | {ot['median']:7.3f} +/- {ot['stdev']:5.3f}s | {rec['speedup_trantime']:7.2f}x | {sub:>20}")

print("\n============================================================================")
print("  GATE 1: NUMERICAL ACCURACY VERIFICATION (12 nodes/deck, identical .options)")
print("============================================================================")
print(f"{'Benchmark':<24} | {'Max Abs Err (V)':>15} | {'Max Rel RMS':>12} | {'Iter G -> O':>17} | {'Rej G -> O':>13} | {'Gate':>6}")
print("-" * 102)
for key, rec in summary.items():
    a = rec["accuracy"]
    iters = f"{rec['golden']['traniter']} -> {rec['opt']['traniter']}"
    rejs  = f"{rec['golden']['rejected']} -> {rec['opt']['rejected']}"
    st = "PASS" if a["passed"] else "FAIL"
    print(f"{rec['label']:<24} | {a['max_abs_err']:15.3e} | {a['max_rel_rms']:12.3e} | {iters:>17} | {rejs:>13} | {st:>6}")

if not all_passed:
    print("\nERROR: Gate 1 accuracy check FAILED!")
    sys.exit(1)
print("\nALL GATES PASSED! Full JSON saved to:", out_json)
PYBENCH
