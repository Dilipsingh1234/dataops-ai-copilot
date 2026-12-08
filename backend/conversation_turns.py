"""Durable turn reservation and finalization through restricted SQL functions."""

import hashlib
import json
from uuid import uuid4

from fastapi import HTTPException
import psycopg
from psycopg.types.json import Jsonb

from backend.answer_text import response_text
from backend.conversations import _connect
from backend.conversation_context import ContextUnavailable, retrieve_conversation_context

DOMAIN_STATUSES = {'ok', 'partial', 'unavailable', 'unsupported', 'clarification_required',
                   'routing_error', 'error', 'inconclusive', 'findings_only', 'insufficient_evidence'}


def fingerprint(body):
    payload = json.dumps({'question': body.question, 'run_id': body.run_id, 'batch_id': body.batch_id},
                         ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def lookup(conversation_id, owner, key_digest, request_fingerprint):
    try:
        with _connect() as conn:
            if conn.execute('SELECT 1 FROM public.conversations WHERE conversation_id=%s AND owner_id=%s',
                            (conversation_id, owner)).fetchone() is None:
                raise HTTPException(status_code=404, detail='Conversation not found')
            row = conn.execute('''SELECT t.turn_id,t.state,t.request_fingerprint,m.status AS assistant_status,
                    m.content AS assistant_content,m.evidence
                FROM public.conversation_turns t
                LEFT JOIN public.conversation_messages m ON m.turn_id=t.turn_id AND m.role='assistant'
                WHERE t.conversation_id=%s AND t.owner_id=%s AND t.idempotency_digest=%s''',
                (conversation_id, owner, key_digest)).fetchone()
        if row and row['request_fingerprint'] != request_fingerprint:
            raise HTTPException(status_code=409, detail='Idempotency conflict')
        if row:
            evidence = row['evidence']
            supervisor_result = evidence.get('supervisor_result') if isinstance(evidence, dict) else None
            return {'turn_id': str(row['turn_id']), 'status': row['state'], 'created': False,
                    'assistant_status': row['assistant_status'], 'assistant_content': row['assistant_content'],
                    'domain_status': supervisor_result.get('status') if isinstance(supervisor_result, dict) else None,
                    'evidence': evidence}
        return None
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise HTTPException(status_code=503, detail='Conversation storage unavailable') from None


def execute(conversation_id, owner, body, key_digest, request_fingerprint, investigate):
    turn, worker = uuid4(), uuid4()
    try:
        with _connect() as conn:
            if conn.execute('SELECT 1 FROM public.conversations WHERE conversation_id=%s AND owner_id=%s',
                            (conversation_id, owner)).fetchone() is None:
                raise HTTPException(status_code=404, detail='Conversation not found')
            row = conn.execute('''SELECT * FROM public.start_conversation_turn(%s,%s,%s,%s,%s,%s,%s)''',
                               (conversation_id, turn, worker, uuid4(), key_digest, request_fingerprint, body.question)).fetchone()
        if not row['created']:
            return lookup(conversation_id, owner, key_digest, request_fingerprint)
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail='Turn conflicts with existing work') from None
    except (psycopg.Error, OSError, ValueError, KeyError):
        raise HTTPException(status_code=503, detail='Turn reservation unavailable') from None

    try:
        try:
            context = retrieve_conversation_context(conversation_id, turn)
        except ContextUnavailable:
            raise HTTPException(status_code=503, detail='Conversation context unavailable; turn remains unresolved') from None
        try:
            if context.messages:
                result = investigate(body.question, run_id=body.run_id, batch_id=body.batch_id, prior_context=context)
            else:
                result = investigate(body.question, run_id=body.run_id, batch_id=body.batch_id)
        except Exception:
            result = {'status': 'unavailable', 'message': 'Investigation unavailable.'}
        if not isinstance(result, dict) or result.get('status') not in DOMAIN_STATUSES:
            raise ValueError('Invalid investigation result')
        result = {**result, 'conversation_context': {'history_available': bool(context.messages),
                  'earlier_history_omitted': context.earlier_history_omitted,
                  'limitations': list(context.limitations)}}
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        answer = response_text(result)
        if len(answer.encode('utf-8')) > 32768 or len(encoded.encode('utf-8')) > 180000:
            raise ValueError('Result exceeds storage limits')
        status = result['status']
        if status in ('error', 'routing_error', 'unavailable'):
            stored_status = 'unavailable'
        elif status in ('partial', 'inconclusive', 'findings_only', 'insufficient_evidence'):
            stored_status = 'partial'
        elif status == 'clarification_required':
            stored_status = 'clarification_required'
        else:
            stored_status = 'completed'
        evidence = {'supervisor_result': result}
        with _connect() as conn:
            conn.execute('SELECT public.complete_conversation_turn(%s,%s,%s,%s,%s,%s,%s,%s)',
                         (conversation_id, turn, worker, uuid4(), answer, stored_status, Jsonb(evidence), None))
            conn.execute("""UPDATE public.conversations SET title=%s WHERE conversation_id=%s
                            AND owner_id=%s AND title='New conversation'
                            AND (SELECT count(*) FROM public.conversation_messages
                                 WHERE conversation_id=%s AND role='user')=1""",
                         (' '.join(body.question.split())[:90], conversation_id, owner, conversation_id))
        return {'turn_id': str(turn), 'status': 'completed', 'created': True,
                'assistant_status': stored_status, 'assistant_content': answer,
                'domain_status': status, 'evidence': evidence}
    except HTTPException:
        raise
    except Exception:
        # A failed or ambiguous completion remains pending. No model retry is safe.
        raise HTTPException(status_code=503, detail='Turn result could not be saved; replay the same idempotency key') from None
