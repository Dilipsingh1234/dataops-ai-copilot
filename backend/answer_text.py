"""Readable conversation text derived from specialist evidence."""


def response_text(result):
    """Select existing specialist text while retaining the complete result as evidence."""
    specialist = result.get('specialist_result')
    answer = result.get('message')
    sections = result.get('sections')
    if not answer and isinstance(sections, list):
        parts = []
        for section in sections:
            if not isinstance(section, dict) or section.get('specialist') not in ('pipeline', 'data_quality'):
                continue
            part = response_text({'specialist': section['specialist'], 'specialist_result': section.get('result')})
            parts.append(('Pipeline: ' if section['specialist'] == 'pipeline' else 'Data quality: ') + part)
        limitations = result.get('limitations')
        if isinstance(limitations, list):
            parts.extend(item for item in limitations if isinstance(item, str) and item.strip())
        if parts:
            answer = '\n\n'.join(parts)
    if isinstance(specialist, dict):
        answer = specialist.get('answer') or specialist.get('grounded_explanation') or specialist.get('message') or answer
        if result.get('specialist') == 'data_quality':
            names = {'loaded.duplicate_ids': 'duplicate IDs', 'loaded.foreign_keys': 'foreign-key references',
                     'loaded.nonnegative_amounts': 'nonnegative amounts', 'loaded.order_arithmetic': 'order totals',
                     'loaded.required_values': 'required values', 'loaded.store_tax_rate': 'store tax rates'}
            selected = {item.get('rule_id') for item in specialist.get('evidence_references', []) if isinstance(item, dict)}
            findings = specialist.get('deterministic_findings')
            source = specialist.get('audit_scope') or {}
            if (source.get('kind') == 'loaded_business_data' and isinstance(findings, list)
                    and len(findings) > 1 and specialist.get('audit_status') == 'complete'
                    and all(finding.get('outcome') == 'pass' for finding in findings)
                    and (not selected or len(selected) == len(findings))):
                return f"All {len(findings)} data quality checks passed for the loaded data."
            if isinstance(findings, list) and selected:
                summaries = []
                for finding in findings:
                    if not isinstance(finding, dict):
                        continue
                    rule, count = finding.get('rule_id'), finding.get('affected_count')
                    if rule in selected and rule in names and type(count) is int and count >= 0:
                        summaries.append(f"The {names[rule]} check found {count} affected records.")
                if summaries:
                    answer = ' '.join(summaries)
        if result.get('specialist') == 'text_to_sql' and isinstance(specialist.get('rows'), list):
            interpretation = answer.get('interpretation') if isinstance(answer, dict) else None
            if specialist.get('status') == 'ok' and isinstance(interpretation, str) and interpretation.strip() and not specialist.get('truncated'):
                return interpretation.strip()
            columns, rows = specialist.get('columns'), specialist['rows']
            if not rows:
                return 'No records matched your question.'
            if columns and all(isinstance(row, list) and len(row) == len(columns) for row in rows):
                if ('store_name' in columns and 'order_count' in columns
                        and set(columns) <= {'store_id', 'store_name', 'order_count'}
                        and not specialist.get('truncated') and len(rows) <= 8):
                    names = [row[columns.index('store_name')] for row in rows]
                    counts = [row[columns.index('order_count')] for row in rows]
                    if len(set(names)) == len(names) and all(type(n) is int for n in counts):
                        return '\n'.join(f"{name}: {count:,} {'order' if count == 1 else 'orders'}"
                                          for name, count in zip(names, counts))
                lines = [', '.join(f"{label.replace('_', ' ')}: {value}" for label, value in zip(columns, row))
                         for row in rows[:8]]
                if len(rows) > 8 or specialist.get('truncated'):
                    lines.append(f"Showing the first {len(lines)} results.")
                return '\n'.join(lines)
        if isinstance(answer, dict) and result.get('specialist') == 'pipeline':
            parts = [answer.get(key) for key in ('likely_cause', 'suggested_fix', 'evidence_limitations')]
            refs = answer.get('evidence_references') or []
            if refs and isinstance(refs[0], dict) and all(refs[0].get(key) for key in ('dag_id', 'task_id', 'run_id')):
                ref = refs[0]
                parts.insert(0, f"{ref['dag_id']} failed in {ref['task_id']} (run {ref['run_id']}).")
            answer = '\n\n'.join(part for part in parts if isinstance(part, str) and part.strip())
        if not answer:
            limitations = specialist.get('limitations')
            if isinstance(limitations, list):
                answer = ' '.join(item for item in limitations if isinstance(item, str) and item.strip())
    if isinstance(answer, str) and answer.strip():
        return answer
    if result.get('status') == 'clarification_required':
        return 'Which data, documentation, or pipeline would you like to investigate?'
    return 'I could not produce a verified answer from the available evidence.'
