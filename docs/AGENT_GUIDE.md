# Technical & Coding-Agent Guide

This document provides the deep mathematical, architectural, and implementation context for coding agents extending or auditing [`patches/ngspice-apple-silicon.patch`](../patches/ngspice-apple-silicon.patch).

## 1. Upstream Baseline & Build Contract

- **Upstream commit**: `8077acf` (`ngspice-47+`, `https://git.code.sf.net/p/ngspice/ngspice`).
- **Patch commit**: `3ebc0c4` (`14 files changed, 1323 insertions(+), 57 deletions(-)`).
- **Mandatory Honest Baseline Rule**: Never benchmark against `-O0`, debug builds, or mismatched thread counts. Both `build-golden` and `build-opt` must use identical flags:
  ```bash
  ../ngspice/configure \
    --enable-klu --enable-xspice --enable-openmp --disable-debug \
    --without-x --with-readline=no \
    CFLAGS="-O3 -mcpu=native -Xpreprocessor -fopenmp -I/opt/homebrew/opt/libomp/include" \
    LDFLAGS="-L/opt/homebrew/opt/libomp/lib -lomp"
  ```
- **macOS build gotchas**:
  - System `/usr/bin/bison` (2.3) is too old; put `/opt/homebrew/opt/bison/bin` and `/opt/homebrew/opt/libtool/libexec/gnubin` first in `PATH` before `./autogen.sh` and `configure`.
  - Upstream `ngspice` enables OpenMP by default, so `misc_time.c` includes `<omp.h>`; Homebrew `libomp` headers/libs must be passed explicitly to Apple clang via `-Xpreprocessor -fopenmp`.
  - Upstream defaults `num_threads` to `2` in `src/spicelib/analysis/cktsetup.c:79` unless overridden via `set num_threads=N` inside `.control`. Always test multi-threaded benchmarks at **identical** `num_threads` on both builds (e.g., `2T vs 2T` and `16T vs 16T`).

---

## 2. File-by-File Patch Map

