"""Publish the approved local documentation corpus in one transaction."""

import hashlib
import json
import sys

import numpy as np
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.database import engine
from backend.document_chunks import CHUNKER_VERSION, DOCUMENTS, MAX_TOKENS, MODEL, REVISION
from backend.document_chunks import chunk_documents, embed_chunks, load_model

DIMENSIONS = 384
LOCK_KEY = 730073003


def prepare_corpus(model, root=None):
    """Prepare all chunks and vectors before opening a write transaction."""
    chunks = chunk_documents(model.tokenizer, **({"root": root} if root is not None else {}))
    if not chunks or {chunk["source_path"] for chunk in chunks} != set(DOCUMENTS):
        raise ValueError("Documentation corpus is incomplete")
    document_hashes = {chunk["source_path"]: chunk["document_sha256"] for chunk in chunks}
    manifest = {"documents": document_hashes, "chunker_version": CHUNKER_VERSION,
                "model": MODEL, "revision": REVISION, "dimensions": DIMENSIONS,
                "encoding": {"device": "cpu", "normalize_embeddings": False,
                             "max_input_tokens": MAX_TOKENS}}
    version = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"))
                             .encode("utf-8")).hexdigest()
    vectors = embed_chunks(model, chunks)
    if vectors.shape != (len(chunks), DIMENSIONS) or not np.isfinite(vectors).all():
        raise ValueError("Invalid embedding values")
    return version, chunks, vectors


def publish_corpus(db, version, chunks, vectors):
    """Atomically publish a complete precomputed corpus."""
    if len(chunks) == 0 or vectors.shape != (len(chunks), DIMENSIONS) or not np.isfinite(vectors).all():
        raise ValueError("Invalid corpus embeddings")
    ids = [chunk["chunk_id"] for chunk in chunks]
    if len(set(ids)) != len(ids) or {chunk["source_path"] for chunk in chunks} != set(DOCUMENTS):
        raise ValueError("Invalid corpus chunk identifiers or paths")
    config = {"version": version, "chunker": CHUNKER_VERSION, "model": MODEL,
              "revision": REVISION, "dimensions": DIMENSIONS, "count": len(chunks)}
    with db.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})
        existing = conn.execute(text("""
            SELECT corpus_version, chunker_version, embedding_model, embedding_revision,
                   embedding_dimensions, chunk_count FROM public.documentation_index_metadata
        """)).one_or_none()
        expected = (version, CHUNKER_VERSION, MODEL, REVISION, DIMENSIONS, len(chunks))
        stored = conn.execute(text("""
            SELECT chunk_id, source_path, heading_path, start_line, end_line, document_sha256,
                   content_sha256, content, corpus_version, chunker_version, embedding_model,
                   embedding_revision, embedding_dimensions, embedding::text
            FROM public.documentation_chunks
        """)).all()
        stored_by_id = {row.chunk_id: row for row in stored}
        matches = len(stored) == len(chunks) and set(stored_by_id) == set(ids)
        if matches and existing == expected:
            for chunk, vector in zip(chunks, vectors):
                row = stored_by_id[chunk["chunk_id"]]
                fields = (chunk["source_path"], chunk["heading_path"], chunk["start_line"],
                          chunk["end_line"], chunk["document_sha256"], chunk["content_sha256"],
                          chunk["content"], version, CHUNKER_VERSION, MODEL, REVISION, DIMENSIONS)
                if tuple(row[1:-1]) != fields or not np.array_equal(
                        np.asarray(json.loads(row[-1]), dtype=np.float32), vector):
                    matches = False
                    break
        if existing == expected and matches:
            return {"status": "unchanged", "corpus_version": version, "chunks": len(chunks),
                    "upserted": 0, "deleted": 0}
        conn.execute(text("""
            INSERT INTO public.documentation_index_metadata
                (singleton, corpus_version, chunker_version, embedding_model, embedding_revision,
                 embedding_dimensions, chunk_count)
            VALUES (true, :version, :chunker, :model, :revision, :dimensions, :count)
            ON CONFLICT (singleton) DO UPDATE SET corpus_version = EXCLUDED.corpus_version,
                chunker_version = EXCLUDED.chunker_version, embedding_model = EXCLUDED.embedding_model,
                embedding_revision = EXCLUDED.embedding_revision, embedding_dimensions = EXCLUDED.embedding_dimensions,
                chunk_count = EXCLUDED.chunk_count, published_at = CURRENT_TIMESTAMP
        """), config)
        records = []
        for chunk, vector in zip(chunks, vectors):
            records.append({**chunk, **config, "embedding": json.dumps(vector.tolist(), allow_nan=False)})
        conn.execute(text("""
            INSERT INTO public.documentation_chunks
                (chunk_id, source_path, heading_path, start_line, end_line, document_sha256,
                 content_sha256, content, corpus_version, chunker_version, embedding_model,
                 embedding_revision, embedding_dimensions, embedding)
            VALUES (:chunk_id, :source_path, :heading_path, :start_line, :end_line, :document_sha256,
                    :content_sha256, :content, :version, :chunker, :model, :revision, :dimensions,
                    CAST(:embedding AS public.vector))
            ON CONFLICT (chunk_id) DO UPDATE SET source_path=EXCLUDED.source_path,
                heading_path=EXCLUDED.heading_path, start_line=EXCLUDED.start_line, end_line=EXCLUDED.end_line,
                document_sha256=EXCLUDED.document_sha256, content_sha256=EXCLUDED.content_sha256,
                content=EXCLUDED.content, corpus_version=EXCLUDED.corpus_version,
                chunker_version=EXCLUDED.chunker_version, embedding_model=EXCLUDED.embedding_model,
                embedding_revision=EXCLUDED.embedding_revision, embedding_dimensions=EXCLUDED.embedding_dimensions,
                embedding=EXCLUDED.embedding
        """), records)
        deleted = conn.execute(text("DELETE FROM public.documentation_chunks WHERE NOT (chunk_id = ANY(:ids))"),
                               {"ids": ids}).rowcount
        actual = conn.execute(text("""
            SELECT count(*), count(*) FILTER (WHERE corpus_version = :version AND chunker_version = :chunker
                AND embedding_model = :model AND embedding_revision = :revision
                AND embedding_dimensions = :dimensions AND vector_dims(embedding) = :dimensions)
            FROM public.documentation_chunks
        """), config).one()
        if actual != (len(chunks), len(chunks)):
            raise ValueError("Stored corpus verification failed")
        conn.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
        return {"status": "indexed", "corpus_version": version, "chunks": len(chunks),
                "upserted": len(chunks), "deleted": deleted}


def main():
    try:
        version, chunks, vectors = prepare_corpus(load_model())
        print(json.dumps(publish_corpus(engine, version, chunks, vectors)))
    except (SQLAlchemyError, OSError, ValueError, RuntimeError):
        print("Documentation indexing failed. Check local configuration and corpus.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
