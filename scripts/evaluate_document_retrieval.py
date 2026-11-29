"""Evaluate keyword and vector search on manually labelled project questions."""

import json
import time

from backend.document_bm25 import retrieve_bm25
from backend.document_retrieval import retrieve_documents

# Relevant identifiers are unambiguous prefixes of the published chunk IDs.
CASES = [
    ("dev", "exact", "What is order_total_cents?", ["680f5a27", "a348d76c"]),
    ("dev", "exact", "What is customer_id?", ["fb805e83"]),
    ("dev", "exact", "What is source_batch_id?", ["a348d76c"]),
    ("dev", "exact", "What causes missing column sku?", ["e03eb901", "b72ae90a"]),
    ("dev", "exact", "What does already_loaded mean?", ["dc001265", "5dfa8a0c"]),
    ("dev", "paraphrase", "How do I avoid counting order revenue twice?", ["872eee0c"]),
    ("dev", "paraphrase", "What happens when a store has not opened?", ["b9246c8e", "3a0fb093"]),
    ("dev", "paraphrase", "How do I inspect a failed task?", ["9dd6da57"]),
    ("dev", "paraphrase", "How is tax rounded?", ["b9246c8e", "d6001d06"]),
    ("dev", "paraphrase", "How are files checked before parsing?", ["a7af73a1", "4675020e"]),
    ("heldout", "exact", "What are subtotal_cents and tax_paid_cents?", ["680f5a27", "a348d76c"]),
    ("heldout", "exact", "How is batch_fingerprint determined?", ["dc001265"]),
    ("heldout", "exact", "What does upstream_failed mean?", ["9dd6da57"]),
    ("heldout", "exact", "Which fields are in raw_items.csv?", ["3a0fb093"]),
    ("heldout", "exact", "What happens if ordered_at is invalid?", ["3a0fb093"]),
    ("heldout", "paraphrase", "Which purchases contain no products?", ["aaab88dc"]),
    ("heldout", "paraphrase", "How does a repeated delivery avoid duplicate records?", ["dc001265", "5dfa8a0c"]),
    ("heldout", "paraphrase", "Where can I find a failure alert?", ["57afb16c", "4c91e507"]),
    ("heldout", "paraphrase", "Which processing steps run in sequence?", ["4675020e"]),
    ("heldout", "paraphrase", "Can current product prices determine past item revenue?", ["aaab88dc"]),
    ("dev", "unsupported", "What is the employee vacation policy?", []),
    ("heldout", "unsupported", "What is the company's stock price?", []),
]


def metrics(cases):
    """Macro-average recall and reciprocal rank over positive cases."""
    totals = {"recall_1": 0.0, "recall_3": 0.0, "recall_5": 0.0, "mrr": 0.0}
    for relevant, ranked in cases:
        for k in (1, 3, 5):
            totals[f"recall_{k}"] += len(set(ranked[:k]) & set(relevant)) / len(set(relevant))
        totals["mrr"] += next((1 / (i + 1) for i, item in enumerate(ranked) if item in relevant), 0)
    return {key: value / len(cases) for key, value in totals.items()}


def main():
    records = []
    for split, kind, question, relevant in CASES:
        item = {"split": split, "kind": kind, "question": question, "relevant": relevant}
        for name, search in (("bm25", retrieve_bm25), ("vector", retrieve_documents)):
            start = time.perf_counter()
            result = search(question, 5)
            elapsed = time.perf_counter() - start
            if "error" in result:
                raise RuntimeError(f"{name} retrieval failed: {result['error']}")
            item[name] = {"seconds": elapsed, "ranked": [r["chunk_id"][:8] for r in result["results"]],
                          "scores": [r.get("score", r.get("distance")) for r in result["results"]]}
        records.append(item)
    report = {"records": records, "metrics": {}}
    for split in ("dev", "heldout"):
        for method in ("bm25", "vector"):
            subset = [(r["relevant"], r[method]["ranked"]) for r in records if r["split"] == split and r["relevant"]]
            report["metrics"][f"{split}_{method}"] = metrics(subset)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
