import { describe, expect, it } from 'vitest'
import { assistantText, citedFacts, evidenceSections } from './responsePresentation'
import type { Message } from './api'

const saved = (content: string, status: string, specialist: Record<string, unknown>): Message => ({
  message_id: 'saved', sequence: 1, role: 'assistant', content, status,
  evidence: { supervisor_result: { specialist_result: specialist } }, context_data: null,
  created_at: '', updated_at: '',
})

describe('saved assistant responses', () => {
  it('renders the validated saved pipeline answer and its evidence', () => {
    const answer = { likely_cause: 'The extract task was missing a batch ID.', suggested_fix: 'Check the run configuration.', evidence_limitations: 'The log does not show where the configuration came from.', observed_evidence: ['batch_id was missing'], evidence_references: [{ task_id: 'extract_batch' }] }
    const message = saved(JSON.stringify(answer), 'completed', { status: 'ok', answer })
    message.evidence = { supervisor_result: { specialist: 'pipeline', specialist_result: { status: 'ok', answer } } }
    expect(assistantText(message)).toContain(answer.likely_cause)
    expect(assistantText(message)).toContain(answer.evidence_limitations)
    expect(evidenceSections(message).findings).toEqual(answer.observed_evidence)
    expect(evidenceSections(message).sources).toEqual(answer.evidence_references)
    message.content = JSON.stringify({ ...answer, likely_cause: 'Unverified claim' })
    expect(assistantText(message)).not.toContain('Unverified claim')
  })
  it('shows grounded partial RAG answers and missing-document limitations from saved results', () => {
    expect(assistantText(saved('Investigation result is available in the stored evidence.', 'partial', { answer: 'The documented validation step can fail.' }))).toBe('The documented validation step can fail.')
    expect(assistantText(saved('Investigation result is available in the stored evidence.', 'partial', { answer: '', limitations: ['No documentation evidence was found.'] }))).toBe('No documentation evidence was found.')
  })
  it('renders the saved JSONB fact with reordered keys and converts the verified cents value', () => {
    const content = '{"facts":[{"row":0,"column":0,"value":"1045.9964697315096251"}],"interpretation":"Using order_total_cents as the order value, the average order value is 1045.9964697315096251 cents."}'
    const message = saved(content, 'completed', { status: 'ok', answer: { facts: [{ row: 0, value: '1045.9964697315096251', column: 0 }], interpretation: 'Using order_total_cents as the order value, the average order value is 1045.9964697315096251 cents.' }, columns: ['average_order_value_cents'], rows: [['1045.9964697315096251']], generated_sql: 'SELECT AVG(order_total_cents) AS average_order_value_cents FROM orders;' })
    message.evidence = { supervisor_result: { specialist: 'text_to_sql', specialist_result: (message.evidence!.supervisor_result as Record<string, unknown>).specialist_result } }
    expect(assistantText(message)).toContain('approximately $10.46')
    expect(citedFacts(message)).toEqual(['average_order_value_cents: 1045.9964697315096251'])
    expect(evidenceSections(message).rows).toEqual([['1045.9964697315096251']])
    const specialist = (message.evidence!.supervisor_result as Record<string, unknown>).specialist_result as Record<string, unknown>
    message.content = '{invalid'
    expect(assistantText(message)).toBe('The average order value is approximately $10.46.')
    specialist.rows = [[1045.5]]
    expect(assistantText(message)).toBe('The average order value is approximately $10.46.')
    specialist.columns = ['unverified']
    expect(assistantText(message)).toMatch(/could not be displayed/)
    specialist.columns = ['average_order_value_cents']
    specialist.generated_sql = 'SELECT 1045 AS average_order_value_cents'
    expect(assistantText(message)).toMatch(/could not be displayed/)
    specialist.generated_sql = 'SELECT AVG(order_total_cents) AS average_order_value_cents FROM orders;'
    specialist.rows = [[null]]
    expect(assistantText(message)).toMatch(/could not be displayed/)
  })
  it('renders a structured scalar explanation and retains actual query data and limitations', () => {
    const answer = { facts: [{ row: 0, column: 0, value: '1045.996' }], interpretation: 'The average is approximately 1045.996 cents.' }
    const message = saved(JSON.stringify(answer), 'completed', { status: 'ok', answer, columns: ['average_cents'], rows: [['1045.996']], executed_sql: 'SELECT AVG(order_total_cents) FROM orders', limitations: ['Includes tax.'] })
    expect(assistantText(message)).toBe(answer.interpretation)
    expect(evidenceSections(message)).toMatchObject({ columns: ['average_cents'], rows: [['1045.996']], limitations: ['Includes tax.'] })
  })

  it('explains invalid SQL without asserting a result', () => {
    const message = saved('Investigation result is available in the stored evidence.', 'unavailable', { error: 'invalid_sql' })
    expect(assistantText(message)).toMatch(/could not be validated or executed/)
    expect(evidenceSections(message).diagnostics).toEqual({ error: 'invalid_sql' })
  })

  it('handles unavailable, partial and malformed answers without exposing JSON', () => {
    expect(assistantText(saved('Investigation result is available in the stored evidence.', 'unavailable', {}))).toMatch(/could not produce/)
    expect(assistantText(saved('Partial findings', 'partial', {}))).toBe('Partial findings')
    expect(assistantText(saved('{broken', 'completed', {}))).toMatch(/could not be displayed/)
    expect(assistantText(saved('{"unexpected":true}', 'completed', {}))).toMatch(/unsupported format/)
  })
})
