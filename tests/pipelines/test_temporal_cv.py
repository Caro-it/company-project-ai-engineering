"""La validación cruzada temporal preserva el orden cronológico y no tiene fuga."""

import numpy as np
import pandas as pd
import pytest

from evaluate_sales_model import N_SPLITS, VAL_MONTHS, fit_on_history, temporal_folds
from sales_forecast import FEATURES, build_features, load_sales, recursive_forecast, split_train_test


@pytest.fixture(scope="module")
def train():
    train, _ = split_train_test(load_sales())
    return train


@pytest.fixture(scope="module")
def folds(train):
    return list(temporal_folds(train))


def test_at_least_five_folds(folds):
    assert len(folds) == N_SPLITS >= 5


def test_each_fold_preserves_chronological_order(train, folds):
    months = train["month"].to_numpy()
    for tr_idx, va_idx in folds:
        # Sin barajar: índices contiguos y crecientes dentro de cada bloque.
        assert np.array_equal(tr_idx, np.arange(tr_idx[0], tr_idx[-1] + 1))
        assert np.array_equal(va_idx, np.arange(va_idx[0], va_idx[-1] + 1))
        assert (np.diff(months[tr_idx]) > np.timedelta64(0)).all()
        assert (np.diff(months[va_idx]) > np.timedelta64(0)).all()
        # Todo el entrenamiento del fold es anterior a su validación.
        assert months[tr_idx].max() < months[va_idx].min()
        assert len(va_idx) == VAL_MONTHS


def test_later_folds_never_come_before_earlier_folds(folds):
    """Ningún índice de un fold posterior aparece antes que uno de un fold anterior."""
    for (tr_a, va_a), (tr_b, va_b) in zip(folds, folds[1:]):
        assert va_b.min() > va_a.max()
        assert tr_b.max() >= tr_a.max()  # ventana expansiva hacia delante


def test_folds_never_touch_test_period(train, folds):
    for tr_idx, va_idx in folds:
        assert train.iloc[np.concatenate([tr_idx, va_idx])]["month"].max() < pd.Timestamp("2024-01-01")


def test_unsorted_input_is_rejected(train):
    with pytest.raises(ValueError):
        list(temporal_folds(train.sample(frac=1, random_state=0)))


def test_no_lag_leakage_from_validation_into_fold(train, folds):
    """Alterar los valores reales de validación no cambia ni las features de
    entrenamiento del fold ni las predicciones de validación."""
    tr_idx, va_idx = folds[-1]
    tr_part, va_part = train.iloc[tr_idx], train.iloc[va_idx]
    tampered = va_part.copy()
    tampered["revenue_usd"] *= 3

    model, feats = fit_on_history(tr_part)
    assert feats["month"].max() < va_part["month"].min()
    pd.testing.assert_frame_equal(
        build_features(tr_part)[FEATURES], build_features(train.iloc[tr_idx])[FEATURES]
    )

    p_real = recursive_forecast(model, tr_part, va_part, with_band=False)["pred_usd"]
    p_tamp = recursive_forecast(model, tr_part, tampered, with_band=False)["pred_usd"]
    pd.testing.assert_series_equal(p_real, p_tamp)
