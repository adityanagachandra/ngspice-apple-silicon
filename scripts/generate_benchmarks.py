#!/usr/bin/env python3
"""Generate 3 realistic transient SPICE benchmark decks stressing distinct bottlenecks."""
import os
import sys

OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
os.makedirs(OUT_DIR, exist_ok=True)

BSIM4_MODELS = """
* Realistic 90nm-class BSIM4v4.8.2 NMOS/PMOS models (VDD=1.2V)
.model nch nmos level=54 version=4.8.2
+ toxe=2.0e-9 toxp=1.6e-9 toxm=2.0e-9 epsrox=3.9
+ vth0=0.32 k1=0.4 k2=0.01 u0=0.045 vsat=1.2e5
+ rdsw=180 minv=0.05 voff=-0.10 nfactor=1.5
+ cgso=1.5e-10 cgdo=1.5e-10 cj=1.0e-3 cjsw=2.0e-10
+ lint=1.0e-8 xl=0.0 xw=0.0 capmod=2 mobmod=0

.model pch pmos level=54 version=4.8.2
+ toxe=2.1e-9 toxp=1.7e-9 toxm=2.1e-9 epsrox=3.9
+ vth0=-0.34 k1=0.42 k2=0.01 u0=0.018 vsat=1.0e5
+ rdsw=240 minv=0.05 voff=-0.10 nfactor=1.5
+ cgso=1.5e-10 cgdo=1.5e-10 cj=1.0e-3 cjsw=2.0e-10
+ lint=1.0e-8 xl=0.0 xw=0.0 capmod=2 mobmod=0
"""

def gen_deck_a(n_chains=600, stages=15, tstep="10p", tstop="2.5n"):
    """
    Deck A: Device-Load Bound (BSIM4 CMOS array).
    n_chains * stages * 2 = 12,000 BSIM4 transistors in active switching
    CMOS ring oscillators & inverter-tree chains driven by staggered clocks
    plus SRAM-like cross-coupled latch stages.
    """
    lines = []
    lines.append("* Deck A: Device-Load Bound - Large BSIM4 CMOS Switching Array")
    lines.append(".options klu method=trap reltol=1e-3 abstol=1e-12 vntol=1e-6")
    lines.append(BSIM4_MODELS)
    lines.append("Vdd vdd 0 1.2")
    lines.append("Vss vss 0 0.0")
    # 4 staggered clock sources with different frequencies/phases
    lines.append("Vclk0 clk0 0 PULSE(0 1.2 50p 30p 30p 220p 500p)")
    lines.append("Vclk1 clk1 0 PULSE(0 1.2 120p 35p 35p 280p 630p)")
    lines.append("Vclk2 clk2 0 PULSE(0 1.2 190p 25p 25p 170p 410p)")
    lines.append("Vclk3 clk3 0 PULSE(0 1.2 260p 40p 40p 310p 710p)")

    n_mos = 0
    for c in range(n_chains):
        clk = f"clk{c % 4}"
        # Slightly varied widths so device sizing/load varies across array
        wn = 0.24 + 0.02 * (c % 5)
        wp = 2.0 * wn
        # First stage driven by clock (or NAND-like gated input)
        prev = clk
        for s in range(stages):
            out = f"n_{c}_{s}"
            lines.append(f"Mn_{c}_{s} {out} {prev} vss vss nch W={wn:.2f}u L=0.09u AD=0.06p AS=0.06p PD=0.8u PS=0.8u")
            lines.append(f"Mp_{c}_{s} {out} {prev} vdd vdd pch W={wp:.2f}u L=0.09u AD=0.12p AS=0.12p PD=1.2u PS=1.2u")
            n_mos += 2
            # Add small load cap on every 3rd stage
            if s % 3 == 2:
                cf = 2.0 + (c % 4) * 0.5
                lines.append(f"C_{c}_{s} {out} 0 {cf:.1f}f")
            prev = out
        # Add a cross-coupled 6T-style latch / weak feedback buffer at the end of every 2nd chain
        if c % 2 == 0:
            q = f"q_{c}"
            qb = f"qb_{c}"
            en = f"clk{(c + 1) % 4}"
            lines.append(f"Mpg1_{c} {prev} {en} {q} vss nch W=0.22u L=0.09u AD=0.05p AS=0.05p PD=0.7u PS=0.7u")
            lines.append(f"Mn1_{c} {q} {qb} vss vss nch W=0.28u L=0.09u AD=0.06p AS=0.06p PD=0.8u PS=0.8u")
            lines.append(f"Mp1_{c} {q} {qb} vdd vdd pch W=0.24u L=0.09u AD=0.06p AS=0.06p PD=0.8u PS=0.8u")
            lines.append(f"Mn2_{c} {qb} {q} vss vss nch W=0.28u L=0.09u AD=0.06p AS=0.06p PD=0.8u PS=0.8u")
            lines.append(f"Mp2_{c} {qb} {q} vdd vdd pch W=0.24u L=0.09u AD=0.06p AS=0.06p PD=0.8u PS=0.8u")
            lines.append(f"Cq_{c} {q} 0 3f")
            lines.append(f"Cqb_{c} {qb} 0 3f")
            n_mos += 5

    # Pick 12 representative nodes across chains and latches
    probes = [
        f"v(n_0_{stages-1})", f"v(n_1_{stages-1})", f"v(n_2_{stages-1})", f"v(n_3_{stages-1})",
        f"v(n_{n_chains//4}_{stages//2})", f"v(n_{n_chains//2}_{stages-1})",
        f"v(n_{3*n_chains//4}_{stages//2})", f"v(n_{n_chains-1}_{stages-1})",
        "v(q_0)", "v(qb_0)", f"v(q_{(n_chains//2)//2*2})", f"v(qb_{(n_chains//2)//2*2})"
    ]
    probe_str = " ".join(probes)
    lines.append(".control")
    lines.append("set wr_vecnames")
    lines.append("set wr_singlescale")
    lines.append(f"tran {tstep} {tstop}")
    lines.append("rusage all")
    lines.append(f"wrdata $OUTFILE {probe_str}")
    lines.append("quit")
    lines.append(".endc")
    lines.append(".end")
    path = os.path.join(OUT_DIR, "deck_a_bsim4.cir")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Generated {path}: {n_mos} BSIM4 MOSFETs")


