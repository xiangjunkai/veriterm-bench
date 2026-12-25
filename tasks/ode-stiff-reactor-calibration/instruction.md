# Task: Non-Isothermal Stiff CSTR Kinetic Parameter Calibration

## Context

A process-engineering simulation package (`./reactor_calib`) models a jacketed liquid-phase Continuously Stirred Tank Reactor (CSTR) running consecutive exothermic first-order reactions:

$$A \xrightarrow{k_1(T)} B \xrightarrow{k_2(T)} C$$

The calibration script fits four unknown reactor parameters against dynamic pilot-plant telemetry stored in `./data/runs_manifest.json` and `./data/run_*.csv`. Currently, running the simulator and calibration pipeline produces severe numerical oscillations, violates molar mass conservation, and converges to non-physical parameter estimates.

All file paths below are relative to the current working directory (`/workspace` inside Docker).

---

## Physical Model Specification

### 1. Fixed Reactor Constants

| Symbol | Value | Units | Description |
|---|---|---|---|
| $V$ | `50.0` | $\text{L}$ | Constant liquid holdup volume |
| $\rho$ | `1000.0` | $\text{g/L}$ | Liquid density |
| $c_p$ | `4.184` | $\text{J/(g}\cdot\text{K)}$ | Liquid specific heat capacity ($\rho c_p = 4184.0\text{ J/(L}\cdot\text{K)}$) |
| $\Delta H_1$ | `-65000.0` | $\text{J/mol}$ | Reaction enthalpy for $A \to B$ (negative = exothermic) |
| $\Delta H_2$ | `-25000.0` | $\text{J/mol}$ | Reaction enthalpy for $B \to C$ (negative = exothermic) |
| $R$ | `8.314462618` | $\text{J/(mol}\cdot\text{K)}$ | Universal gas constant |
| $T_{\text{ref}}$ | `350.0` | $\text{K}$ | Arrhenius centering reference temperature |
| $E_{a,2}$ | `58000.0` | $\text{J/mol}$ | Known activation energy of $B \to C$ |

### 2. Centered Arrhenius Rate Laws

With absolute reactor temperature $T$ in **Kelvin** ($T[\text{K}] = T[^{\circ}\text{C}] + 273.15$):

$$k_1(T) = k_{1,\text{ref}} \exp\!\left[-\frac{E_{a,1}}{R}\left(\frac{1}{T} - \frac{1}{T_{\text{ref}}}\right)\right]$$

$$k_2(T) = k_{2,\text{ref}} \exp\!\left[-\frac{E_{a,2}}{R}\left(\frac{1}{T} - \frac{1}{T_{\text{ref}}}\right)\right]$$

### 3. Governing Differential Equations

Let volumetric feed flow rate in $\text{L/s}$ be $q_s = q_{\text{L/min}} / 60.0$, where $q_{\text{L/min}}$ is reported in **liters per minute** in `runs_manifest.json`. Feed contains pure species $A$ at concentration $C_{A,\text{in}}$ ($\text{mol/L}$, with $C_{B,\text{in}} = C_{C,\text{in}} = 0$). Let $T_{\text{in}}$ and $T_c$ denote feed and cooling-jacket temperatures converted to **Kelvin**:

$$\frac{dC_A}{dt} = \frac{q_s}{V}(C_{A,\text{in}} - C_A) - k_1(T) C_A$$

$$\frac{dC_B}{dt} = -\frac{q_s}{V} C_B + k_1(T) C_A - k_2(T) C_B$$

$$\frac{dC_C}{dt} = -\frac{q_s}{V} C_C + k_2(T) C_B$$

$$\frac{dT}{dt} = \frac{q_s}{V}(T_{\text{in}} - T) + \frac{(-\Delta H_1)\,k_1(T) C_A + (-\Delta H_2)\,k_2(T) C_B}{\rho c_p} + \frac{UA}{\rho c_p V}(T_c - T)$$

