"""Eval de recuperación del RAG de Nexova: Recall@3 y afinado de min_score.

Requisitos: colección `nexova_knowledge` cargada (python -m data.process.rag) y la
key de 4Geeks en services/api/.env. Ejecutar desde la raíz del monorepo:

    uv run --project services/api python -m data.eval.recall_at_3

- Recall@3: % de preguntas del dominio cuyo chunk esperado (source_document +
  section) aparece entre los 3 primeros resultados (sin umbral: mide el ranking).
- Barrido de umbrales: para cada min_score, % de preguntas del dominio que
  conservan su chunk correcto y % de preguntas fuera de dominio que se quedan sin
  contexto. Ayuda a elegir RAG_MIN_SCORE.

Escribe el resultado en data/eval/rag-eval-results.json.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from data.pipelines.rag import DEFAULT_MIN_SCORE, _search
from data.process.rag import COLLECTION_NAME, EMBEDDING_MODEL, close_qdrant_client, embed

EVAL_DIR = Path(__file__).resolve().parent
QUERIES_PATH = EVAL_DIR / "test-queries.json"
RESULTS_PATH = EVAL_DIR / "rag-eval-results.json"
TARGET_RECALL = 0.80  # BRIEFING, sección 4
THRESHOLDS = [round(0.20 + 0.05 * i, 2) for i in range(15)]  # 0.20 … 0.90


def _matches(payload: dict, expected: dict) -> bool:
    return (
        payload.get("source_document") == expected["source_document"]
        and payload.get("section") == expected["section"]
    )


def run() -> dict:
    queries = json.loads(QUERIES_PATH.read_text(encoding="utf-8"))["queries"]
    rows = []
    for item in queries:
        hits = _search(embed(item["question"]), 5)
        top = [
            {
                "source_document": h.payload.get("source_document"),
                "section": h.payload.get("section"),
                "score": round(h.score, 4),
            }
            for h in hits
        ]
        expected = item["expected"]
        rank = None
        if expected:
            rank = next((i + 1 for i, h in enumerate(hits) if _matches(h.payload, expected)), None)
        rows.append(
            {
                "id": item["id"],
                "question": item["question"],
                "in_domain": expected is not None,
                "expected_rank": rank,
                "expected_score": top[rank - 1]["score"] if rank else None,
                "top1_score": top[0]["score"] if top else None,
                "top3": top[:3],
            }
        )

    in_domain = [r for r in rows if r["in_domain"]]
    out_domain = [r for r in rows if not r["in_domain"]]
    hits_at_3 = sum(1 for r in in_domain if r["expected_rank"] and r["expected_rank"] <= 3)
    recall = hits_at_3 / len(in_domain)

    sweep = []
    for t in THRESHOLDS:
        kept = sum(1 for r in in_domain if r["expected_rank"] and r["expected_rank"] <= 3 and r["expected_score"] >= t)
        rejected = sum(1 for r in out_domain if (r["top1_score"] or 0) < t)
        sweep.append(
            {
                "min_score": t,
                "recall_at_3_with_threshold": round(kept / len(in_domain), 3),
                "out_of_domain_rejected": round(rejected / len(out_domain), 3) if out_domain else None,
            }
        )

    return {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "collection": COLLECTION_NAME,
        "embedding_model": EMBEDDING_MODEL,
        "in_domain_questions": len(in_domain),
        "out_of_domain_questions": len(out_domain),
        "recall_at_3": round(recall, 3),
        "target": TARGET_RECALL,
        "passed": recall >= TARGET_RECALL,
        "current_min_score": DEFAULT_MIN_SCORE,
        "threshold_sweep": sweep,
        "queries": rows,
    }


def main() -> None:
    try:
        result = run()
    finally:
        close_qdrant_client()
    RESULTS_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Recall@3 = {result['recall_at_3']:.0%} ({'OK' if result['passed'] else 'NO llega'} al {TARGET_RECALL:.0%})")
    for r in result["queries"]:
        mark = "fuera" if not r["in_domain"] else (f"rank {r['expected_rank']}" if r["expected_rank"] else "FALLO")
        print(f"  {r['id']}  top1={r['top1_score']:.3f}  {mark:8}  {r['question']}")
    print("\nmin_score  recall@3(con umbral)  fuera_de_dominio_rechazadas")
    for s in result["threshold_sweep"]:
        print(f"  {s['min_score']:.2f}      {s['recall_at_3_with_threshold']:.0%}                 {s['out_of_domain_rejected']:.0%}")
    print(f"\nResultados guardados en {RESULTS_PATH}")


if __name__ == "__main__":
    main()
