# Evaluación técnica del modelo de predicción de ventas — Nexova

**Ticket:** evaluación formal antes de pasar el modelo a staging
**Modelo evaluado:** Random Forest de `scripts/sales_forecast.py` (predice el ratio interanual `revenue_usd / revenue_usd(t-12)` de la fila `consolidated` y lo reconstruye en USD), sin cambios respecto al proyecto anterior.
**Script de evaluación:** `uv run python scripts/evaluate_sales_model.py`
**Datos:** `data/raw/nexova_sales.csv`, solo el set de **entrenamiento** (2016-01 a 2023-12). El set de prueba 2024-2025 no se usa en esta evaluación, para no contaminarlo.

> **Diagnóstico en una frase:** el modelo tiene **overfitting moderado** (varianza alta por los pocos meses disponibles): el error de validación es ~3 veces el de entrenamiento y la curva de validación aún no ha convergido. La acción correctiva recomendada es **regularizar los árboles** (`max_depth` 6 → 4, `min_samples_leaf` 2 → 4), no añadir complejidad.

---

## 1. Metodología

### 1.1 Validación cruzada temporal

- `TimeSeriesSplit(n_splits=5, test_size=12)` sobre los 96 meses de entrenamiento: cada fold entrena con todo lo anterior y valida el **año siguiente completo** (12 meses, que siempre incluyen un agosto y un enero-febrero).
- **Sin barajar:** se comprueba en código (`temporal_folds`) y en test que los índices de cada bloque son contiguos y crecientes, que todo el entrenamiento es anterior a la validación y que la entrada debe estar ordenada por `month` (si no, lanza error).
- **Sin fuga de lags/rolling entre folds:**
  - Las features (`yoy_lag_12`, `ratio_lag1_lag13`, `ratio_lag12_roll12`, `contracts_lag_12`, `acv_lag_12`, calendario) se recalculan **en cada fold solo con su histórico de entrenamiento**, nunca sobre la serie completa.
  - Los 12 meses de validación se predicen de forma **recursiva**: cada predicción alimenta los lags del mes siguiente. Los valores reales de validación solo se usan para medir el error. Así un `lag_1` o una media rodante de un mes de validación no puede ver ningún valor real del propio fold.
  - El test `test_no_lag_leakage_from_validation_into_fold` multiplica por 3 los ingresos reales de validación y comprueba que ni las features de entrenamiento ni las predicciones cambian.

| Fold | Entrena | Valida | Meses útiles tras lags |
|---|---|---|---|
| 1 | 2016-01 → 2018-12 | 2019 | 12 |
| 2 | 2016-01 → 2019-12 | 2020 | 24 |
| 3 | 2016-01 → 2020-12 | 2021 | 36 |
| 4 | 2016-01 → 2021-12 | 2022 | 48 |
| 5 | 2016-01 → 2022-12 | 2023 | 60 |

(Los primeros 24 meses de cada fold se pierden porque `yoy_lag_12` necesita `lag_24`.)

### 1.2 Curva de aprendizaje

`sklearn.model_selection.learning_curve` no sirve aquí: baraja o submuestrea sin respetar la ventana temporal y no recalcula los lags. Se implementó una curva temporal propia (`learning_curve_temporal`):

- Validación **fija**: 2023 (últimos 12 meses del set de entrenamiento).
- Tamaños de entrenamiento: 36, 48, 60, 72 y 84 meses, siempre los **inmediatamente anteriores** a 2023 (ventana contigua, sin huecos).
- Imagen: [`learning_curve.png`](learning_curve.png) (izquierda: curva de aprendizaje; derecha: error por fold de la validación cruzada).

---

## 2. Resultados

### 2.1 Validación cruzada (5 folds) — media ± desviación estándar

| Métrica | Entrenamiento | Validación |
|---|---|---|
| **RMSE** (USD) | 13.126 ± 1.862 | **39.599 ± 11.109** |
| RMSE (% del ingreso medio mensual) | 1,58 % | **4,81 % ± 1,57 %** |
| **MAE** (USD) | 10.679 ± 1.489 | 32.369 ± 9.264 |
| MAE (% del ingreso medio mensual) | — | 3,93 % ± 1,31 % |
| Sesgo (predicción − real, USD) | — | −8.146 ± 23.939 |
| Línea base estacional ingenua (RMSE, USD) | — | 54.076 ± 16.951 |

Detalle por fold: [`cv_results.csv`](cv_results.csv). Resumen completo: [`cv_summary.json`](cv_summary.json).