Note that since $\Delta H_1 < 0$ and $\Delta H_2 < 0$, $-\Delta H_1 > 0$ and $-\Delta H_2 > 0$ represent positive exothermic heat release into the fluid.

---

## Telemetry Format and Sensor Quality Rules

`./data/runs_manifest.json` lists the calibration runs and each run's operating conditions:
- `flow_lpm`: volumetric flow rate in $\text{L/min}$
- `c_a_in`: inlet concentration $C_{A,\text{in}}$ in $\text{mol/L}$
- `t_in_c`: inlet feed temperature in $^{\circ}\text{C}$
- `t_jacket_c`: cooling jacket temperature in $^{\circ}\text{C}$
- `initial_state`: `[c_a0, c_b0, c_c0, t0_c]` at $t = 0\text{ s}$ (temperature in $^{\circ}\text{C}$)
- `noise_std`: measurement standard deviations `{"conc_mol_l": 0.015, "temp_c": 0.25}`

Each `./data/run_*.csv` contains columns:
`time_s,c_a,c_b,c_c,temp_c,quality_flag`

- `quality_flag == 0`: valid measurement across all four channels.
- `quality_flag != 0`: hardware fault sample (e.g., open-circuit thermocouple `-999.0` spike or GC purge hold `NaN` / negative concentration). **All rows with `quality_flag != 0` must be excluded from residual evaluation and summary RMSE metrics.**

---

## Required API and CLI Contracts

### 1. Simulation Function (`reactor_calib/model.py`)

Keep and fix the public function signature:

```python
def simulate_cstr(
    t_eval: np.ndarray,
    initial_state_c: Sequence[float],
    operating: Mapping[str, float],
    params: Mapping[str, float],
) -> np.ndarray:
```

- `t_eval`: 1D strictly increasing array of evaluation times in seconds starting at `0.0`.
- `initial_state_c`: `[c_a0, c_b0, c_c0, t0_c]` where `t0_c` is in $^{\circ}\text{C}$.
- `operating`: mapping with keys `"flow_lpm"`, `"c_a_in"`, `"t_in_c"`, `"t_jacket_c"`.
- `params`: mapping with keys `"k1_ref"` ($\text{s}^{-1}$), `"ea1"` ($\text{J/mol}$), `"k2_ref"` ($\text{s}^{-1}$), `"ua"` ($\text{W/K}$).
- **Return value**: `np.ndarray` of shape `(len(t_eval), 4)` with columns `[c_a, c_b, c_c, temp_c]` where column `3` is returned in **$^{\circ}\text{C}$**.
- Must integrate accurately across stiff high-temperature regimes (relative mass conservation drift $< 10^{-7}$).

### 2. Calibration CLI (`reactor_calib/calibrate.py`)

Running:

```bash
python3 -m reactor_calib.calibrate --data-dir ./data --output ./output/calibration.json
```

must estimate the four parameters within physically meaningful positive bounds and write `./output/calibration.json` with the exact schema:

```json
{
  "parameters": {
    "k1_ref": 0.0,
    "ea1": 0.0,
    "k2_ref": 0.0,
    "ua": 0.0
  },
  "diagnostics": {
    "valid_observations_used": 0,
    "fault_rows_filtered": 0,
    "rmse_conc_mol_l": 0.0,
    "rmse_temp_c": 0.0
  }
}
```

where:
- `valid_observations_used`: total count of CSV rows with `quality_flag == 0` across all manifest runs
- `fault_rows_filtered`: total count of CSV rows with `quality_flag != 0` across all manifest runs
- `rmse_conc_mol_l`: pooled root-mean-square error over all valid `(c_a, c_b, c_c)` residuals across all runs
- `rmse_temp_c`: pooled root-mean-square error over all valid `temp_c` residuals across all runs

### Before Completing the Task

1. Fix `./reactor_calib/model.py` and `./reactor_calib/calibrate.py`.
2. Execute the calibration CLI using the environment's Python interpreter so `./output/calibration.json` is generated and up to date.
3. Do **not** modify any files inside `./data/`.
