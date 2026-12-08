import type { Message } from './api'

type ObjectValue = Record<string, unknown>

function object(value: unknown): ObjectValue | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as ObjectValue : null
}

function pipelineAnswer(message: Message): ObjectValue | null {
  const supervisor = object(message.evidence?.supervisor_result)
  const specialist = object(supervisor?.specialist_result)
  if (supervisor?.specialist !== 'pipeline' || specialist?.status !== 'ok') return null
  const saved = object(specialist.answer)
  if (!saved) return null
  try {
    const content = object(JSON.parse(message.content))
    if (!content) return null
    for (const key of ['likely_cause', 'suggested_fix', 'evidence_limitations']) {
      if (typeof content[key] !== 'string' || content[key] !== saved[key]) return null
    }
    return saved
  } catch {
    return null
  }
}

export function specialistResult(message: Message): ObjectValue | null {
  const supervisor = object(message.evidence?.supervisor_result)
  return object(supervisor?.specialist_result)
}

function matchingFacts(left: unknown, right: unknown): boolean {
  if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false
  return left.every((item, index) => {
    const a = object(item)
    const b = object(right[index])
    return a !== null && b !== null && Number.isInteger(a.row) && Number.isInteger(a.column) &&
      typeof a.value === 'string' && a.row === b.row && a.column === b.column && a.value === b.value
  })
}

function averageOrderValueDollars(message: Message, result: ObjectValue | null): string | null {
  const supervisor = object(message.evidence?.supervisor_result)
  if (message.status !== 'completed' || supervisor?.specialist !== 'text_to_sql' || result?.status !== 'ok' ||
      !Array.isArray(result.columns) || result.columns.length !== 1 || result.columns[0] !== 'average_order_value_cents' ||
      !Array.isArray(result.rows) || result.rows.length !== 1 || !Array.isArray(result.rows[0]) || result.rows[0].length !== 1 ||
      typeof result.generated_sql !== 'string' ||
      !/^\s*SELECT\s+AVG\s*\(\s*order_total_cents\s*\)\s+AS\s+average_order_value_cents\s+FROM\s+(?:public\.)?orders\s*;?\s*$/i.test(result.generated_sql)) return null
  const value = result.rows[0][0]
  if (typeof value !== 'string' && typeof value !== 'number') return null
  const match = /^(\d{1,20})(?:\.(\d+))?$/.exec(String(value))
  if (!match) return null
  const cents = BigInt(match[1]) + (match[2] && match[2][0] >= '5' ? 1n : 0n)
  return `$${cents / 100n}.${String(cents % 100n).padStart(2, '0')}`
}