| Fold | Valida | RMSE train | RMSE val | RMSE baseline | Error en agosto |
|---|---|---|---|---|---|
| 1 | 2019 | 10.104 | 58.711 | 60.082 | +3.942 (+1 %) |
| 2 | 2020 | 13.533 | 31.954 | 38.106 | +13.923 (+2 %) |
| 3 | 2021 | 12.765 | 36.587 | 65.692 | **−83.092 (−12 %)** |
| 4 | 2022 | 14.553 | 31.827 | 34.251 | +15.963 (+2 %) |
| 5 | 2023 | 14.677 | 38.915 | 72.249 | **+82.840 (+12 %)** |

### 2.2 Curva de aprendizaje (validación = 2023)

| Meses de entrenamiento (útiles) | RMSE train | RMSE val | MAE train | MAE val |
|---|---|---|---|---|
| 36 (12) | 19.070 | 58.181 | 14.203 | 52.644 |
| 48 (24) | 16.423 | 45.860 | 12.033 | 35.234 |
| 60 (36) | 16.034 | 43.800 | 11.975 | 38.672 |
| 72 (48) | 14.948 | 40.289 | 11.677 | 32.484 |
| 84 (60) | 14.677 | 38.915 | 11.836 | 31.972 |

![Curva de aprendizaje](learning_curve.png)

---

## 3. Elección de la métrica principal: RMSE

Se calcularon MAE y RMSE para entrenamiento y validación. **La métrica principal es el RMSE**, con el MAE como métrica de apoyo para comunicar.

Justificación según el BRIEFING de Nexova (`docs/sales-forecast/CONTEXT-nexova-sales.es.md`):

1. **Lo caro para Nexova son los errores grandes, no los pequeños.** Laura (CEO) necesita distinguir con confianza un mes flojo esperado (agosto, −15 % a −25 %) de una caída anómala que merezca atención inmediata. Un error de ±1 % no cambia ninguna decisión; un error de ±12 % en un agosto (como en los folds 3 y 5, ~83.000 USD) puede hacer que una caída real pase por "agosto normal" o que un agosto normal dispare una alarma. El RMSE eleva al cuadrado los errores y penaliza justo esos fallos grandes; el MAE los diluye en la media.
2. **Coherencia con el KPI que ya pide el BRIEFING:** Finanzas pide el MSE en USD² y como % del ingreso medio mensual. El RMSE es la raíz de ese MSE: la misma métrica, pero en USD, que Marcos y Laura pueden leer sin traducción ("el error típico es de ~40.000 USD al mes, un 4,8 % del ingreso").
3. **El MAE se mantiene como apoyo:** responde a "¿cuánto fallamos en un mes normal?" (~32.000 USD, 3,9 %). La relación RMSE/MAE en validación es 1,23: hay meses con errores bastante mayores que la media, y casi todos son agostos.

**Sobrestimar vs. subestimar:** el BRIEFING no indica explícitamente que uno de los dos errores sea más caro, por eso se elige una métrica simétrica. Se reporta además el sesgo: −8.146 ± 23.939 USD, es decir, una ligera tendencia a subestimar que no es significativa (la desviación entre folds es tres veces mayor que la media), y los dos errores grandes de agosto van en sentidos opuestos (−12 % y +12 %).

---

## 4. Diagnóstico: **overfitting moderado**

**Evidencia a favor del overfitting:**

1. **Brecha amplia y persistente entre curvas.** En la validación cruzada el RMSE de validación es **3,02 veces** el de entrenamiento (39.599 vs 13.126 USD). En la curva de aprendizaje la brecha baja de 39.000 a 24.000 USD al crecer los datos, pero no se cierra.
2. **El modelo ajusta el entrenamiento por debajo del ruido del propio dataset.** Según el BRIEFING, los meses fluctúan ±5 % de forma aleatoria alrededor de la tendencia, y la caída de agosto varía al azar entre 15 % y 25 %. Un error de entrenamiento del **1,58 %** está claramente por debajo de ese ruido: los árboles están memorizando parte de la variación aleatoria.
3. **La validación sigue bajando con más datos** (58.181 → 38.915 USD de 36 a 84 meses) mientras el entrenamiento se mantiene casi plano (~15.000–19.000 USD): es el patrón típico de alta varianza, no de un techo de capacidad.
4. **Inestabilidad entre folds.** La desviación estándar del RMSE de validación (±11.109 USD) es ~28 % de la media. El peor fold es el 1 (solo 12 filas útiles para entrenar, 58.711 USD); los folds 2–5 están entre 31.827 y 38.915 USD.

**Por qué no es underfitting:** el error de entrenamiento es bajo y el modelo supera a la línea base estacional ingenua ("cada mes = mismo mes del año anterior") en todos los folds, con un RMSE de validación un ~27 % menor de media (39.599 vs 54.076 USD). El modelo sí captura la tendencia y la estacionalidad.