def gen_deck_b(nx=50, ny=50, layers=2, tstep="20p", tstop="3.5n"):
    """
    Deck B: Matrix-Solve Bound (Dense 2-layer 3D RC Power-Grid Mesh with nonlinear loads).
    nx * ny * layers = 16,200 nodes with horizontal, vertical, via, and diagonal coupling R/C
    plus nonlinear diode/MOSFET current-sink taps so LU factorization & triangular solve dominate.
    """
    lines = []
    lines.append("* Deck B: Matrix-Solve Bound - 2-Layer 3D RC Power-Grid Mesh + Nonlinear Taps")
    lines.append(".options klu method=trap reltol=1e-3 abstol=1e-12 vntol=1e-6")
    lines.append(".model dclamp D(Is=1e-14 N=1.05 Rs=0.5 Cjo=5p)")
    lines.append("Vdd vdd 0 1.2")
    lines.append("Vdrv0 drv0 0 PULSE(0 1.2 100p 50p 50p 400p 1.0n)")
    lines.append("Vdrv1 drv1 0 PULSE(0 1.2 350p 60p 60p 500p 1.3n)")

    # Build 2-layer mesh: layer 0 (M1) and layer 1 (M2) with vias
    for l in range(layers):
        r_h = 2.0 if l == 0 else 0.8
        r_v = 0.8 if l == 0 else 2.0
        c_gnd = 50e-15 if l == 0 else 30e-15
        for y in range(ny):
            for x in range(nx):
                n = f"g_{l}_{x}_{y}"
                # Ground decap
                lines.append(f"C_{l}_{x}_{y} {n} 0 {c_gnd:.2e}")
                # Horizontal resistor
                if x + 1 < nx:
                    lines.append(f"Rh_{l}_{x}_{y} {n} g_{l}_{x+1}_{y} {r_h}")
                # Vertical resistor
                if y + 1 < ny:
                    lines.append(f"Rv_{l}_{x}_{y} {n} g_{l}_{x}_{y+1} {r_v}")
                # Diagonal cross-coupling every 3rd node to increase matrix density
                if (x + y) % 3 == 0 and x + 1 < nx and y + 1 < ny:
                    lines.append(f"Rd_{l}_{x}_{y} {n} g_{l}_{x+1}_{y+1} 5.0")
                # Inter-layer via every 2nd node
                if l == 0 and (x % 2 == 0 and y % 2 == 0):
                    lines.append(f"Rvia_{x}_{y} {n} g_1_{x}_{y} 0.5")

    # Connect VDD pads on top layer perimeter & periodic bumps
    pad_idx = 0
    for y in range(0, ny, 10):
        for x in range(0, nx, 10):
            lines.append(f"Rpad_{pad_idx} vdd g_1_{x}_{y} 0.5")
            pad_idx += 1

    # Add nonlinear switching current sinks & clamp diodes on bottom layer
    tap_idx = 0
    for y in range(5, ny, 9):
        for x in range(5, nx, 9):
            n = f"g_0_{x}_{y}"
            # Pulsed current sink + nonlinear diode clamp
            delay = 100 + ((x * 7 + y * 13) % 400)
            per = 800 + ((x + y) % 5) * 150
            lines.append(f"Isink_{tap_idx} {n} 0 PULSE(2m 120m {delay}p 40p 40p {per//3}p {per}p)")
            lines.append(f"Dtap_{tap_idx} {n} 0 dclamp")
            tap_idx += 1

    # 12 probe nodes across grid layers and positions
    probes = [
        f"v(g_0_{nx//4}_{ny//4})", f"v(g_0_{nx//2}_{ny//2})", f"v(g_0_{3*nx//4}_{3*ny//4})",
        f"v(g_0_{nx//4}_{3*ny//4})", f"v(g_0_{3*nx//4}_{ny//4})", f"v(g_0_{nx//2}_{ny//5})",
        f"v(g_1_{nx//4}_{ny//4})", f"v(g_1_{nx//2}_{ny//2})", f"v(g_1_{3*nx//4}_{3*ny//4})",
        f"v(g_1_{nx//4}_{3*ny//4})", f"v(g_1_{3*nx//4}_{ny//4})", f"v(g_1_{nx//2}_{4*ny//5})"
    ]
    probe_str = " ".join(probes)
    lines.append(".control")
    lines.append("set wr_vecnames")
    lines.append("set wr_singlescale")
    lines.append(f"tran {tstep} {tstop}")
    lines.append("rusage all")
    lines.append(f"wrdata $OUTFILE {probe_str}")
    lines.append("quit")
    lines.append(".endc")
    lines.append(".end")
    path = os.path.join(OUT_DIR, "deck_b_rc_mesh.cir")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Generated {path}: {nx*ny*layers} mesh nodes, {tap_idx} nonlinear taps")


