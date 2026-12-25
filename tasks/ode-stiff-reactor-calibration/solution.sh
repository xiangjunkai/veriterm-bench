#!/usr/bin/env bash
set -euo pipefail

cat << 'EOF' > reactor_calib/model.py
from typing import Mapping, Sequence
import numpy as np
from scipy.integrate import solve_ivp

REACTOR_VOLUME_L = 50.0
RHO_G_PER_L = 1000.0
CP_J_PER_G_K = 4.184
RHO_CP = RHO_G_PER_L * CP_J_PER_G_K
DELTA_H1_J_MOL = -65000.0
DELTA_H2_J_MOL = -25000.0
GAS_CONST_R = 8.314462618
T_REF_K = 350.0
EA2_FIXED_J_MOL = 58000.0
KELVIN_OFFSET = 273.15


def _arrhenius(k_ref: float, ea: float, temp_k: float) -> float:
    safe_temp_k = max(temp_k, 150.0)
    exponent = -(ea / GAS_CONST_R) * ((1.0 / safe_temp_k) - (1.0 / T_REF_K))
    exponent = float(np.clip(exponent, -80.0, 80.0))
    return k_ref * float(np.exp(exponent))


def simulate_cstr(
    t_eval: np.ndarray,
    initial_state_c: Sequence[float],
    operating: Mapping[str, float],
    params: Mapping[str, float],
) -> np.ndarray:
    """Integrate stiff non-isothermal CSTR equations with implicit Radau IIA."""
    t_grid = np.asarray(t_eval, dtype=float)
    if t_grid.ndim != 1 or len(t_grid) == 0:
        raise ValueError("t_eval must be a non-empty 1D array")

    q_l_per_s = float(operating["flow_lpm"]) / 60.0
    inv_tau = q_l_per_s / REACTOR_VOLUME_L
    c_a_in = float(operating["c_a_in"])
    t_in_k = float(operating["t_in_c"]) + KELVIN_OFFSET
    t_jacket_k = float(operating["t_jacket_c"]) + KELVIN_OFFSET

    k1_ref = float(params["k1_ref"])
    ea1 = float(params["ea1"])
    k2_ref = float(params["k2_ref"])
    ua = float(params["ua"])
    cool_coeff = ua / (RHO_CP * REACTOR_VOLUME_L)

    y0 = np.array(
        [
            float(initial_state_c[0]),
            float(initial_state_c[1]),
            float(initial_state_c[2]),
            float(initial_state_c[3]) + KELVIN_OFFSET,
        ],
        dtype=float,
    )

    if len(t_grid) == 1:
        res = y0.copy()
        res[3] -= KELVIN_OFFSET
        return res.reshape(1, 4)

    def rhs(_t: float, y: np.ndarray) -> np.ndarray:
        c_a, c_b, c_c, temp_k = y
        k1 = _arrhenius(k1_ref, ea1, temp_k)
        k2 = _arrhenius(k2_ref, EA2_FIXED_J_MOL, temp_k)
        r1 = k1 * c_a
        r2 = k2 * c_b

        dc_a = inv_tau * (c_a_in - c_a) - r1
        dc_b = -inv_tau * c_b + r1 - r2
        dc_c = -inv_tau * c_c + r2
        heat_gen = ((-DELTA_H1_J_MOL) * r1 + (-DELTA_H2_J_MOL) * r2) / RHO_CP
        dtemp_k = inv_tau * (t_in_k - temp_k) + heat_gen + cool_coeff * (t_jacket_k - temp_k)
        return np.array([dc_a, dc_b, dc_c, dtemp_k], dtype=float)

    sol = solve_ivp(
        rhs,
        t_span=(float(t_grid[0]), float(t_grid[-1])),
        y0=y0,
        method="Radau",
        t_eval=t_grid,
        rtol=1e-9,
        atol=1e-11,
    )
    if not sol.success:
        raise RuntimeError(f"CSTR ODE solver failed: {sol.message}")

    out = sol.y.T.copy()
    out[:, 3] -= KELVIN_OFFSET
    return out
EOF

cat << 'EOF' > reactor_calib/calibrate.py
import argparse
import csv
import json
from pathlib import Path
import numpy as np
from scipy.optimize import least_squares

