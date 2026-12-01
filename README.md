# ngspice-apple-silicon

Verified wall-clock speedups for transient circuit simulation in upstream [`ngspice`](https://ngspice.sourceforge.io/) (`47+`, commit `8077acf`) on Apple Silicon, with strict numerical equivalence against an identically compiled `-O3 -mcpu=native` KLU + OpenMP baseline.

## Summary of Results

Measured on **Apple M5 Ultra** (30 cores: 10 Super + 20 Performance, 96 GB unified memory, Apple clang 21.0.0, Homebrew `libomp 23.1.6`). Both `golden` and `opt` are compiled with `--enable-klu --enable-xspice --enable-openmp --disable-debug` and `CFLAGS="-O3 -mcpu=native"`. Every deck runs 5 consecutive times (run 1 discarded as warmup; medians and standard deviations over runs 2–5) with identical `.options` (`method=trap reltol=1e-3 abstol=1e-12 vntol=1e-6`).

### Wall-Clock Performance

| Benchmark | Bottleneck | Golden `trantime` | Opt `trantime` | Wall-Clock Speedup | Primary Subsystem |
|---|---|---:|---:|---:|---:|
| **Deck A** — 19,500 BSIM4 MOSFETs *(2T default)* | Device load | 15.452 ± 0.063 s | **7.930 ± 0.007 s** | **1.95×** | `tranload` **1.90×** |
| **Deck A** — 19,500 BSIM4 MOSFETs *(16T multicore)* | Device load | 9.514 ± 0.043 s | **2.118 ± 0.005 s** | **4.49×** *(7.30× vs. 2T golden)* | `tranload` **5.42×** |
| **Deck B** — 5,000-node 3D RC Mesh *(1T KLU)* | Sparse LU factor | 14.572 ± 0.149 s | **3.227 ± 0.027 s** | **4.52×** | `tranlutime` **15.90×** |
| **Deck C** — 24-Phase Stiff Buck *(1T KLU)* | Stiff switching | 12.419 ± 0.038 s | **11.757 ± 0.093 s** | **1.06×** | `transolve` **1.14×** |

### Numerical Equivalence (Gate 1)

12 representative nodes per deck interpolated onto the golden time grid (`scripts/verify_accuracy.py`). Target thresholds: max absolute error ≤ 10⁻⁴ V (stretch ≤ 10⁻⁵ V), relative RMS ≤ 10⁻⁴, zero NaN/Inf, no convergence failures.

| Benchmark | Max Abs Error | Max Rel RMS | Iterations (Golden → Opt) | Rejected Steps | Status |
|---|---:|---:|---:|---:|:---:|
| **Deck A** *(2T / 16T)* | `1.000e-08 V` | `1.776e-09` | `1,717 → 1,717` | `0 → 0` | **PASS** |
| **Deck B** *(3D RC Mesh)* | `1.165e-06 V` | `1.303e-07` | `3,444 → 6,160` | `0 → 0` | **PASS** |
| **Deck C** *(Stiff Buck)* | `0.000e+00 V` | `0.000e+00` | `797,021 → 797,021` | `45,238 → 45,238` | **PASS** |

## What Changed

1. **Multi-Slot Exact-Residual Chord-Newton in KLU** (`klusmp.c`, `niiter.c`, `klu_ext.h`) — Caches up to 24 `klu_numeric` LU factorizations keyed by integration coefficient `CKTag[0]`, verifies Jacobian proximity with ARM64 NEON per-column L1 checks, applies the exact residual correction $\tilde{b} = b_{\text{eq}}(x_k) + (A_{\text{fac}} - A_{\text{curr}})x_k$, and guards convergence with a SUNDIALS-style Banach *a-posteriori* error bound ($\le 10^{-7}\,\text{V}$) plus per-call cost gating.
2. **Lock-Free Parallel BSIM4 Assembly & Bypass** (`b4ld.c`, `b4trunc.c`, `b4cvtest.c`) — Replaces serial `BSIM4LoadRhsMat` (38 scattered pointer updates/device) with consolidated 22-slot SoA buffers and a 64-byte cache-line-partitioned coalesced CSR gather inside a single OpenMP region using `schedule(guided, 64)` for heterogeneous Apple Silicon cores, adds `< 2 ULP` inlined FP64 `exp`/`log`, parallelizes `BSIM4trunc` and `BSIM4convTest`, and adds a current-bounded intra-timestep quiet-device bypass.
3. **KLU & Runtime Microarchitecture** (`klu_solve.c`, `klu_refactor.c`, `misc_time.c`, `indload.c`, `outitf.c`) — Zero-copy in-place `SMPsolve` when node collapsing is identity, specialized bit-exact real `nrhs == 1` inlined `klu_solve` with zero-skip, lazy `OldCKTstate0` allocation, ARM64 `cntvct_el0` wall-clock timing, cached `CKTtypelook` in `INDload`, and throttled `OUTpData` progress polling.

## Reproduce

Requires macOS on Apple Silicon with Homebrew `autoconf`, `automake`, `libtool`, `bison`, `libomp`, and Python 3 + `numpy` (or `uv`):

```bash
brew install autoconf automake libtool bison libomp
./scripts/reproduce_speedup.sh
```

## Repository Layout

- [`patches/ngspice-apple-silicon.patch`](patches/ngspice-apple-silicon.patch) — Complete patch against upstream `ngspice` commit `8077acf` (`14 files, +1323/-57`).
- [`scripts/reproduce_speedup.sh`](scripts/reproduce_speedup.sh) — End-to-end build, 5-run benchmark, and accuracy verification harness.
- [`scripts/generate_benchmarks.py`](scripts/generate_benchmarks.py) — Deterministic generator for Decks A, B, and C.
- [`scripts/verify_accuracy.py`](scripts/verify_accuracy.py) — Common-grid waveform accuracy verifier.
- [`results/benchmark_summary.json`](results/benchmark_summary.json) — Raw per-run timings, statistics, and accuracy metrics from Apple M5 Ultra.
- [`results/profiles/`](results/profiles/) — Before/after macOS `sample` top-of-stack profiles.
- [`docs/AGENT_GUIDE.md`](docs/AGENT_GUIDE.md) — Detailed mathematical invariants, file-by-file architecture, failure modes, and next optimization tracks for coding agents.
