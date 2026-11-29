BEGIN;

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

-- A single published configuration identifies the corpus currently visible to readers.
CREATE TABLE public.documentation_index_metadata (
    singleton            BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    corpus_version       TEXT NOT NULL CHECK (corpus_version ~ '^[0-9a-f]{64}$'),
    chunker_version      TEXT NOT NULL CHECK (chunker_version ~ '[^[:space:]]'),
    embedding_model      TEXT NOT NULL CHECK (embedding_model ~ '[^[:space:]]'),
    embedding_revision   TEXT NOT NULL CHECK (embedding_revision ~ '[^[:space:]]'),
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions = 384),
    chunk_count          INTEGER NOT NULL CHECK (chunk_count > 0),
    published_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (corpus_version, chunker_version, embedding_model,
            embedding_revision, embedding_dimensions)
);

CREATE TABLE public.documentation_chunks (
    chunk_id             TEXT PRIMARY KEY CHECK (chunk_id ~ '^[0-9a-f]{64}$'),
    source_path          TEXT NOT NULL CHECK (source_path ~ '[^[:space:]]'),
    heading_path         TEXT NOT NULL CHECK (heading_path ~ '[^[:space:]]'),
    start_line           INTEGER NOT NULL CHECK (start_line > 0),
    end_line             INTEGER NOT NULL CHECK (end_line >= start_line),
    document_sha256      TEXT NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
    content_sha256       TEXT NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    content              TEXT NOT NULL CHECK (content ~ '[^[:space:]]'),
    corpus_version       TEXT NOT NULL CHECK (corpus_version ~ '^[0-9a-f]{64}$'),
    chunker_version      TEXT NOT NULL CHECK (chunker_version ~ '[^[:space:]]'),
    embedding_model      TEXT NOT NULL CHECK (embedding_model ~ '[^[:space:]]'),
    embedding_revision   TEXT NOT NULL CHECK (embedding_revision ~ '[^[:space:]]'),
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions = 384),
    embedding            public.vector(384) NOT NULL,
    FOREIGN KEY (corpus_version, chunker_version, embedding_model,
                 embedding_revision, embedding_dimensions)
        REFERENCES public.documentation_index_metadata
            (corpus_version, chunker_version, embedding_model,
             embedding_revision, embedding_dimensions)
        DEFERRABLE INITIALLY DEFERRED
);

-- Fail closed if existing extension placement or default grants are unsuitable.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_extension e
        JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'vector' AND n.nspname = 'public'
    ) THEN
        RAISE EXCEPTION 'vector extension must be installed in public';
    END IF;
    IF has_table_privilege('text_to_sql_reader', 'public.documentation_chunks', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
       OR has_table_privilege('text_to_sql_reader', 'public.documentation_index_metadata', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') THEN
        RAISE EXCEPTION 'text_to_sql_reader must not have documentation table privileges';
    END IF;
END
$$;

COMMIT;