from reactor_calib.model import simulate_cstr


def load_run_csv(csv_path: Path) -> dict[str, np.ndarray]:
    cols = {"time_s": [], "c_a": [], "c_b": [], "c_c": [], "temp_c": [], "quality_flag": []}
    with csv_path.open("r", encoding="utf-8") as fp:
        reader = csv.DictReader(fp)
        for row in reader:
            cols["time_s"].append(float(row["time_s"]))
            cols["c_a"].append(float(row["c_a"]))
            cols["c_b"].append(float(row["c_b"]))
            cols["c_c"].append(float(row["c_c"]))
            cols["temp_c"].append(float(row["temp_c"]))
            cols["quality_flag"].append(int(row["quality_flag"]))
    return {k: np.asarray(v) for k, v in cols.items()}


def calibrate_parameters(data_dir: Path) -> dict:
    manifest = json.loads((data_dir / "runs_manifest.json").read_text(encoding="utf-8"))
    sigma_c = float(manifest.get("noise_std", {}).get("conc_mol_l", 0.015))
    sigma_t = float(manifest.get("noise_std", {}).get("temp_c", 0.25))

    runs = []
    valid_total = 0
    fault_total = 0
    for item in manifest["runs"]:
        table = load_run_csv(data_dir / item["file"])
        mask = table["quality_flag"] == 0
        valid_total += int(np.sum(mask))
        fault_total += int(np.sum(~mask))
        runs.append((item, table, mask))

    # Optimize in log-space for positive scale-invariant conditioning
    lower = np.log([1e-3, 1.0e4, 1e-2, 50.0])
    upper = np.log([5.0, 1.5e5, 20.0, 1.5e4])
    x0 = np.log([0.10, 6.0e4, 1.0, 1000.0])

    def residuals(log_theta: np.ndarray) -> np.ndarray:
        theta = np.exp(log_theta)
        params = {
            "k1_ref": float(theta[0]),
            "ea1": float(theta[1]),
            "k2_ref": float(theta[2]),
            "ua": float(theta[3]),
        }
        chunks = []
        for meta, table, mask in runs:
            pred = simulate_cstr(
                table["time_s"],
                meta["initial_state"],
                meta["operating"],
                params,
            )
            obs_c = np.column_stack([table["c_a"][mask], table["c_b"][mask], table["c_c"][mask]])
            res_c = (pred[mask, :3] - obs_c).ravel() / sigma_c
            res_t = (pred[mask, 3] - table["temp_c"][mask]) / sigma_t
            chunks.append(res_c)
            chunks.append(res_t)
        return np.concatenate(chunks)

    fit = least_squares(residuals, x0, bounds=(lower, upper), method="trf", ftol=1e-10, xtol=1e-10, gtol=1e-10)
    if not fit.success:
        raise RuntimeError(f"Calibration failed to converge: {fit.message}")

    theta_hat = np.exp(fit.x)
    est = {
        "k1_ref": float(theta_hat[0]),
        "ea1": float(theta_hat[1]),
        "k2_ref": float(theta_hat[2]),
        "ua": float(theta_hat[3]),
    }

    conc_err_sq = []
    temp_err_sq = []
    for meta, table, mask in runs:
        pred = simulate_cstr(table["time_s"], meta["initial_state"], meta["operating"], est)
        obs_c = np.column_stack([table["c_a"][mask], table["c_b"][mask], table["c_c"][mask]])
        conc_err_sq.append((pred[mask, :3] - obs_c).ravel() ** 2)
        temp_err_sq.append((pred[mask, 3] - table["temp_c"][mask]) ** 2)

    return {
        "parameters": est,
        "diagnostics": {
            "valid_observations_used": valid_total,
            "fault_rows_filtered": fault_total,
            "rmse_conc_mol_l": float(np.sqrt(np.mean(np.concatenate(conc_err_sq)))),
            "rmse_temp_c": float(np.sqrt(np.mean(np.concatenate(temp_err_sq)))),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate non-isothermal CSTR kinetics.")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    result = calibrate_parameters(args.data_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
EOF

PY_BIN="${VERITERM_PYTHON:-python3}"
"$PY_BIN" -m reactor_calib.calibrate --data-dir ./data --output ./output/calibration.json
