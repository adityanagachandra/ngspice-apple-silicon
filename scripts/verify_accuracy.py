#!/usr/bin/env python3
"""Gate 1 Numerical Accuracy Verification: interpolate opt waveforms onto golden time grid."""
import sys
import numpy as np

def verify(golden_path, opt_path, max_abs_tol=1e-4, rel_rms_tol=1e-4):
    with open(golden_path) as f:
        hdr_g = f.readline().strip().split()
    with open(opt_path) as f:
        hdr_o = f.readline().strip().split()
    assert hdr_g == hdr_o, f"Header mismatch: {hdr_g} vs {hdr_o}"

    g = np.loadtxt(golden_path, skiprows=1)
    o = np.loadtxt(opt_path, skiprows=1)

    if np.any(~np.isfinite(o)):
        print("FAIL: NaN or Inf detected in opt output!")
        return False

    tg, vg = g[:, 0], g[:, 1:]
    to, vo = o[:, 0], o[:, 1:]

    # Check time range coverage
    t_start = max(tg[0], to[0])
    t_end = min(tg[-1], to[-1])
    assert abs(tg[-1] - to[-1]) <= 1e-9 * max(1.0, abs(tg[-1])), \
        f"End time mismatch: golden={tg[-1]}, opt={to[-1]}"

    # Common uniform + golden grid inside [t_start, t_end]
    mask = (tg >= t_start) & (tg <= t_end)
    t_grid = tg[mask]
    vg_grid = vg[mask]

    # Deduplicate monotonic time if ngspice emitted duplicate timepoints
    _, idx_o = np.unique(to, return_index=True)
    to_u = to[idx_o]
    vo_u = vo[idx_o]

    max_abs_all = 0.0
    max_rms_all = 0.0
    worst_node_abs = ""
    worst_node_rms = ""

    for c in range(vg.shape[1]):
        vo_interp = np.interp(t_grid, to_u, vo_u[:, c])
        diff = vo_interp - vg_grid[:, c]
        abs_err = float(np.max(np.abs(diff)))
        norm_g = float(np.linalg.norm(vg_grid[:, c]))
        rms_err = float(np.linalg.norm(diff) / max(norm_g, 1e-12))
        if abs_err > max_abs_all:
            max_abs_all = abs_err
            worst_node_abs = hdr_g[c + 1]
        if rms_err > max_rms_all:
            max_rms_all = rms_err
            worst_node_rms = hdr_g[c + 1]

    passed = (max_abs_all <= max_abs_tol) and (max_rms_all <= rel_rms_tol)
    status = "PASS" if passed else "FAIL"
    print(f"[{status}] {opt_path}")
    print(f"  Nodes checked : {vg.shape[1]} (golden pts={len(tg)}, opt pts={len(to)})")
    print(f"  Max Abs Error : {max_abs_all:.3e} V  (worst: {worst_node_abs}, limit: {max_abs_tol:.1e} V)")
    print(f"  Max Rel RMS   : {max_rms_all:.3e}    (worst: {worst_node_rms}, limit: {rel_rms_tol:.1e})")
    return passed

if __name__ == "__main__":
    ok = verify(sys.argv[1], sys.argv[2])
    sys.exit(0 if ok else 1)
