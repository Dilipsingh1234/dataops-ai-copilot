"""BM25 keyword search over the read-only published documentation corpus."""

import hashlib
import math
import re
from collections import Counter

from dotenv import dotenv_values
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.document_chunks import CHUNKER_VERSION, DOCUMENTS, MODEL, REVISION, ROOT
from backend.document_retrieval import MAX_RESULTS, _corpus_version


def tokenize(value):
    """Preserve full identifiers and add their underscore-separated components."""
    tokens = []
    for token in re.findall(r"[a-z0-9]+(?:_[a-z0-9]+)*", value.lower()):
        tokens.append(token)
        if "_" in token:
            tokens.extend(token.split("_"))
    return tokens


def rank_bm25(question, chunks, top_k=5):
    """Rank documents with BM25 Okapi, using k1=1.5 and b=0.75."""
    if not isinstance(question, str) or not question.strip() or len(question) > 2000:
        raise ValueError("Invalid question")
    if type(top_k) is not int or not 1 <= top_k <= MAX_RESULTS:
        raise ValueError("Invalid result limit")
    terms = set(tokenize(question))
    documents = [tokenize(chunk["heading_path"] + " " + chunk["content"]) for chunk in chunks]
    if not documents:
        return []
    average_length = sum(map(len, documents)) / len(documents)
    if not average_length:
        return []
    frequencies = Counter(term for document in documents for term in set(document))
    results = []
    for chunk, document in zip(chunks, documents):
        counts = Counter(document)
        score = 0.0
        for term in sorted(terms):
            frequency = counts[term]
            if frequency:
                inverse_frequency = math.log(1 + (len(documents) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
                score += inverse_frequency * frequency * 2.5 / (frequency + 1.5 * (0.25 + 0.75 * len(document) / average_length))
        if score > 0:
            results.append({**chunk, "score": score})
    return sorted(results, key=lambda row: (-row["score"], row["chunk_id"]))[:top_k]


def retrieve_bm25(question, top_k=5):
    """Load the current published corpus using the restricted reader and rank it."""
    try:
        rank_bm25(question, [], top_k)
        version = _corpus_version()
        settings = dotenv_values(ROOT / ".env")
        if not settings.get("RAG_READER_PASSWORD") or not settings.get("POSTGRES_DB"):
            return {"error": "database_unavailable"}
        url = URL.create("postgresql+psycopg", username="rag_reader", password=settings["RAG_READER_PASSWORD"],
                         host=settings.get("POSTGRES_HOST") or "127.0.0.1", port=int(settings.get("POSTGRES_PORT") or "5432"),
                         database=settings["POSTGRES_DB"])
        engine = create_engine(url, connect_args={"connect_timeout": 5})
        try:
            with engine.connect() as conn, conn.begin():
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
                metadata = conn.execute(text("SELECT corpus_version,chunker_version,embedding_model,embedding_revision,embedding_dimensions,chunk_count FROM public.documentation_index_metadata")).one_or_none()
                if not metadata or tuple(metadata[:5]) != (version, CHUNKER_VERSION, MODEL, REVISION, 384):
                    return {"error": "index_unavailable_or_stale"}
                rows = conn.execute(text("SELECT chunk_id,source_path,heading_path,start_line,end_line,content,content_sha256,corpus_version FROM public.documentation_chunks WHERE corpus_version=:version"), {"version": version}).mappings().all()
                chunks = [dict(row) for row in rows]
                if len(chunks) != metadata.chunk_count or not chunks or any(
                    row["source_path"] not in DOCUMENTS or hashlib.sha256(row["content"].encode()).hexdigest() != row["content_sha256"] for row in chunks
                ):
                    return {"error": "index_unavailable_or_stale"}
                return {"corpus_version": version, "results": rank_bm25(question, chunks, top_k)}
        finally:
            engine.dispose()
    except ValueError:
        return {"error": "invalid_input"}
    except (OSError, SQLAlchemyError):
        return {"error": "retrieval_unavailable"}