| File | Delta | Role & Key Symbols |
|---|---:|---|
| `src/include/ngspice/klu_ext.h` | +27 | Adds `KLU_CHORD_SLOTS` (24), `KLUchordSlot`, `KLUchordActiveSlot`, `KLUchordClock`, `KLUchordFacCalls`, `KLUchordSolveCalls`, `KLUidentityMap`, `KLUexactAx`. |
| `src/include/ngspice/smpdefs.h` | +6 | Declares `SMPkluChordInvalidate`, `SMPkluChordRecordFactor`, `SMPkluChordPrepareRefactorSlot`, `SMPkluTryChordSolve`. |
| `src/maths/KLU/klusmp.c` | +479 | Implements 24-slot `ag0`-indexed LU cache, ARM64 NEON (`vabdq_f64`) per-column L1 Jacobian perturbation check, zero-copy `KLUidentityMap` in-place exact residual correction & `SMPsolve`, and bit-exact `memcmp` refactor skip in `SMPluFac`. |
| `src/maths/ni/niiter.c` | +151 | Per-call cost-aware gating (`avg_fac > 2.0 * avg_iter`), Chord-Newton invocation, SUNDIALS empirical Banach *a-posteriori* stopping bound, contraction-failure fallback (`dx_norm > 0.45 * prev_dx_norm`), and lazy `OldCKTstate0` allocation (only when `CKTnodeDamping || CKTlinesearch`). |
| `src/maths/KLU/SuiteSparse/klu_solve.c` | +93 | Bit-exact specialized real `nrhs == 1` fast path: inlines `KLU_lsolve` and `KLU_usolve`, adds `if (xk != 0.0)` zero-skip, eliminates per-block function calls and `nr` switches. |
| `src/maths/KLU/SuiteSparse/klu_refactor.c` | +20 | Bit-exact inline `Rs` row-max scaling (`scale == 2`, `#ifndef COMPLEX`), skipping redundant `(Ap, Ai)` structural validation already performed in `KLU_factor`. |
| `src/spicelib/devices/bsim4/bsim4def.h` | +1 | Adds `void *BSIM4StampPlan` to `BSIM4model` under `#ifdef USE_OMP`. |
| `src/spicelib/devices/bsim4/b4set.c` | +5 | Initializes `BSIM4StampPlan = NULL` and frees it via `BSIM4FreeStampPlan(model)` in `BSIM4unsetup`. |
| `src/spicelib/devices/bsim4/b4ld.c` | +463 | Inlined `< 2 ULP` FP64 Cody-Waite `bsim4_fast_exp` / `bsim4_fast_log`; `BSIM4StampPlanData` with consolidated 22-slot matrix + 4-slot RHS contiguous SoA buffers; $O(N+M)$ counting-sorted coalesced CSR gather partitioned on 64B cache-line boundaries (`dst >> 3`); single `#pragma omp parallel` with `schedule(guided, 64)` + `__builtin_prefetch`; current-bounded intra-timestep quiet-device bypass. |
| `src/spicelib/devices/bsim4/b4trunc.c` | +30 | OpenMP `schedule(guided, 64) reduction(min:minStep)` over `BSIM4InstanceArray` when `InstCount >= 256`. |
| `src/spicelib/devices/bsim4/b4cvtest.c` | +64 | Extracts `BSIM4convTestInst` and runs OpenMP `schedule(guided, 64) reduction(|:noncon)` over `BSIM4InstanceArray` when `InstCount >= 256`. |
| `src/misc/misc_time.c` | +21 | ARM64 macOS userspace hardware timer via `mrs cntvct_el0` / `cntfrq_el0` (replaces `omp_get_wtime` dynamic calls). |
| `src/spicelib/devices/ind/indload.c` | +10 | Caches `CKTtypelook("mutual")` and `CKTtypelook("Inductor")` in statics (eliminates per-iteration `strcmp` scans). |
| `src/frontend/outitf.c` | +10 | Throttles batch progress `clock()` (`getrusage` syscall on macOS) to every 256th accepted timepoint (`(run->pointCount & 255) == 0`). |

---

## 3. Mathematical Invariants & Hard-Won Pitfalls

Future agents modifying this codebase **must preserve** these invariants—each corresponds to a real failure mode encountered and diagnosed during development:

### 3.1 Total-Voltage MNA Exact Residual Correction
In `ngspice`, `CKTload` stamps $A_{\text{curr}} = J(x_k)$ and $b_{\text{eq}}(x_k) = J(x_k)x_k - F(x_k)$, where $x_k = \text{CKTrhsOld}$.
- **Wrong**: Solving $A_{\text{fac}} x_{k+1} = b_{\text{eq}}(x_k)$ converges to $(A_{\text{curr}} - A_{\text{fac}}) x^* = F(x^*) \neq 0$.
- **Right**: Solve $A_{\text{fac}} x_{k+1} = b_{\text{eq}}(x_k) + (A_{\text{fac}} - A_{\text{curr}}) x_k$, which is algebraically identical to $A_{\text{fac}} (x_{k+1} - x_k) = -F(x_k)$.
- Note KLU storage is **CSC** (`Ap[col]..Ap[col+1]-1` with row indices `Ai[p]`), despite a misleading `/* CSR */` comment in upstream `klu_multiply.c`.

### 3.2 Low-Frequency Grid Modes & SUNDIALS Banach Error Bound
On a 2D/3D RC mesh, local column diagonals $G_{ii} \approx 2.5\,\text{S}$ can mask capacitance shifts $\Delta a_0 C \approx 0.025\,\text{S}$ (`diff / col_scale = 0.005`), while the global power-grid droop mode has $\lambda_{\min}(G) \approx 10^{-3}\,\text{S}$, giving true spectral contraction rate $\rho \approx 0.49$.
- **Consequence**: Standard `NIconvTest` only checks $\|x_{k+1} - x_k\| \le \text{reltol}|x| + \text{vntol}$, assuming quadratic convergence ($O(\epsilon^2)$ true error). Under linear Chord-Newton convergence, stopping at $10^{-3}\,\text{V}$ leaves $\frac{\rho}{1-\rho}\|x_{k+1}-x_k\| \approx 10^{-3}\,\text{V}$ true error.
- **Invariant**: Always compute $\rho = \max(\delta_J, |1 - a_0 / a_{0,\text{fac}}|, \|\Delta x_k\|_\infty / \|\Delta x_{k-1}\|_\infty)$ and reject `CKTnoncon == 0` while $\frac{\min(\rho, 0.9)}{1 - \min(\rho, 0.9)} \|\Delta x_k\|_\infty > 10^{-7}\,\text{V}$.

