"""Exercise the checked-out FastAPI application with real sessions, storage, tools and LLM."""

import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values
import httpx
from fastapi.testclient import TestClient


GROUPS = {
    'validation': [
        ['Name the database and schema you can inspect.'],
        ['How much tax-inclusive revenue is recorded in dollars?'],
        ['How many different product SKUs are in the catalog?'],
        ['Which store is first alphabetically?'],
        ['What is the primary key of the products table?', 'And which table references that key?'],
        ['What is the UTC failure count for December 1 through December 3, 2026?'],
        ['Did any loaded orders fail the order arithmetic check?'],
        ['Tell me what kinds of investigations you can help with.'],
        ['How many products are beverages?', 'What fraction of the catalog is that?'],
    ],
    'holdout': [
        ['How many stores do we have?', 'List them.'],
        ['Count products by product type.', 'Which one is the largest?'],
        ['What are the earliest and latest order timestamps?', 'How many orders were placed in that period?',
         'What about yesterday?', 'Explain that in simpler terms.', 'Summarize everything we discussed.'],
        ['List product SKUs in ascending order.', 'Show me the first five.'],
        ['How expensive is the priciest catalog item in dollars?'],
        ['What does the project documentation say about counting revenue after joining order items?'],
        ['What columns does it have?'],
        ['Thanks for your help!'],
    ],
    'reproduction': [
        ['how many tables are there in database'],
        ['how many rown in each table'],
        ['how many unique customers?'],
    ],
    'baseline': [
        ['How many tables are there in the database?', 'List all the tables.',
         'How many rows are in each table?', 'Which table has the most records?',
         'What columns does that table have?'],
        ['How many unique customers are there?'],
        ['Are there any data quality issues?'],
        ['Which Airflow runs failed recently?', 'Why did the second one fail?'],
        ['What is the capital of France?'],
    ],
}


def evaluate(groups, output, port=None):
    from backend.main import app
    root = Path(__file__).resolve().parents[1]
    credential = dotenv_values(root / '.env')['LOCAL_LOGIN_SECRET']
    headers = {'Origin': 'http://127.0.0.1:5173'}
    # An optional loopback listener also exercises real HTTP transport.
    connection = (TestClient(app, base_url='http://127.0.0.1:8000', headers=headers) if port is None else
                  httpx.Client(base_url=f'http://127.0.0.1:{port}', headers=headers, timeout=135, trust_env=False))
    with connection as client:
        login = client.post('/api/session/login', json={'credential': credential})
        login.raise_for_status()
        client.headers['X-CSRF-Token'] = login.json()['csrf_token']
        for group in groups:
            for questions in GROUPS[group]:
                created = client.post('/api/conversations', json={})
                created.raise_for_status()
                path = '/api/conversations/' + created.json()['conversation_id']
                for question in questions:
                    turn = client.post(path + '/turns', json={'api_version': '1', 'question': question},
                                       headers={'Idempotency-Key': uuid4().hex})
                    turn.raise_for_status()
                    result = turn.json()
                    # Reopen the saved thread before every follow-up.
                    client.get(path).raise_for_status()
                    history = client.get(path + '/messages', params={'limit': 50})
                    history.raise_for_status()
                    page = history.json()
                    while page['next_cursor']:
                        history = client.get(path + '/messages', params={'limit': 50, 'cursor': page['next_cursor']})
                        history.raise_for_status()
                        page = history.json()
                    saved = page['items'][-1]
                    evidence = (saved.get('evidence') or {}).get('supervisor_result', {})
                    row = dict(group=group, question=question, conversation_id=created.json()['conversation_id'],
                               answer=result['assistant_content'], status=result['domain_status'],
                               persisted=saved['content'] == result['assistant_content'] and saved['role'] == 'assistant',
                               tools=evidence.get('tool_results', []))
                    output.write(json.dumps(row, ensure_ascii=False) + '\n')
                    output.flush()
                    print(group, question, row['status'], flush=True)
        client.post('/api/session/logout').raise_for_status()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, help='Use a running local FastAPI or Vite listener on this port')
    parser.add_argument('output', type=Path)
    parser.add_argument('groups', choices=list(GROUPS), nargs='+')
    args = parser.parse_args()
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        evaluate(args.groups, stream, args.port)