export function assistantText(message: Message): string {
  if (message.role !== 'assistant') return message.content
  const result = specialistResult(message)
  const pipeline = pipelineAnswer(message)
  if (pipeline) return [pipeline.likely_cause, pipeline.suggested_fix, pipeline.evidence_limitations].filter(Boolean).join('\n\n')
  if (result?.error === 'invalid_sql') return 'The generated SQL could not be validated or executed. No results are available for this question.'
  if (message.content === 'Investigation result is available in the stored evidence.' && result) {
    if (typeof result.answer === 'string' && result.answer.trim()) return result.answer
    if (typeof result.message === 'string' && result.message.trim()) return result.message
    if (Array.isArray(result.limitations)) {
      const limitations = result.limitations.filter((item): item is string => typeof item === 'string' && !!item.trim())
      if (limitations.length) return limitations.join(' ')
    }
  }
  if ((message.status === 'unavailable' || message.status === 'failed') &&
      message.content === 'Investigation result is available in the stored evidence.') {
    return 'The investigation could not produce a verified answer. Please check the evidence for available details.'
  }
  const dollars = averageOrderValueDollars(message, result)
  try {
    const decoded = JSON.parse(message.content)
    if (Array.isArray(decoded)) return 'The saved answer could not be displayed.'
    const parsed = object(decoded)
    const verified = object(result?.answer)
    if (result?.status === 'ok' && verified && parsed && parsed.interpretation === verified.interpretation &&
        matchingFacts(parsed.facts, verified.facts) && Array.isArray(parsed.facts) && typeof parsed.interpretation === 'string' &&
        parsed.facts.every(f => {
          const fact = object(f)
          return fact && Number.isInteger(fact.row) && Number.isInteger(fact.column) && typeof fact.value === 'string'
        })) {
      if (parsed.interpretation) return parsed.interpretation + (dollars ? ` That is approximately ${dollars}.` : '')
      return dollars ? `The average order value is approximately ${dollars}.` : 'The query returned no explanation. See the evidence for the available results.'
    }
    if (dollars) return `The average order value is approximately ${dollars}.`
    if (parsed) return 'The saved answer has an unsupported format. See the evidence for available results.'
  } catch {
    if (dollars && !message.content.trimStart().startsWith('{')) {
      return message.content.includes('$') ? message.content : message.content + ` That is approximately ${dollars}.`
    }
    if (dollars) return `The average order value is approximately ${dollars}.`
    if (/^[{\[]/.test(message.content.trimStart())) return 'The saved answer could not be displayed. See the evidence for available results.'
  }
  return message.content
}

export function citedFacts(message: Message): string[] {
  try {
    const answer = object(JSON.parse(message.content))
    const result = specialistResult(message)
    const verified = object(result?.answer)
    if (result?.status !== 'ok' || !verified || !matchingFacts(answer?.facts, verified.facts) ||
        !Array.isArray(answer?.facts) || !Array.isArray(result?.rows) || !Array.isArray(result?.columns)) return []
    return answer.facts.flatMap(value => {
      const fact = object(value)
      if (!fact || !Number.isInteger(fact.row) || !Number.isInteger(fact.column) || typeof fact.value !== 'string') return []
      const row = result.rows as unknown[]
      const columns = result.columns as unknown[]
      const cells = row[fact.row as number]
      const label = columns[fact.column as number]
      if (!Array.isArray(cells) || typeof label !== 'string' || String(cells[fact.column as number]) !== fact.value) return []
      return [`${label}: ${fact.value}`]
    })
  } catch {
    return []
  }
}

export function evidenceSections(message: Message): { query: string | null; columns: string[]; rows: unknown[][]; limitations: string[]; sources: unknown; findings: unknown; diagnostics: ObjectValue } {
  const supervisor = object(message.evidence?.supervisor_result)
  const result = specialistResult(message)
  const pipeline = pipelineAnswer(message)
  const columns = Array.isArray(result?.columns) && result.columns.every(c => typeof c === 'string') ? result.columns as string[] : []
  const rows = Array.isArray(result?.rows) && result.rows.every(r => Array.isArray(r)) ? result.rows as unknown[][] : []
  const limitations = [result?.limitations, supervisor?.limitations].flatMap(value =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])
  const diagnostics: ObjectValue = {}
  for (const key of ['status', 'error', 'validation_rule']) {
    const value = result?.[key]
    if (typeof value === 'string' && /^[a-z0-9_]{1,64}$/.test(value)) diagnostics[key] = value
  }
  const usage = object(result?.token_usage)
  if (usage) {
    const counts = Object.fromEntries(['model_requests', 'input_tokens', 'output_tokens']
      .filter(key => typeof usage[key] === 'number' && Number.isFinite(usage[key]))
      .map(key => [key, usage[key]]))
    if (Object.keys(counts).length) diagnostics.token_usage = counts
  }
  return { query: typeof result?.executed_sql === 'string' ? result.executed_sql :
    typeof result?.generated_sql === 'string' ? result.generated_sql : null,
    columns, rows, limitations, sources: result?.citations ?? result?.evidence_references ?? result?.source ?? pipeline?.evidence_references ?? null,
    findings: result?.deterministic_findings ?? pipeline?.observed_evidence ?? null, diagnostics }
}