### 3.3 Per-Call vs. Cumulative Cost Gating
Never gate Chord-Newton on cumulative `STATdecompTime > 1.5 * (STATloadTime + STATsolveTime)`: once Chord-Newton reduces `STATdecompTime` by 10×, the cumulative gate trips and disables Chord-Newton mid-simulation! Always gate on **per-call averages**:
```c
double avg_fac  = ckt->CKTstat->STATdecompTime / (double)n_fac;
double avg_iter = (ckt->CKTstat->STATloadTime + ckt->CKTstat->STATsolveTime) / (double)n_slv;
if (n_fac >= 2 && avg_fac > 2.0 * avg_iter && avg_fac > 1.0e-4) ...
```
Also never double-apply `LoadGmin_CSC`: `niiter.c` tracks `chord_gmin_loaded` so fallback `SMPluFac`/`SMPreorder` skips `KLUloadDiagGmin = 1` when `SMPkluTryChordSolve` already loaded `Gmin`.

### 3.4 BSIM4 Quiet-Device Bypass Current-Tolerance Bound
Bypassing a BSIM4 device during `MODEINITFLOAT` purely on $|\Delta V| \le 10^{-7}\,\text{V}$ causes infinite 202-iteration nonconvergence stalls: in saturation/subthreshold transitions, $g_m \approx 5\times 10^{-4}\,\text{S} \implies g_m \Delta V \approx 5\times 10^{-11}\,\text{A} > \text{abstol} = 10^{-12}\,\text{A}$, so `BSIM4convTest` repeatedly flags `CKTnoncon++` while `BSIM4load` never updates `CKTstate0[BSIM4vgs]`.
- **Invariant**: Bypass ONLY when all of the following hold:
  1. Same transient `(CKTtime, CKTag[0])` and `MODEINITFLOAT` (`!(CKTmode & (MODEINITPRED|MODEINITTRAN|MODEINITJCT|MODEINITFIX|MODEINITSMSIG|MODETRANOP))`).
  2. All terminal nodes satisfy `dNode == dNodePrime`, `sNode == sNodePrime`, `bNode == bNodePrime`, `gNodeExt == gNodePrime`.
  3. $|\Delta V_{ds}|, |\Delta V_{gs}|, |\Delta V_{bs}| \le 10^{-9}\,\text{V}$.
  4. Linearized drain and bulk current deltas are strictly $\le 0.2 \times (\text{reltol}|I| + \text{abstol})$.

### 3.5 KLU `Rs` Permutation & Stiff Switching Cliffs (Deck C)
- In `klu_solve.c`, `Numeric->Rs` is **already permuted** by `Pnum` at the end of `klu_refactor.c`. Scale `X[k] = B[Pnum[k]] / Rs[k]` (NOT `Rs[Pnum[k]]`).
- On stiff switching circuits with fast diode reverse recovery (`Deck C`, 800 V/µs edges over 195k steps), even 0.5–40 ULP changes (e.g., `Az[p] * (1.0/Rs)` vs `Az[p] / Rs`, or polynomial `exp` in `VDMOSload`/`DIOload`) can flip 1 out of 45,238 borderline step rejections and shift a switching edge by ~1 ns (tripping vertical pointwise $10^{-4}\,\text{V}$ checks). Keep `klu_refactor`, `klu_solve`, `VDMOSload`, and `DIOload` strictly bit-exact with respect to IEEE-754 rounding.

