"""
Evaluación formal del modelo de predicción de ventas de Nexova antes de staging.

Ticket del tech lead: "Evaluación técnica formal del modelo de pronóstico".
Modelo evaluado: el Random Forest de scripts/sales_forecast.py (sin cambios),
que predice el ratio interanual (revenue / revenue de hace 12 meses).

Uso (desde la raíz del monorepo):
    uv run python scripts/evaluate_sales_model.py

Salidas en data/eval/:
    - cv_results.csv           MAE / RMSE de entrenamiento y validación por fold
    - cv_summary.json          media ± desviación estándar entre folds
    - learning_curve.csv       datos de la curva de aprendizaje
    - learning_curve.png       curva de aprendizaje (entrenamiento vs validación)
    - evaluation_report.md     se redacta a partir de estos resultados

---------------------------------------------------------------------------
CÓMO SE EVITA LA FUGA DE INFORMACIÓN ENTRE FOLDS
---------------------------------------------------------------------------
1. Solo se usa el set de ENTRENAMIENTO del proyecto anterior (2016-2023).
   El set de prueba 2024-2025 no se toca en esta evaluación.
2. TimeSeriesSplit (sin barajar) parte esos 96 meses en folds cuyo bloque de
   validación son 12 meses consecutivos posteriores a todo su entrenamiento.
3. En cada fold las features de lag/rolling se recalculan SOLO con el
   histórico del bloque de entrenamiento del fold (build_features(train_fold)),
   nunca sobre la serie completa.
4. El bloque de validación se predice con recursive_forecast(): mes a mes,
   alimentando los lags con las propias predicciones. Los valores reales de
   validación solo se usan para calcular el error, nunca como entrada.
   Así un lag_1 o un rolling de un mes de validación no puede "asomarse" a un
   valor real del propio fold (ni de uno futuro). Lo verifica un test.
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from sales_forecast import (
    FEATURES,
    SEED,
    TARGET,
    build_features,
    load_sales,
    make_model,
    recursive_forecast,
    split_train_test,
)

ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "data" / "eval"

N_SPLITS = 5
VAL_MONTHS = 12  # cada fold valida un año completo (incluye un agosto y un ene-feb)
MIN_HISTORY_MONTHS = 24  # lag_24 necesita 2 años de historia para la primera fila útil


# ---------------------------------------------------------------------------
# 1. Validación cruzada temporal
# ---------------------------------------------------------------------------
def make_time_series_cv(n_splits: int = N_SPLITS, val_months: int = VAL_MONTHS) -> TimeSeriesSplit:
    """TimeSeriesSplit con bloques de validación de 12 meses. No baraja nunca."""
    return TimeSeriesSplit(n_splits=n_splits, test_size=val_months)


def temporal_folds(train: pd.DataFrame, n_splits: int = N_SPLITS, val_months: int = VAL_MONTHS):
    """Genera (train_idx, val_idx) sobre `train` ordenado por mes.

    Comprueba explícitamente que el orden cronológico se preserva: índices
    contiguos y crecientes, y todo el entrenamiento anterior a la validación.
    """
    if not train["month"].is_monotonic_increasing:
        raise ValueError("El set debe estar ordenado cronológicamente antes de partirlo")
    for tr_idx, va_idx in make_time_series_cv(n_splits, val_months).split(train):
        assert np.all(np.diff(tr_idx) == 1) and np.all(np.diff(va_idx) == 1), "fold no contiguo"
        assert tr_idx.max() < va_idx.min(), "el entrenamiento del fold invade la validación"
        if len(tr_idx) < MIN_HISTORY_MONTHS + 12:
            raise ValueError(f"Fold con solo {len(tr_idx)} meses de entrenamiento: demasiado corto para los lags")
        yield tr_idx, va_idx


def make_regularized_model() -> Pipeline:
    """Acción correctiva propuesta: mismo Random Forest, árboles menos profundos
    y hojas más grandes (max_depth 6 -> 4, min_samples_leaf 2 -> 4)."""
    return Pipeline(
        [
            ("scaler", StandardScaler()),
            (
                "rf",
                RandomForestRegressor(n_estimators=500, max_depth=4, min_samples_leaf=4, random_state=SEED, n_jobs=-1),
            ),
        ]
    )


def fit_on_history(history: pd.DataFrame, model_factory=make_model):
    """Entrena el modelo con features calculadas SOLO sobre `history`."""
    feats = build_features(history).dropna(subset=FEATURES + [TARGET])
    model = model_factory().fit(feats[FEATURES], feats[TARGET])
    return model, feats


def in_sample_predictions(model, feats: pd.DataFrame) -> np.ndarray:
    """Predicción en USD sobre las filas de entrenamiento (ratio * lag_12)."""
    return model.predict(feats[FEATURES]) * feats["lag_12"].to_numpy()


def evaluate_fold(train_part: pd.DataFrame, val_part: pd.DataFrame, model_factory=make_model) -> dict:
    model, feats = fit_on_history(train_part, model_factory)
    y_tr, p_tr = feats["revenue_usd"].to_numpy(), in_sample_predictions(model, feats)

    fc = recursive_forecast(model, train_part, val_part, with_band=False)
    y_va, p_va = val_part["revenue_usd"].to_numpy(), fc["pred_usd"].to_numpy()
    # Línea base: "cada mes = mismo mes del último año de entrenamiento".
    naive = train_part["revenue_usd"].to_numpy()[-VAL_MONTHS:]
    is_aug = val_part["month"].dt.month.to_numpy() == 8

    return {
        "train_from": f"{train_part['month'].min():%Y-%m}",
        "train_to": f"{train_part['month'].max():%Y-%m}",
        "val_from": f"{val_part['month'].min():%Y-%m}",
        "val_to": f"{val_part['month'].max():%Y-%m}",
        "train_months": len(train_part),
        "train_rows_after_lags": len(feats),
        "mae_train": mean_absolute_error(y_tr, p_tr),
        "rmse_train": float(np.sqrt(mean_squared_error(y_tr, p_tr))),
        "mae_val": mean_absolute_error(y_va, p_va),
        "rmse_val": float(np.sqrt(mean_squared_error(y_va, p_va))),
        # Sesgo con signo: >0 el modelo sobreestima, <0 subestima.
        "bias_val": float(np.mean(p_va - y_va)),
        "max_abs_error_val": float(np.max(np.abs(p_va - y_va))),
        "mean_revenue_val": float(y_va.mean()),
        "rmse_val_seasonal_naive": float(np.sqrt(mean_squared_error(y_va, naive))),
        "august_error_val": float((p_va - y_va)[is_aug][0]),
        "august_error_pct_val": float(100 * ((p_va - y_va) / y_va)[is_aug][0]),
    }


def run_cross_validation(train: pd.DataFrame, model_factory=make_model) -> pd.DataFrame:
    rows = []
    for k, (tr_idx, va_idx) in enumerate(temporal_folds(train), start=1):
        res = evaluate_fold(train.iloc[tr_idx], train.iloc[va_idx], model_factory)
        rows.append({"fold": k, **res})
    return pd.DataFrame(rows)


def summarize(cv: pd.DataFrame) -> dict:
    out = {}
    for col in ["mae_train", "rmse_train", "mae_val", "rmse_val", "bias_val", "rmse_val_seasonal_naive"]:
        out[col] = {"mean": round(float(cv[col].mean()), 2), "std": round(float(cv[col].std(ddof=1)), 2)}
    mean_rev = cv["mean_revenue_val"].mean()
    for col in ["mae_val", "rmse_val"]:
        pct = 100 * cv[col] / cv["mean_revenue_val"]
        out[f"{col}_pct_of_mean_revenue"] = {"mean": round(float(pct.mean()), 2), "std": round(float(pct.std(ddof=1)), 2)}
    out["rmse_train_pct_of_mean_revenue"] = round(100 * float(cv["rmse_train"].mean()) / mean_rev, 2)
    out["rmse_over_mae_val"] = round(float((cv["rmse_val"] / cv["mae_val"]).mean()), 3)
    out["gap_rmse_val_over_train"] = round(float(cv["rmse_val"].mean() / cv["rmse_train"].mean()), 2)
    out["n_folds"] = int(len(cv))
    out["seed"] = SEED
    return out


# ---------------------------------------------------------------------------
# 2. Curva de aprendizaje temporal
# ---------------------------------------------------------------------------
def learning_curve_temporal(train: pd.DataFrame, sizes=(36, 48, 60, 72, 84)) -> pd.DataFrame:
    """Error de entrenamiento y validación según crece el histórico de entrenamiento.

    No se usa sklearn.model_selection.learning_curve porque baraja / no
    recalcula los lags por tamaño. Aquí la validación es fija (los últimos 12
    meses del set de entrenamiento, 2023) y cada tamaño N usa los N meses
    INMEDIATAMENTE anteriores a la validación: ventana contigua, sin huecos
    y sin mirar el futuro. El set de prueba 2024-2025 no se toca.
    """
    val = train.iloc[-VAL_MONTHS:]
    pool = train.iloc[:-VAL_MONTHS]
    rows = []
    for n in sizes:
        if n > len(pool):
            continue
        part = pool.iloc[-n:]
        res = evaluate_fold(part, val)
        rows.append(
            {
                "train_months": n,
                "train_rows_after_lags": res["train_rows_after_lags"],
                "mae_train": res["mae_train"],
                "rmse_train": res["rmse_train"],
                "mae_val": res["mae_val"],
                "rmse_val": res["rmse_val"],
            }
        )
    return pd.DataFrame(rows)


def plot_learning_curve(lc: pd.DataFrame, cv: pd.DataFrame, path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))

    ax = axes[0]
    x = lc["train_rows_after_lags"]
    ax.plot(x, lc["rmse_train"] / 1e3, "o-", color="#2563eb", label="RMSE entrenamiento")
    ax.plot(x, lc["rmse_val"] / 1e3, "s-", color="#dc2626", label="RMSE validación (2023)")
    ax.plot(x, lc["mae_train"] / 1e3, "o--", color="#2563eb", alpha=0.5, label="MAE entrenamiento")
    ax.plot(x, lc["mae_val"] / 1e3, "s--", color="#dc2626", alpha=0.5, label="MAE validación (2023)")
    ax.set_title("Curva de aprendizaje (validación fija = 2023)")
    ax.set_xlabel("Meses usados para entrenar (tras descartar los 24 de arranque de lags)")
    ax.set_ylabel("Error (miles de USD)")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)

    ax = axes[1]
    x = cv["train_rows_after_lags"]
    ax.plot(x, cv["rmse_train"] / 1e3, "o-", color="#2563eb", label="RMSE entrenamiento")
    ax.plot(x, cv["rmse_val"] / 1e3, "s-", color="#dc2626", label="RMSE validación")
    for _, r in cv.iterrows():
        ax.annotate(r["val_from"][:4], (r["train_rows_after_lags"], r["rmse_val"] / 1e3), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8)
    ax.set_title("TimeSeriesSplit (5 folds, validación = año siguiente)")
    ax.set_xlabel("Meses usados para entrenar en el fold")
    ax.set_ylabel("RMSE (miles de USD)")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)

    fig.suptitle("Nexova — Evaluación del modelo de ventas (Random Forest sobre ratio interanual)")
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


# ---------------------------------------------------------------------------
def main() -> dict:
    np.random.seed(SEED)
    EVAL_DIR.mkdir(parents=True, exist_ok=True)

    df = load_sales()
    train, _test = split_train_test(df)  # 2024-2025 queda fuera de la evaluación

    cv = run_cross_validation(train)
    summary = summarize(cv)
    lc = learning_curve_temporal(train)
    summary["learning_curve"] = lc.round(2).to_dict(orient="records")

    # Comprobación de la acción correctiva con exactamente el mismo protocolo.
    cv_reg = run_cross_validation(train, make_regularized_model)
    summary["corrective_action_check"] = {
        "config": "max_depth=4, min_samples_leaf=4 (actual: max_depth=6, min_samples_leaf=2)",
        **{k: v for k, v in summarize(cv_reg).items() if k not in ("n_folds", "seed")},
    }
    cv_reg.round(2).to_csv(EVAL_DIR / "cv_results_regularized.csv", index=False)

    cv.round(2).to_csv(EVAL_DIR / "cv_results.csv", index=False)
    lc.round(2).to_csv(EVAL_DIR / "learning_curve.csv", index=False)
    (EVAL_DIR / "cv_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    plot_learning_curve(lc, cv, EVAL_DIR / "learning_curve.png")

    print(cv.round(0).to_string(index=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    main()
