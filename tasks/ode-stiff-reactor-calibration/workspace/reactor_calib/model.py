from typing import Mapping, Sequence
import numpy as np

REACTOR_VOLUME_L = 50.0
RHO_G_PER_L = 1000.0
CP_J_PER_G_K = 4.184
RHO_CP = RHO_G_PER_L * CP_J_PER_G_K
DELTA_H1_J_MOL = -65000.0
DELTA_H2_J_MOL = -25000.0
GAS_CONST_R = 8.314462618
T_REF_K = 350.0
EA2_FIXED_J_MOL = 58000.0


def _arrhenius(k_ref: float, ea: float, temp_val: float) -> float:
    exponent = -(ea / GAS_CONST_R) * ((1.0 / temp_val) - (1.0 / T_REF_K))
    exponent = float(np.clip(exponent, -60.0, 60.0))
    return k_ref * float(np.exp(exponent))


def simulate_cstr(
    t_eval: np.ndarray,
    initial_state_c: Sequence[float],
    operating: Mapping[str, float],
    params: Mapping[str, float],
) -> np.ndarray:
    """Integrate CSTR trajectories using fixed-step forward Euler."""
    t_grid = np.asarray(t_eval, dtype=float)
    dt = 0.25

    q_flow = float(operating["flow_lpm"])
    c_a_in = float(operating["c_a_in"])
    t_in = float(operating["t_in_c"])
    t_jacket = float(operating["t_jacket_c"])

    k1_ref = float(params["k1_ref"])
    ea1 = float(params["ea1"])
    k2_ref = float(params["k2_ref"])
    ua = float(params["ua"])

    state = np.array(initial_state_c, dtype=float)
    out = np.zeros((len(t_grid), 4), dtype=float)
    out[0] = state

    t_curr = float(t_grid[0])
    for idx in range(1, len(t_grid)):
        t_target = float(t_grid[idx])
        while t_curr < t_target - 1e-12:
            h = min(dt, t_target - t_curr)
            c_a, c_b, c_c, temp = state

            k1 = _arrhenius(k1_ref, ea1, temp)
            k2 = _arrhenius(k2_ref, EA2_FIXED_J_MOL, temp)
            r1 = k1 * c_a
            r2 = k2 * c_b

            dc_a = (q_flow / REACTOR_VOLUME_L) * (c_a_in - c_a) - r1
            dc_b = -(q_flow / REACTOR_VOLUME_L) * c_b + r1 - r2
            dc_c = -(q_flow / REACTOR_VOLUME_L) * c_c + r2
            dtemp = (
                (q_flow / REACTOR_VOLUME_L) * (t_in - temp)
                + (DELTA_H1_J_MOL * r1 + DELTA_H2_J_MOL * r2) / RHO_CP
                + (ua / (RHO_CP * REACTOR_VOLUME_L)) * (t_jacket - temp)
            )

            state = state + h * np.array([dc_a, dc_b, dc_c, dtemp], dtype=float)
            t_curr += h
        out[idx] = state

    return out