def gen_deck_c(n_phases=24, tstep="5n", tstop="200u"):
    """
    Deck C: Nonlinearity / Stiff Transient - Multi-Phase Interleaved Synchronous Buck Converter
    with sharp PWM switching, nonlinear power MOSFETs (VDMOS) + freewheeling diodes + LC filter
    + RC snubbers + shared output bus with nonlinear switching load steps.
    """
    lines = []
    lines.append("* Deck C: Stiff Nonlinear Transient - 16-Phase Synchronous Buck Converter")
    lines.append(".options klu method=trap reltol=1e-3 abstol=1e-12 vntol=1e-6")
    lines.append(".model sw_nmos VDMOS(Rg=2.0 Vto=2.2 Rd=15m Rs=5m Rb=10m Kp=12 Cgdmax=400p Cgdmin=40p Cgs=800p Cjo=500p Is=1e-11)")
    lines.append(".model dfast D(Is=2e-9 N=1.15 Rs=0.04 Cjo=300p Tt=15n Bv=60)")
    lines.append("Vin vin 0 12.0")
    lines.append("Cbus vin 0 220u")
    # Shared output rail
    lines.append("Cout vout 0 470u IC=3.3")
    lines.append("Rload_base vout 0 1.5")
    # Periodic load step via pulsed MOSFET sink
    lines.append("Vload_drv ldrv 0 PULSE(0 10 40u 100n 100n 60u 120u)")
    lines.append("Rldrv ldrv lgate 5")
    lines.append("Mload vout_sw lgate 0 sw_nmos")
    lines.append("Rload_step vout vout_sw 0.5")

    period_us = 2.0  # 500 kHz switching
    for p in range(n_phases):
        td = (p / n_phases) * period_us
        # High-side and low-side non-overlapping PWM gate drives
        # High-side gate referenced to sw node via floating VCVS/PULSE
        lines.append(f"Vgh_{p} gh_src_{p} sw_{p} PULSE(0 10 {td:.4f}u 15n 15n 0.55u {period_us:.4f}u)")
        lines.append(f"Rgh_{p} gh_src_{p} gh_{p} 4.7")
        lines.append(f"Mhs_{p} vin gh_{p} sw_{p} sw_nmos")
        # Low-side synchronous FET with deadtime
        td_ls = td + 0.60
        lines.append(f"Vgl_{p} gl_src_{p} 0 PULSE(0 10 {td_ls:.4f}u 15n 15n 1.32u {period_us:.4f}u)")
        lines.append(f"Rgl_{p} gl_src_{p} gl_{p} 4.7")
        lines.append(f"Mls_{p} sw_{p} gl_{p} 0 sw_nmos")
        # Freewheeling Schottky + snubber + output inductor
        lines.append(f"Dfw_{p} 0 sw_{p} dfast")
        lines.append(f"Rsnub_{p} sw_{p} snub_{p} 10")
        lines.append(f"Csnub_{p} snub_{p} 0 1.5n")
        lines.append(f"L_{p} sw_{p} lout_{p} 2.2u IC=1.0")
        lines.append(f"Rind_{p} lout_{p} vout 0.025")

    probes = [
        "v(vout)", "v(vout_sw)",
        "v(sw_0)", "v(sw_4)", "v(sw_8)", "v(sw_12)",
        "v(lout_0)", "v(lout_4)", "v(lout_8)", "v(lout_12)",
        "v(snub_0)", "v(snub_8)"
    ]
    probe_str = " ".join(probes)
    lines.append(".control")
    lines.append("set wr_vecnames")
    lines.append("set wr_singlescale")
    lines.append(f"tran {tstep} {tstop} uic")
    lines.append("rusage all")
    lines.append(f"wrdata $OUTFILE {probe_str}")
    lines.append("quit")
    lines.append(".endc")
    lines.append(".end")
    path = os.path.join(OUT_DIR, "deck_c_stiff.cir")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Generated {path}: {n_phases}-phase stiff buck converter")


if __name__ == "__main__":
    gen_deck_a()
    gen_deck_b()
    gen_deck_c()
