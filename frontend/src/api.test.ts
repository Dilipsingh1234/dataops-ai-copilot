import { afterEach, expect, it, vi } from 'vitest'
import { api, ApiError } from './api'

afterEach(() => vi.unstubAllGlobals())

it('uses relative API paths, encoded pagination and CSRF headers', async () => {
  const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [], next_cursor: null }) })
  vi.stubGlobal('fetch', fetcher)
  await api.list('a %', 'next')
  expect(fetcher.mock.calls[0][0]).toBe('/api/conversations?search=a+%25&cursor=next')
  await api.rename('chat-1', 'Updated', 'csrf-value')
  expect(fetcher.mock.calls[1][0]).toBe('/api/conversations/chat-1')
  expect(fetcher.mock.calls[1][1].headers['X-CSRF-Token']).toBe('csrf-value')
  expect(fetcher.mock.calls[1][1].credentials).toBe('same-origin')
})

it('returns generic errors without exposing response contents', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 503 }))
  await expect(api.session()).rejects.toBeInstanceOf(ApiError)
})

it('submits a turn through the durable conversation route', async () => {
  const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: 'pending' }) })
  vi.stubGlobal('fetch', fetcher)
  await api.submitTurn('chat-1', 'Question', 'idempotency-key-123', 'csrf-value')
  expect(fetcher.mock.calls[0][0]).toBe('/api/conversations/chat-1/turns')
  expect(fetcher.mock.calls[0][1].headers['Idempotency-Key']).toBe('idempotency-key-123')
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ api_version: '1', question: 'Question', run_id: null, batch_id: null })
})
