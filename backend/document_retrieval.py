"""Read-only semantic search over the published documentation corpus."""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from dotenv import dotenv_values
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.document_chunks import CHUNKER_VERSION, DOCUMENTS, MAX_TOKENS, MODEL, REVISION, ROOT, load_model

MAX_RESULTS = 10


@lru_cache(maxsize=1)
def _model():
    return load_model()


def _corpus_version():
    hashes = {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in DOCUMENTS}
    manifest = {"documents": hashes, "chunker_version": CHUNKER_VERSION, "model": MODEL,
                "revision": REVISION, "dimensions": 384,
                "encoding": {"device": "cpu", "normalize_embeddings": False, "max_input_tokens": MAX_TOKENS}}
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def retrieve_documents(question, top_k=5):
    """Return relevant source chunks or a safe error category."""
    if not isinstance(question, str) or not question.strip() or len(question) > 2000:
        return {"error": "invalid_question"}
    if type(top_k) is not int or not 1 <= top_k <= MAX_RESULTS:
        return {"error": "invalid_limit"}
    engine = None
    try:
        version = _corpus_version()
        model = _model()
        if len(model.tokenizer.encode(question, add_special_tokens=True, truncation=False)) > MAX_TOKENS:
            return {"error": "invalid_question"}
        vector = np.asarray(model.encode([question], convert_to_numpy=True, show_progress_bar=False))
        if vector.shape != (1, 384) or not np.isfinite(vector).all() or not np.any(vector):
            return {"error": "invalid_embedding"}
        settings = dotenv_values(ROOT / ".env")
        if not settings.get("RAG_READER_PASSWORD") or not settings.get("POSTGRES_DB"):
            return {"error": "database_unavailable"}
        url = URL.create("postgresql+psycopg", username="rag_reader", password=settings["RAG_READER_PASSWORD"],
                         host=settings.get("POSTGRES_HOST") or "127.0.0.1", port=int(settings.get("POSTGRES_PORT") or "5432"),
                         database=settings["POSTGRES_DB"])
        engine = create_engine(url, connect_args={"connect_timeout": 5})
        with engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
            metadata = conn.execute(text("SELECT corpus_version, chunker_version, embedding_model, embedding_revision, embedding_dimensions, chunk_count FROM public.documentation_index_metadata")).one_or_none()
            if not metadata or tuple(metadata[:5]) != (version, CHUNKER_VERSION, MODEL, REVISION, 384):
                return {"error": "index_unavailable_or_stale"}
            count = conn.execute(text("SELECT count(*) FROM public.documentation_chunks WHERE corpus_version=:version"), {"version": version}).scalar_one()
            if count != metadata.chunk_count or count < 1:
                return {"error": "index_unavailable_or_stale"}
            rows = conn.execute(text("""SELECT chunk_id, source_path, heading_path, start_line, end_line,
                       content, content_sha256, corpus_version,
                       embedding <=> CAST(:embedding AS public.vector) AS distance
                FROM public.documentation_chunks WHERE corpus_version=:version
                ORDER BY distance, chunk_id LIMIT :limit"""),
                {"version": version, "embedding": json.dumps(vector[0].tolist(), allow_nan=False), "limit": top_k}).mappings().all()
            results = [dict(row) for row in rows]
            for row in results:
                if (row["source_path"] not in DOCUMENTS or row["distance"] is None
                        or not np.isfinite(row["distance"])
                        or hashlib.sha256(row["content"].encode()).hexdigest() != row["content_sha256"]):
                    return {"error": "index_unavailable_or_stale"}
            return {"corpus_version": version, "results": results}
    except (OSError, ValueError, RuntimeError, SQLAlchemyError):
        return {"error": "retrieval_unavailable"}
    finally:
        if engine is not None:
            engine.dispose()