---

## 4. Profiling Attribution (Before vs. After)

See raw extracts in [`results/profiles/`](../results/profiles/).

- **Deck A (19,500 BSIM4 MOSFETs)**:
  - *Before (`sample_before_deck_a.txt`)*: `BSIM4LoadOMP` (2,318), `BSIM4LoadRhsMat` (1,048 — **serial wall**), `exp`+`log`+`DYLD-STUB` (776), `CKTterr` (237), `BSIM4convTest` (208).
  - *After (`sample_after_deck_a16.txt`, 16T)*: `BSIM4LoadRhsMat` = **0**, `DYLD-STUB$$exp`/`log` = **0**, lock-free CSR gather (`BSIM4load.omp_outlined`) = 226 across 16 threads.
- **Deck B (5,000-node 3D RC Mesh)**:
  - *Before (`sample_before_deck_b.txt`)*: `klu_refactor` (3,375 — 89.7% of runtime), `klu_lsolve`+`klu_usolve`+`klu_scale` (150).
  - *After (`sample_after_deck_b.txt`)*: `klu_refactor` = **364** (9.3× sample reduction, 15.90× `tranlutime` speedup), `SMPkluTryChordSolve` = **65** (4.3%).

---

## 5. Next High-Leverage Tracks for Future Agents

1. **Deck A → sub-1.0 s**:
   - Pack hot read-only BSIM4 instance/size-dependent parameters (`pParam` + terminal node indices + `state0` offsets) into a true contiguous SoA array (`~256 B/device` instead of chasing ~2 KB `BSIM4instance` + `pParam` pointers) and vectorize the inner `BSIM4LoadOMP` channel/capacitance math 2-wide with ARM64 NEON FP64 (`float64x2_t`).
   - Replace `pow()` calls inside `BSIM4jctCapStd` (198 samples) with inlined `< 1 ULP` FP64 `exp(b * log(a))` or specialized `sqrt`/`cbrt`.
   - Parallelize `CAPload`/`CAPtrunc` for large CMOS arrays when `CAPInstCount >= 512`.
2. **Deck B → sub-2.0 s**:
   - In `SMPkluTryChordSolve`, fuse Phase 1 (NEON perturbation scan) and Phase 3 (residual SpMV) into a single pass over `Ax_fac`/`Ax_curr` for dirty columns, cutting memory bandwidth in half.
   - Explore adaptive per-circuit `tau_ag` / slot-spacing calibration so 24 slots partition `log(ag0)` uniformly across the circuit's observed timestep range.
3. **Deck C (Stiff Switching, currently 1.06× bit-exact)**:
   - Pre-compile a **static bit-exact KLU refactor scatter schedule** per `Numeric` (storing direct `(src_p -> dst_offx_or_x)` index arrays once in `klu_factor`) to remove `Pinv[Ai[p]] - k1` and `if (newrow < 0 && poff < nzoff)` branch mispredictions from `klu_refactor.c` while keeping exact `Az[p] / Rs[oldrow]` and `X[i] / ukk` IEEE-754 rounding.
   - Vectorize/flatten `VDMOSload`, `DIOload`, and `RESload` linked-list traversals into contiguous arrays (zero numerical change).
   - Investigate multi-rate / latency-exploiting partitioning across the 24 weakly-coupled buck phases (coupled only via `vin`/`vout`).
4. **Why Metal GPU Was Not Used Here (and When It Would Win)**:
   - Apple Silicon Metal GPUs lack native FP64 ALU pipelines; FP32 BSIM4 fails $10^{-5}\,\text{V}$ accuracy on subthreshold/charge-integration subtractions, and per-iteration command-buffer sync (~50–150 µs) eats the gain at 19.5k devices.
   - Metal becomes attractive at **100k–1M+ devices** using FP64-emulated double-double kernels or FP32 Jacobian preconditioners paired with CPU FP64 residual verification over `MTLResourceStorageModeShared` unified memory.
