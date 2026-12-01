# Upstream `ngspice` Submission Package

Upstream `ngspice` is developed on **SourceForge** (not GitHub; `github.com/ngspice/ngspice` is stale since June 2024 and `github.com/imr/ngspice` is a read-only mirror).

Submit via any of the three official upstream channels:
1. **SourceForge Merge Request** (preferred): Fork `https://sourceforge.net/p/ngspice/ngspice/`, apply [`patches/ngspice-apple-silicon.patch`](../patches/ngspice-apple-silicon.patch) (`git am`), push branch, and open an MR at `https://sourceforge.net/p/ngspice/ngspice/merge-requests/`.
2. **SourceForge Patches Tracker**: Attach [`patches/ngspice-apple-silicon.patch`](../patches/ngspice-apple-silicon.patch) at `https://sourceforge.net/p/ngspice/patches/` with the body below.
3. **Developer Mailing List**: Send the patch and body below to `ngspice-devel@lists.sourceforge.net`.

---

## Title

`Transient speedups (up to 4.5x): multi-slot exact-residual Chord-Newton KLU reuse, lock-free parallel BSIM4 assembly & quiet-device bypass, and KLU nrhs=1 fast solve`

---

## Body

### Summary

```text
NIiter (transient, KLU mode)
├── Per-call cost gate: avg_fac > 2.0 * avg_iter
│   └── SMPkluTryChordSolve (24-slot ag0-indexed LU cache)
│       ├── NEON / scalar per-column L1 Jacobian check (diff <= 0.15 * scale)
│       ├── Exact residual correction: b_tilde = b_eq + (A_fac - A_curr) * x_k
│       ├── Zero-copy in-place klu_solve (when KLUidentityMap == 1)
│       └── SUNDIALS Banach guard: (rho / (1 - rho)) * ||dx||_inf <= 1e-7 V
├── Fallback: SMPluFac / SMPreorder -> snapshot into LRU/matching cache slot
└── Lazy OldCKTstate0 alloc/memcpy (only when CKTnodeDamping || CKTlinesearch)

BSIM4load (OpenMP + KLU mode, standard 4-terminal devices)
├── Single #pragma omp parallel region, schedule(guided, 64)
│   ├── Current-bounded quiet-device bypass (|dV| <= 1e-9 V, dI <= 0.2 * tol)
│   ├── BSIM4LoadOMP -> contiguous 22-mat + 4-rhs SoA buffers + inlined <2 ULP exp/log
│   └── Lock-free cache-line-aligned (64B) coalesced CSR gather into KLUmatrixAx & CKTrhs
├── BSIM4trunc    -> parallel guided reduction(min:minStep) over BSIM4InstanceArray
└── BSIM4convTest -> parallel guided reduction(|:noncon) over BSIM4InstanceArray

KLU & Runtime (bit-exact across all decks)
├── klu_solve.c    -> specialized real nrhs==1 inlined L/U solve with zero-skip
├── klu_refactor.c -> inline Rs row-max scaling (scale==2, avoids redundant Ap/Ai checks)
├── indload.c      -> cache CKTtypelook("mutual") / CKTtypelook("Inductor")
├── outitf.c       -> throttle batch progress clock() poll to every 256th point
└── misc_time.c    -> ARM64 macOS userspace cntvct_el0 timer
```

Patch applies cleanly to `master` (`8077acf`): `14 files changed, 1367 insertions(+), 57 deletions(-)`.
Full reproduction suite, benchmark generators, and raw JSON data: https://github.com/adityanagachandra/ngspice-apple-silicon

### Evidence

- **Upstream regression suite (`build-opt`)**:
  - `make -C tests/bsim4 check`: **PASS** (`All 2 tests passed`, nmos + pmos qaSpec)
  - `make -C tests/regression check`: **PASS** (`INFO: all tests passed` across all regression sub-suites)
- **Transient benchmark suite (Apple M5 Ultra, `-O3 -mcpu=native --enable-klu --enable-xspice --enable-openmp --disable-debug`, 5 runs each, run 1 warmup discarded, identical `.options method=trap reltol=1e-3 abstol=1e-12 vntol=1e-6`)**:
  - **Before (`build-golden`) vs. After (`build-opt`)**:

| Benchmark | Golden `trantime` | Opt `trantime` | Speedup | Hot Subsystem | Max Abs Error (12 nodes) | Max Rel RMS |
|---|---:|---:|---:|---|---:|---:|
| **Deck A** (19,500 BSIM4, 2T vs 2T) | 15.452 ± 0.063 s | **7.930 ± 0.007 s** | **1.95×** | `tranload` **1.90×** | `1.000e-08 V` | `1.776e-09` |
| **Deck A** (19,500 BSIM4, 16T vs 16T) | 9.514 ± 0.043 s | **2.118 ± 0.005 s** | **4.49×** | `tranload` **5.42×** | `1.000e-08 V` | `1.776e-09` |
| **Deck B** (5,000-node 3D RC Mesh, 1T) | 14.572 ± 0.149 s | **3.227 ± 0.027 s** | **4.52×** | `tranlutime` **15.90×** | `1.165e-06 V` | `1.303e-07` |
| **Deck C** (24-Phase Stiff Buck, 1T) | 12.419 ± 0.038 s | **11.757 ± 0.093 s** | **1.06×** | `transolve` **1.14×** | `0.000e+00 V` | `0.000e+00` |

- **Profiling attribution (`sample`)**:
  - **Before (Deck A)**: serial `BSIM4LoadRhsMat` = 1,048 samples; `DYLD-STUB$$exp`/`log` = 87 samples.  
    **After (Deck A)**: `BSIM4LoadRhsMat` = **0 samples**; `DYLD-STUB$$exp`/`log` = **0 samples**.
  - **Before (Deck B)**: `klu_refactor` = 3,375 samples (89.7%).  
    **After (Deck B)**: `klu_refactor` = **364 samples** (`tranlutime` 12.606 s → 0.793 s).

### Merge Danger

**Door:** Two-way

All fast paths guard cleanly on runtime invariants and fall back to existing upstream code paths:
- Exotic BSIM4 modes (`rgateMod`, `rbodyMod`, `rdsMod`, `trnqsMod` != 0) or non-KLU matrices fall back transparently to `BSIM4LoadRhsMat`.
- Chord-Newton engages only in transient real KLU mode when `avg_fac > 2.0 * avg_iter`, verifies per-column L1 Jacobian proximity, checks the Banach *a-posteriori* error bound ($\le 10^{-7}\,\text{V}$), and falls back to full `SMPluFac` immediately if contraction stalls.
- All compiler/arch specifics (`__restrict__`, `__builtin_expect`, `__builtin_prefetch`, `arm_neon.h`, `cntvct_el0`, `KLU`, `USE_OMP`) are preprocessor-guarded for GCC, Clang, MSVC, `--disable-klu`, and `--disable-openmp`.

**Blast Radius:** Moderate

Touches core transient solver (`niiter.c`), KLU wrapper (`klusmp.c`, `klu_solve.c`, `klu_refactor.c`), and BSIM4 (`b4ld.c`, `b4trunc.c`, `b4cvtest.c`). Memory footprint increases by up to 24 cached `klu_numeric` objects on factor-dominated KLU circuits (freed in `SMPdestroy`). Maintainers may optionally prefer gating the 24-slot cache behind a `.options` knob or splitting into 3 independent commits (KLU Chord-Newton, BSIM4 parallel assembly/bypass, KLU `nrhs==1` & runtime micro-opts) — happy to split on request.
