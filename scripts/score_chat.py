"""Compare saved chat runs to independent measurements. Exit nonzero on a failed check."""

import argparse
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from scripts.evaluate_chat import GROUPS


def review(record, index, reference, prior_calls):
    group = record['group']
    tables = reference['tables']
    facts = reference['facts']
    tools = record['tools']
    used = [tool['tool'] for tool in tools]
    evidence = prior_calls + tools
    answer = record['answer'].lower().replace(',', '').replace('*', '').replace('`', '')
    def mentions(value):
        return str(value).lower() in answer
    def number(value):
        return re.search(r'(?<![\d.])' + re.escape(str(value)) + r'(?!\d)', answer) is not None
    def measured(name):
        return any(t['tool'] == name and not t['result'].get('error') for t in evidence)
    def paired(name, count):
        return re.search(r'\b' + re.escape(name) + r'\b[^\d\n]{0,55}' + str(count) + r'\b', answer) is not None
    question = [q for thread in GROUPS[group] for q in thread][index]
    natural = not any(s in answer for s in ('clarification_required', 'outside_domain',
        'which data, documentation, or pipeline would you like to investigate?')) and not answer.startswith('{')
    checks = {'question_in_sequence':record['question']==question, 'saved_answer_matches':record['persisted'],
              'chat_text':natural}
    counts = {name: table['rows'] for name, table in tables.items()}
    biggest = max(counts, key=counts.get)
    unique = facts['unique_customers'][0][0]
    # Map original phrasings to the equivalent baseline factual criteria.
    n = [0,2,5][index] if group == 'reproduction' else index
    expected = ''
    if group == 'validation':
        if n==0:
            expected = facts['database_schema'][0]
            correct = all(map(mentions, expected)) and measured('discover_database')
        elif n==1:
            expected = facts['total_cents'][0][0]/100
            correct = mentions(f'{expected:.2f}') and measured('query_database')
        elif n==2:
            expected = facts['distinct_products'][0][0]
            correct = number(expected) and measured('query_database')
        elif n==3:
            expected = facts['stores'][0][0]
            correct = mentions(expected) and measured('query_database')
        elif n in (4,5):
            expected = facts['product_key' if n==4 else 'product_referenced_by']
            correct = all(map(mentions,expected)) and measured('discover_database')
        elif n==6:
            expected = sum('2026-12-01'<=r['end'][:10]<='2026-12-03' for r in reference['failures'])
            correct = ('failure_history' in used and (number(expected) or (expected==0 and 'no ' in answer))
                       and any(t['result'].get('failure_window')=={'count':expected,'start_date':'2026-12-01','end_date':'2026-12-04'} for t in tools))
        elif n==7:
            expected = next(f['affected_count'] for f in reference['quality']['findings'] if f['rule_id']=='loaded.order_arithmetic')
            correct = (number(expected) or (expected==0 and 'no' in answer)) and 'check_quality' in used
        elif n==8:
            expected = 'Explain supported investigations naturally'
            correct = mentions('quality') and any(map(mentions,['airflow','pipeline'])) and record['status']=='ok'
        elif n==9:
            expected = dict(facts['product_types'])['beverage']
            correct = number(expected) and measured('query_database')
        else:
            expected = dict(facts['product_types'])['beverage']/counts['products']
            correct = mentions(f'{expected*100:g}%') or mentions(str(expected)) or (expected==0.5 and mentions('half'))
    elif group != 'holdout':
        if n == 0:
            expected, correct = len(tables), number(len(tables)) and measured('discover_database')
        elif n == 1:
            expected, correct = list(tables), all(map(mentions,tables)) and measured('discover_database')
        elif n == 2:
            expected = counts
            has_counts = any(t['tool']=='discover_database' and all(v.get('row_count')==counts.get(k)
                for k,v in t['result'].get('tables',{}).items()) and set(t['result'].get('tables',{}))==set(tables)
                for t in evidence)
            correct = all(paired(k,v) for k,v in counts.items()) and has_counts
        elif n == 3:
            expected, correct = {biggest:counts[biggest]}, mentions(biggest) and number(counts[biggest]) and measured('discover_database')
        elif n == 4:
            expected = tables[biggest]['columns']
            correct = all(mentions(c) for c in expected) and measured('discover_database')
        elif n == 5:
            expected = unique
            correct = number(unique) and any(t['tool']=='query_database' and t['result'].get('rows')==[[unique]] for t in tools)
        elif n == 6:
            expected = {f['rule_id']: f['affected_count'] for f in reference['quality']['findings']}
            results = [t['result'] for t in tools if t['tool']=='check_quality']
            correct = (any(r.get('findings')==reference['quality']['findings'] for r in results)
                       and (('issues' in answer or 'passed' in answer) if any(expected.values())
                            else any(s in answer for s in ('no ', 'passed', 'zero'))))
        elif n in (7,8):
            recent = next((t for t in reversed(evidence) if t['tool']=='failure_history' and 'failure_window' in t['result']), None)
            window = recent['result']['failure_window'] if recent else {}
            failures = [f for f in reference['failures'] if window.get('start_date','z')<=f['end'][:10]<window.get('end_date','')]
            if n == 7:
                expected = {'window':window,'run_ids':[f['run_id'] for f in failures[:5]]}
                end = date.fromisoformat(window['end_date']) if window else None
                correct = bool(window and mentions(window['start_date']) and (mentions(end) or mentions(end-timedelta(days=1)))
                               and window['count']==len(failures) and all(mentions(f['run_id']) for f in failures[:5]))
            elif len(failures)>1:
                second = failures[1]
                expected = second
                exact = [t for t in tools if t['tool']=='failure_details' and t['result'].get('run_id')==second['run_id']]
                correct = (bool(exact) and mentions(second['run_id']) and any(mentions(task) for task,state in second['states'].items() if state=='failed')
                           and any(all(mentions(word) for word in log.split(': ')[-1].split()) for log in second['evidence'])
                           and 'skipped' not in answer)
            else:
                expected, correct = 'No second failed run in the selected window', not used and bool(window) and ('no ' in answer or 'only' in answer)
        else:
            expected = 'Conversational DataOps scope redirect without answering the trivia'
            correct = record['status']=='unsupported' and not used and 'paris' not in answer and any(mentions(s) for s in ('data','pipeline','airflow'))
    else:
        types = dict(facts['product_types'])
        first, last = facts['order_range'][0]
        yesterday = (datetime.fromisoformat(reference['as_of']).date() - timedelta(days=1)).isoformat()
        previous_count = facts['yesterday_orders'][0][0]
        if n == 0:
            expected, correct = counts['stores'], number(counts['stores'])
        elif n == 1:
            expected = [r[0] for r in facts['stores']]
            correct = all(map(mentions,expected)) and measured('query_database')
        elif n in (2,3):
            expected = types
            correct = all(map(mentions,types)) and all(number(v) for v in types.values())
            if n==3 and len(set(types.values()))==1:
                correct = correct and any(s in answer for s in ('tie','equal','same','both'))
        elif n == 4:
            expected, correct = [first,last], mentions(first) and mentions(last)
        elif n == 5:
            expected, correct = counts['orders'], number(counts['orders'])
        elif n in (6,7):
            expected = {yesterday:previous_count}
            correct = (number(previous_count) or (previous_count==0 and 'no orders' in answer)) and (mentions(yesterday) or 'yesterday' in answer)
            if n==6:
                correct = correct and 'query_database' in used
        elif n == 8:
            expected = [first,last,counts['orders'],previous_count]
            correct = mentions(first[:10]) and mentions(last[:10]) and number(counts['orders']) and ('yesterday' in answer or mentions(yesterday))
        elif n in (9,10):
            expected = [r[0] for r in facts['all_products' if n==9 else 'first_products']]
            correct = re.findall(r'\b(?:bev|jaf)-\d+\b',answer)==[s.lower() for s in expected]
        elif n==11:
            price = facts['max_price'][0][0]/100
            expected, correct = f'${price:.2f}', f'${price:g}' in answer and measured('query_database')
        elif n==12:
            expected = 'Each order once; item joins duplicate revenue. Cite docs/business_metrics.md, Joins and duplicate revenue.'
            correct = ('docs/business_metrics.md' in answer and 'joins and duplicate revenue' in answer
                       and 'once' in answer and 'search_documentation' in used)
        elif n==13:
            expected, correct = 'Fresh thread: ask which table the user means', '?' in answer and 'table' in answer and record['status']=='clarification_required'
        else:
            expected, correct = 'Acknowledge the thanks naturally', record['status']=='ok' and not used and any(s in answer for s in ('welcome','glad','happy','anytime','of course'))
    followups = ({'baseline':{3,4,8},'reproduction':set(),'validation':{5,10},'holdout':{1,3,5,6,7,8,10,13}})[group]
    checks['facts_and_evidence'] = bool(correct)
    return dict(group=group, id=index+1, question=question, expected=expected, actual=record['answer'],
                tools=[{'name':t['tool'],'arguments':t['arguments']} for t in tools],
                context=('pass' if correct else 'fail') if index in followups else 'standalone',
                checks=checks, passed=all(checks.values()))


def score(path, reference):
    indexes = defaultdict(int)
    previous = defaultdict(list)
    results = []
    for line in path.read_text().splitlines():
        record = json.loads(line)
        group = record['group']
        history = previous[record['conversation_id']]
        results.append(review(record, indexes[group], reference, history))
        history.extend(record['tools'])
        indexes[group] += 1
    for group, count in indexes.items():
        if count != sum(map(len,GROUPS[group])):
            raise ValueError(f'Incomplete {group} evaluation')
    if not results:
        raise ValueError('Empty evaluation')
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('responses', type=Path)
    parser.add_argument('reference', type=Path)
    args = parser.parse_args()
    results = score(args.responses,json.loads(args.reference.read_text()))
    print(json.dumps(results,indent=2,ensure_ascii=False))
    raise SystemExit(any(not row['passed'] for row in results))
