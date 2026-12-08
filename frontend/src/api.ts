export interface Conversation {
  conversation_id: string
  title: string
  created_at: string
  updated_at: string
}

export interface Message {
  message_id: string
  sequence: number
  role: 'user' | 'assistant'
  content: string
  status: string
  evidence: Record<string, unknown> | null
  context_data: Record<string, unknown> | null
  created_at: string
  updated_at: string
}

export interface Page<T> { items: T[]; next_cursor: string | null }
export interface Session { owner: string; csrf_token: string }
export interface TurnResult {
  turn_id: string
  status: 'pending' | 'unknown' | 'completed' | 'failed' | 'interrupted'
  created: boolean
  assistant_status: string | null
  assistant_content: string | null
  domain_status: string | null
  evidence: Record<string, unknown> | null
}

export class ApiError extends Error {
  constructor(public readonly status: number) { super('Request failed') }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, { ...options, credentials: 'same-origin' })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0)
  }
  if (!response.ok) throw new ApiError(response.status)
  return response.json() as Promise<T>
}

function mutation(method: string, csrf: string, body?: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }) }
}

function query(parameters: Record<string, string | null>): string {
  const values = new URLSearchParams()
  for (const [key, value] of Object.entries(parameters)) if (value) values.set(key, value)
  const result = values.toString()
  return result ? `?${result}` : ''
}

export const api = {
  session: () => request<Session>('/session'),
  login: (credential: string) => request<Session>('/session/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ credential }),
  }),
  logout: (csrf: string) => request<{ status: string }>('/session/logout', mutation('POST', csrf)),
  list: (search: string, cursor: string | null, signal?: AbortSignal) =>
    request<Page<Conversation>>(`/conversations${query({ search, cursor })}`, { signal }),
  create: (csrf: string) => request<Conversation>('/conversations', mutation('POST', csrf, {})),
  get: (id: string, signal?: AbortSignal) => request<Conversation>(`/conversations/${encodeURIComponent(id)}`, { signal }),
  rename: (id: string, title: string, csrf: string) =>
    request<Conversation>(`/conversations/${encodeURIComponent(id)}`, mutation('PATCH', csrf, { title })),
  remove: (id: string, csrf: string) => request<{ status: string }>(`/conversations/${encodeURIComponent(id)}`, mutation('DELETE', csrf)),
  messages: (id: string, cursor: string | null, signal?: AbortSignal) =>
    request<Page<Message>>(`/conversations/${encodeURIComponent(id)}/messages${query({ cursor })}`, { signal }),
  submitTurn: (id: string, question: string, key: string, csrf: string) => {
    const options = mutation('POST', csrf, { api_version: '1', question, run_id: null, batch_id: null })
    return request<TurnResult>(`/conversations/${encodeURIComponent(id)}/turns`, {
      ...options, headers: { ...options.headers, 'Idempotency-Key': key },
    })
  },
}