**Por qué no lo damos por "bien ajustado":** las curvas no convergen a un error bajo y cercano; la brecha de ×3 y un ajuste por debajo del nivel de ruido no son compatibles con un buen ajuste.

**Matiz importante:** una parte del error de validación es irreducible con estas features. Los dos errores más grandes (folds 3 y 5, ±12 % en agosto) vienen de que la profundidad de la caída de agosto es aleatoria (15–25 %) y el modelo solo la conoce por el agosto del año anterior. Ningún ajuste de complejidad del modelo puede predecir ese azar.

---

## 5. Estabilidad del desempeño

- Con **≥ 4 años** de historia (folds 2–5) el RMSE de validación es estable: 31.827–38.915 USD (≈ 3,8 %–4,3 % del ingreso medio de su año).
- Con **solo 3 años** (fold 1) el error casi se duplica (58.711 USD, 7,6 %). En producción, el modelo no debería reentrenarse con ventanas cortas: debe usar siempre todo el histórico disponible.
- El modelo de producción se entrena con 8 años, por encima de cualquier fold, así que su desempeño esperado está en la parte estable de la curva.

---

## 6. Acción correctiva propuesta

**Acción:** regularizar el Random Forest en `make_model()` de `scripts/sales_forecast.py`:

| Hiperparámetro | Actual | Propuesto |
|---|---|---|
| `max_depth` | 6 | **4** |
| `min_samples_leaf` | 2 | **4** |

**Causa raíz que ataca:** con solo 60–72 filas de entrenamiento útiles, árboles de profundidad 6 con hojas de 2 muestras pueden aislar meses casi individuales y aprender su ruido aleatorio (±5 %). Hojas de al menos 4 meses obligan a cada predicción a promediar varios meses parecidos, que es lo que se quiere con un patrón estacional repetido.

**Comprobada con el mismo protocolo de validación cruzada** (`corrective_action_check` en `cv_summary.json`, detalle en `cv_results_regularized.csv`):

| Métrica (5 folds) | Actual | Regularizado | Cambio |
|---|---|---|---|
| RMSE train | 13.126 | 19.224 | sube: deja de memorizar el ruido |
| RMSE validación | 39.599 ± 11.109 | **38.662 ± 10.159** | −2,4 % media, −8,5 % desviación |
| RMSE val (% ingreso) | 4,81 % | 4,69 % | — |
| Brecha val / train | ×3,02 | **×2,01** | se reduce un tercio |

La mejora en validación es pequeña pero va en la dirección correcta en las dos cosas que pide el ticket: **menos sobreajuste** (brecha de ×3 a ×2) y **más estabilidad** entre folds, sin perder precisión.

**Lo que no se recomienda, y por qué:**

- **Aumentar la complejidad** (más profundidad, más features, pasar a boosting sin regularizar): empeoraría la varianza, que es el problema diagnosticado.
- **"Añadir más datos"** como acción principal: la curva indica que ayudaría, pero no hay más histórico (el dataset empieza en 2016-01). Lo que sí se puede hacer es reentrenar cada año para que la ventana crezca sola.
- **Perseguir el error de agosto con el modelo:** la profundidad de la caída es aleatoria. Mejor tratarlo en el uso: para agosto, mostrar a Finanzas el rango P10-P90 que ya genera `sales_forecast.py` en lugar de solo el punto central, y considerar "caída anómala" solo lo que quede por debajo de P10.

**Siguiente paso:** aplicar el cambio en `make_model()` en un PR aparte, volver a ejecutar `scripts/evaluate_sales_model.py` y `scripts/sales_forecast.py`, y confirmar que la validación cruzada mantiene una brecha ≤ ×2 antes de promover el modelo a staging. El set de prueba 2024-2025 solo se debe mirar al final, una vez fijados los hiperparámetros.

---

## 7. Reproducibilidad y pruebas

```bash
uv run python scripts/evaluate_sales_model.py   # genera todo lo de data/eval/
uv run pytest tests/pipelines                   # 11 tests (5 del split + 6 de la validación temporal)
```

`tests/pipelines/test_temporal_cv.py` comprueba:

- que hay al menos 5 folds;
- que en cada fold los índices son contiguos y crecientes y el entrenamiento es anterior a la validación;
- que ningún índice de un fold posterior aparece antes que uno de un fold anterior;
- que ningún fold toca el periodo de prueba 2024-2025;
- que una entrada desordenada se rechaza;
- que alterar los valores reales de validación no cambia las features ni las predicciones (sin fuga de lags).

Semilla fija: `random_state=42` (igual que el dataset y el modelo original).
