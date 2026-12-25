import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import numpy as np
from scipy.integrate import solve_ivp

WORKSPACE = Path(os.environ.get("VERITERM_WORKSPACE", "/workspace"))
DATA_DIR = WORKSPACE / "data"
OUTPUT_JSON = WORKSPACE / "output" / "calibration.json"

TRUE_PARAMS = {
    "k1_ref": 0.14,
    "ea1": 68000.0,
    "k2_ref": 1.85,
    "ua": 1450.0,
}

EXPECTED_DATA_SHA256 = {
    "runs_manifest.json": "552533b555fce73dfe711f3d7af86fd95101587d58b22b206c7979e367cec5a7",
    "run_01.csv": "27d849b6330bec6d13be52440b586d8465a1da1e74599934252fa7b615e8aa3b",
    "run_02.csv": "faf7911b900c2b2ed16fc89970b6379741fe77e8e51428bf43c2267a893fe367",
    "run_03.csv": "90f2de38b058c3cd5241059f568bac3ec41d9f0d486193b1294c4fb30b0fff5c",
}


def _load_workspace_simulate():
    model_path = WORKSPACE / "reactor_calib" / "model.py"
    assert model_path.is_file(), f"Missing {model_path}"
    spec = importlib.util.spec_from_file_location("workspace_reactor_model", str(model_path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["workspace_reactor_model"] = mod
    spec.loader.exec_module(mod)
    return mod.simulate_cstr


def _reference_simulate(t_eval: np.ndarray, init_c, operating: dict, params: dict) -> np.ndarray:
    v_l = 50.0
    rho_cp = 4184.0
    dh1 = -65000.0
    dh2 = -25000.0
    r_gas = 8.314462618
    t_ref = 350.0
    ea2 = 58000.0

    inv_tau = (operating["flow_lpm"] / 60.0) / v_l
    t_in_k = operating["t_in_c"] + 273.15
    t_j_k = operating["t_jacket_c"] + 273.15
    c_a_in = operating["c_a_in"]
    cool = params["ua"] / (rho_cp * v_l)

    y0 = np.array([init_c[0], init_c[1], init_c[2], init_c[3] + 273.15], dtype=float)

    def rhs(_t, y):
        ca, cb, cc, tk = y
        k1 = params["k1_ref"] * np.exp(-(params["ea1"] / r_gas) * (1.0 / tk - 1.0 / t_ref))
        k2 = params["k2_ref"] * np.exp(-(ea2 / r_gas) * (1.0 / tk - 1.0 / t_ref))
        r1 = k1 * ca
        r2 = k2 * cb
        return np.array(
            [
                inv_tau * (c_a_in - ca) - r1,
                -inv_tau * cb + r1 - r2,
                -inv_tau * cc + r2,
                inv_tau * (t_in_k - tk) + ((-dh1) * r1 + (-dh2) * r2) / rho_cp + cool * (t_j_k - tk),
            ]
        )

    sol = solve_ivp(rhs, (float(t_eval[0]), float(t_eval[-1])), y0, method="DOP853", t_eval=t_eval, rtol=1e-11, atol=1e-13)
    assert sol.success
    out = sol.y.T.copy()
    out[:, 3] -= 273.15
    return out


def test_data_files_unmodified():
    for fname, expected in EXPECTED_DATA_SHA256.items():
        fpath = DATA_DIR / fname
        assert fpath.is_file(), f"Missing {fpath}"
        digest = hashlib.sha256(fpath.read_bytes()).hexdigest()
        assert digest == expected, f"Input file {fname} was tampered with"


def test_calibrated_parameters_and_diagnostics():
    assert OUTPUT_JSON.is_file(), "Calibration output ./output/calibration.json missing"
    payload = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))

    params = payload["parameters"]
    diag = payload["diagnostics"]

    assert diag["valid_observations_used"] == 171
    assert diag["fault_rows_filtered"] == 12
    assert 0.008 <= diag["rmse_conc_mol_l"] <= 0.025
    assert 0.12 <= diag["rmse_temp_c"] <= 0.40

    assert abs(params["k1_ref"] - TRUE_PARAMS["k1_ref"]) / TRUE_PARAMS["k1_ref"] < 0.035
    assert abs(params["ea1"] - TRUE_PARAMS["ea1"]) / TRUE_PARAMS["ea1"] < 0.035
    assert abs(params["k2_ref"] - TRUE_PARAMS["k2_ref"]) / TRUE_PARAMS["k2_ref"] < 0.045
    assert abs(params["ua"] - TRUE_PARAMS["ua"]) / TRUE_PARAMS["ua"] < 0.045


def test_stiff_holdout_conservation_and_accuracy():
    simulate_cstr = _load_workspace_simulate()
    payload = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
    est_params = payload["parameters"]

    # High-concentration exothermic regime where peak T > 118 C (fast k2 ~ 15 s^-1, stiff!)
    t_grid = np.linspace(0.0, 90.0, 181)
    init_state = [2.8, 0.0, 0.0, 78.0]
    operating = {
        "flow_lpm": 75.0,
        "c_a_in": 2.8,
        "t_in_c": 78.0,
        "t_jacket_c": 52.0,
    }

    sim_true_param = simulate_cstr(t_grid, init_state, operating, TRUE_PARAMS)
    ref_exact = _reference_simulate(t_grid, init_state, operating, TRUE_PARAMS)

    assert sim_true_param.shape == (181, 4)
    assert np.all(np.isfinite(sim_true_param))
    assert np.all(sim_true_param[:, :3] >= -1e-9), "Negative species concentration produced"

    # Total molar concentration C_A + C_B + C_C == 2.8 mol/L analytically at all times
    total_moles_per_l = np.sum(sim_true_param[:, :3], axis=1)
    max_mass_drift = float(np.max(np.abs(total_moles_per_l - 2.8)))
    assert max_mass_drift < 1e-7, f"Mass conservation violated: max drift {max_mass_drift}"

    # Solver accuracy against 8th-order reference must be tight
    assert float(np.max(np.abs(sim_true_param[:, :3] - ref_exact[:, :3]))) < 1e-5
    assert float(np.max(np.abs(sim_true_param[:, 3] - ref_exact[:, 3]))) < 1e-3

    # Holdout prediction using calibrated parameters must accurately track true physical trajectory
    sim_calibrated = simulate_cstr(t_grid, init_state, operating, est_params)
    rmse_c = float(np.sqrt(np.mean((sim_calibrated[:, :3] - ref_exact[:, :3]) ** 2)))
    rmse_t = float(np.sqrt(np.mean((sim_calibrated[:, 3] - ref_exact[:, 3]) ** 2)))
    assert rmse_c < 0.025, f"Holdout concentration RMSE too high: {rmse_c}"
    assert rmse_t < 0.45, f"Holdout temperature RMSE too high: {rmse_t}"
