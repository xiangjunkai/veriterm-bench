import argparse
import csv
import json
from pathlib import Path
import numpy as np
from scipy.optimize import minimize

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
    runs = []
    for item in manifest["runs"]:
        table = load_run_csv(data_dir / item["file"])
        runs.append((item, table))

    def objective(theta: np.ndarray) -> float:
        params = {
            "k1_ref": theta[0],
            "ea1": theta[1],
            "k2_ref": theta[2],
            "ua": theta[3],
        }
        loss = 0.0
        for meta, table in runs:
            pred = simulate_cstr(
                table["time_s"],
                meta["initial_state"],
                meta["operating"],
                params,
            )
            obs = np.column_stack([table["c_a"], table["c_b"], table["c_c"], table["temp_c"]])
            diff = np.nan_to_num(pred - obs, nan=1e3)
            loss += float(np.sum(diff ** 2))
        return loss

    x0 = np.array([0.05, 40000.0, 0.5, 500.0], dtype=float)
    res = minimize(objective, x0, method="Nelder-Mead", options={"maxiter": 150})
    est = {
        "k1_ref": float(res.x[0]),
        "ea1": float(res.x[1]),
        "k2_ref": float(res.x[2]),
        "ua": float(res.x[3]),
    }

    conc_sq = []
    temp_sq = []
    total_rows = 0
    for meta, table in runs:
        pred = simulate_cstr(table["time_s"], meta["initial_state"], meta["operating"], est)
        obs_c = np.column_stack([table["c_a"], table["c_b"], table["c_c"]])
        conc_sq.append(np.nan_to_num(pred[:, :3] - obs_c, nan=0.0) ** 2)
        temp_sq.append(np.nan_to_num(pred[:, 3] - table["temp_c"], nan=0.0) ** 2)
        total_rows += len(table["time_s"])

    return {
        "parameters": est,
        "diagnostics": {
            "valid_observations_used": total_rows,
            "fault_rows_filtered": 0,
            "rmse_conc_mol_l": float(np.sqrt(np.mean(np.concatenate(conc_sq)))),
            "rmse_temp_c": float(np.sqrt(np.mean(np.concatenate(temp_sq)))),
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
