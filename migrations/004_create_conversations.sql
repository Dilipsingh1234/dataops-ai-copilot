BEGIN;

CREATE TABLE public.conversations (
    conversation_id UUID PRIMARY KEY,
    owner_id TEXT NOT NULL CHECK (owner_id = 'local_user'),
    title TEXT NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 120 AND octet_length(title) <= 480),
    next_sequence BIGINT NOT NULL DEFAULT 1 CHECK (next_sequence > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (conversation_id, owner_id)
);

CREATE INDEX conversations_owner_updated_idx
    ON public.conversations (owner_id, updated_at DESC, conversation_id DESC);
CREATE INDEX conversations_owner_title_prefix_idx
    ON public.conversations (owner_id, lower(title) text_pattern_ops, conversation_id);

CREATE TABLE public.conversation_turns (
    turn_id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL,
    owner_id TEXT NOT NULL CHECK (owner_id = 'local_user'),
    idempotency_digest TEXT NOT NULL CHECK (idempotency_digest ~ '^[0-9a-f]{64}$'),
    request_fingerprint TEXT NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'completed', 'failed', 'interrupted', 'unknown')),
    worker_token UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (conversation_id, idempotency_digest),
    UNIQUE (turn_id, conversation_id),
    FOREIGN KEY (conversation_id, owner_id)
        REFERENCES public.conversations (conversation_id, owner_id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX conversation_turns_unresolved_idx
    ON public.conversation_turns (conversation_id) WHERE state IN ('pending', 'unknown');

CREATE TABLE public.conversation_messages (
    message_id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL,
    turn_id UUID NOT NULL,
    sequence BIGINT NOT NULL CHECK (sequence > 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL CHECK (octet_length(content) <= 32768),
    status TEXT NOT NULL CHECK (status IN ('pending', 'completed', 'partial', 'unavailable', 'clarification_required', 'failed', 'interrupted')),
    evidence JSONB CHECK (evidence IS NULL OR (jsonb_typeof(evidence) = 'object' AND octet_length(evidence::text) <= 196608)),
    context_data JSONB CHECK (context_data IS NULL OR (jsonb_typeof(context_data) = 'object' AND octet_length(context_data::text) <= 16384)),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (conversation_id, sequence),
    UNIQUE (turn_id, role),
    FOREIGN KEY (turn_id, conversation_id)
        REFERENCES public.conversation_turns (turn_id, conversation_id) ON DELETE CASCADE
);

CREATE TABLE public.conversation_sessions (
    session_digest TEXT PRIMARY KEY CHECK (session_digest ~ '^[0-9a-f]{64}$'),
    owner_id TEXT NOT NULL CHECK (owner_id = 'local_user'),
    csrf_digest TEXT NOT NULL CHECK (csrf_digest ~ '^[0-9a-f]{64}$'),
    credential_digest TEXT NOT NULL CHECK (credential_digest ~ '^[0-9a-f]{64}$'),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (expires_at > created_at)
);
CREATE INDEX conversation_sessions_expiry_idx ON public.conversation_sessions (expires_at);

-- Every turn creator locks the parent first. The FK also takes a key-share
-- lock, so a concurrent insert cannot slip past this function's row lock.
CREATE FUNCTION public.delete_conversation_safely(p_conversation UUID)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    PERFORM 1 FROM public.conversations WHERE conversation_id = p_conversation FOR UPDATE;
    IF NOT FOUND THEN RETURN FALSE; END IF;
    IF EXISTS (SELECT 1 FROM public.conversation_turns
               WHERE conversation_id = p_conversation AND state IN ('pending', 'unknown')) THEN
        RAISE EXCEPTION 'Conversation has unresolved work' USING ERRCODE = '55000';
    END IF;
    DELETE FROM public.conversations WHERE conversation_id = p_conversation;
    RETURN TRUE;
END
$$;

-- An operator must independently confirm that the worker has stopped before
-- using this owner-only recovery operation. Timeouts are not such evidence.
CREATE FUNCTION public.interrupt_stopped_conversation_turn(
    p_conversation UUID, p_turn UUID, p_worker UUID
) RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    PERFORM 1 FROM public.conversations WHERE conversation_id = p_conversation FOR UPDATE;
    IF NOT FOUND OR p_worker IS NULL THEN
        RAISE EXCEPTION 'Turn cannot be recovered' USING ERRCODE = '55000';
    END IF;
    UPDATE public.conversation_turns SET state = 'interrupted', worker_token = NULL,
        updated_at = CURRENT_TIMESTAMP
        WHERE conversation_id = p_conversation AND turn_id = p_turn
          AND state IN ('pending', 'unknown') AND worker_token = p_worker;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Turn cannot be recovered' USING ERRCODE = '55000';
    END IF;
END
$$;

-- Idempotent admission stores the user message and worker token atomically.
-- A replay never changes ownership or starts another worker.
CREATE FUNCTION public.start_conversation_turn(
    p_conversation UUID, p_turn UUID, p_worker UUID, p_message UUID,
    p_key TEXT, p_fingerprint TEXT, p_content TEXT
) RETURNS TABLE(result_turn_id UUID, created BOOLEAN)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE next_message BIGINT; previous_id UUID; previous_fingerprint TEXT;
BEGIN
    SELECT next_sequence INTO next_message FROM public.conversations
        WHERE conversation_id = p_conversation FOR UPDATE;
    IF NOT FOUND OR p_worker IS NULL THEN
        RAISE EXCEPTION 'Turn cannot be started' USING ERRCODE = '55000';
    END IF;
    SELECT turn_id, request_fingerprint INTO previous_id, previous_fingerprint
        FROM public.conversation_turns
        WHERE conversation_id = p_conversation AND idempotency_digest = p_key;
    IF FOUND THEN
        IF previous_fingerprint IS DISTINCT FROM p_fingerprint THEN
            RAISE EXCEPTION 'Idempotency conflict' USING ERRCODE = '23505';
        END IF;
        RETURN QUERY SELECT previous_id, FALSE;
        RETURN;
    END IF;
    INSERT INTO public.conversation_turns
        (turn_id, conversation_id, owner_id, idempotency_digest, request_fingerprint, worker_token)
        VALUES (p_turn, p_conversation, 'local_user', p_key, p_fingerprint, p_worker);
    INSERT INTO public.conversation_messages
        (message_id, conversation_id, turn_id, sequence, role, content, status)
        VALUES (p_message, p_conversation, p_turn, next_message, 'user', p_content, 'completed');
    UPDATE public.conversations SET next_sequence = next_message + 1, updated_at = CURRENT_TIMESTAMP
        WHERE conversation_id = p_conversation;
    RETURN QUERY SELECT p_turn, TRUE;
END
$$;

-- A token is generated for each worker ownership generation. Recovery must
-- change it under the parent lock only after establishing safe ownership.
-- A timeout alone is never proof that a worker stopped. A failed insert
-- rolls back the message and completion together, leaving the turn unresolved.
CREATE FUNCTION public.complete_conversation_turn(
    p_conversation UUID, p_turn UUID, p_worker UUID, p_message UUID,
    p_content TEXT, p_status TEXT, p_evidence JSONB, p_context JSONB
) RETURNS VOID LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE next_message BIGINT;
BEGIN
    SELECT next_sequence INTO next_message FROM public.conversations
        WHERE conversation_id = p_conversation FOR UPDATE;
    IF NOT FOUND OR p_worker IS NULL THEN
        RAISE EXCEPTION 'Turn cannot be finalized' USING ERRCODE = '55000';
    END IF;
    PERFORM 1 FROM public.conversation_turns WHERE turn_id = p_turn
        AND conversation_id = p_conversation AND state = 'pending'
        AND worker_token = p_worker FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM public.conversation_messages
        WHERE turn_id = p_turn AND role = 'user') OR p_status NOT IN
        ('completed', 'partial', 'unavailable', 'clarification_required') THEN
        RAISE EXCEPTION 'Turn cannot be finalized' USING ERRCODE = '55000';
    END IF;
    INSERT INTO public.conversation_messages
        (message_id, conversation_id, turn_id, sequence, role, content, status, evidence, context_data)
        VALUES (p_message, p_conversation, p_turn, next_message, 'assistant', p_content, p_status, p_evidence, p_context);
    UPDATE public.conversations SET next_sequence = next_message + 1, updated_at = CURRENT_TIMESTAMP
        WHERE conversation_id = p_conversation;
    UPDATE public.conversation_turns SET state = 'completed', updated_at = CURRENT_TIMESTAMP
        WHERE turn_id = p_turn;
END
$$;

REVOKE ALL ON FUNCTION public.delete_conversation_safely(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.interrupt_stopped_conversation_turn(UUID, UUID, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.start_conversation_turn(UUID, UUID, UUID, UUID, TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.complete_conversation_turn(UUID, UUID, UUID, UUID, TEXT, TEXT, JSONB, JSONB) FROM PUBLIC;
-- The future runtime role must receive only column-limited INSERT/UPDATE
-- privileges and EXECUTE on these functions. In particular it must not have
-- direct DELETE or UPDATE of turn state/worker_token. Recovery is privileged.
-- Oversized answers/evidence fail atomically; report an unresolved save, never
-- truncate. History pages must be bounded by serialized bytes and fail safely
-- if a single message cannot fit the HTTP response limit.
REVOKE ALL ON public.conversations, public.conversation_turns,
    public.conversation_messages, public.conversation_sessions FROM PUBLIC;

DO $$
DECLARE reader TEXT; tbl TEXT;
BEGIN
    FOREACH reader IN ARRAY ARRAY['text_to_sql_reader', 'rag_reader', 'data_quality_reader'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = reader) THEN
            FOREACH tbl IN ARRAY ARRAY['conversations', 'conversation_turns', 'conversation_messages', 'conversation_sessions'] LOOP
                IF has_table_privilege(reader, 'public.' || tbl, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') THEN
                    RAISE EXCEPTION 'Conversation reader privileges exceed allowed scope';
                END IF;
            END LOOP;
        END IF;
    END LOOP;
END
$$;

COMMIT;
