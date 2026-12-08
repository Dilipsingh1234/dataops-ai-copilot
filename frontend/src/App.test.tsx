import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { api, ApiError, type Message } from './api'

vi.mock('./api', async importOriginal => {
  const original = await importOriginal<typeof import('./api')>()
  return { ...original, api: { session: vi.fn(), login: vi.fn(), logout: vi.fn(), list: vi.fn(),
    create: vi.fn(), get: vi.fn(), rename: vi.fn(), remove: vi.fn(), messages: vi.fn(), submitTurn: vi.fn() } }
})

const first = { conversation_id: 'first', title: 'First chat', created_at: '2025-01-01', updated_at: '2025-01-01' }
const second = { conversation_id: 'second', title: 'Second chat', created_at: '2025-01-01', updated_at: '2025-01-01' }
const message = (id: string, content: string, status = 'completed', evidence: Record<string, unknown> | null = null): Message => ({
  message_id: id, sequence: 1, role: 'assistant', content, status, evidence, context_data: null,
  created_at: '2025-01-01', updated_at: '2025-01-01',
})

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.session).mockResolvedValue({ owner: 'local_user', csrf_token: 'csrf-1' })
  vi.mocked(api.list).mockResolvedValue({ items: [first, second], next_cursor: null })
  vi.mocked(api.get).mockImplementation(async id => id === 'first' ? first : second)
  vi.mocked(api.messages).mockResolvedValue({ items: [], next_cursor: null })
})

describe('local conversations', () => {
  it('restores an existing conversation from its URL after refresh', async () => {
    const id = '1786f141-1479-4c74-8993-62d946ef8129'
    window.history.replaceState(null, '', '?conversation=' + id)
    vi.mocked(api.messages).mockResolvedValue({ items: [message('m1', 'Previous investigation')], next_cursor: null })
    try {
      render(<App />)
      expect(await screen.findByText('Previous investigation')).toBeInTheDocument()
      expect(api.messages).toHaveBeenCalledWith(id, null, expect.any(AbortSignal))
    } finally {
      window.history.replaceState(null, '', '/')
    }
  })
  it('identifies the selected saved message in the evidence panel', async () => {
    vi.mocked(api.messages).mockResolvedValue({ items: [
      { ...message('one', 'First result', 'completed', { supervisor_result: { specialist_result: { limitations: ['First source'] } } }), sequence: 2 },
      { ...message('two', 'Second result', 'completed', { supervisor_result: { specialist_result: { limitations: ['Second source'] } } }), sequence: 4 },
    ], next_cursor: null })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    const buttons = await screen.findAllByRole('button', { name: /view evidence/i })
    await userEvent.click(buttons[0])
    expect(screen.getByText('Saved with assistant message 2')).toBeInTheDocument()
    await userEvent.click(buttons[1])
    expect(screen.getByText('Saved with assistant message 4')).toBeInTheDocument()
    expect(within(screen.getByRole('complementary', { name: /technical evidence/i })).getByText('Second source')).toBeInTheDocument()
  })
  it('renders a persisted SQL explanation and grounded facts after loading history', async () => {
    const answer = { facts: [{ row: 0, column: 0, value: '1045.996' }], interpretation: 'The average is 1045.996 cents.' }
    vi.mocked(api.messages).mockResolvedValue({ items: [message('sql', JSON.stringify(answer), 'completed', {
      supervisor_result: { specialist_result: { status: 'ok', answer, columns: ['average_cents'], rows: [['1045.996']], limitations: ['Includes tax.'] } },
    })], next_cursor: null })
    const view = render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    expect(await screen.findByText('The average is 1045.996 cents.')).toBeInTheDocument()
    expect(screen.getByText('average_cents: 1045.996')).toBeInTheDocument()
    expect(screen.queryByText('Includes tax.')).not.toBeInTheDocument()
    view.unmount()
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    expect(await screen.findByText('The average is 1045.996 cents.')).toBeInTheDocument()
  })
  it('restores a session and renders saved messages and returned evidence', async () => {
    vi.mocked(api.messages).mockResolvedValue({ items: [message('m1', 'Saved answer', 'partial', { supervisor_result: { specialist_result: { limitations: ['observed'] } } })], next_cursor: null })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    expect(await screen.findByText('Saved answer')).toBeInTheDocument()
    expect(screen.queryByText('partial')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /view evidence/i }))
    expect(within(screen.getByRole('complementary', { name: /technical evidence/i })).getByText(/observed/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Close evidence' })).toHaveFocus()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.getByRole('button', { name: 'Toggle evidence' })).toHaveFocus()
    expect(screen.getByRole('textbox', { name: /message composer/i })).toBeEnabled()
  })

  it('signs in after an expired session without persisting credentials', async () => {
    vi.mocked(api.session).mockRejectedValue(new ApiError(401))
    vi.mocked(api.login).mockResolvedValue({ owner: 'local_user', csrf_token: 'csrf-2' })
    render(<App />)
    await userEvent.type(await screen.findByLabelText(/local access credential/i), 'dummy-login')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(within(await screen.findByRole('complementary', { name: 'Conversation history' })).getByRole('button', { name: /new chat/i })).toBeInTheDocument()
    expect(api.login).toHaveBeenCalledWith('dummy-login')
    expect(localStorage.length).toBe(0)
  })

  it('shows a safe error for rejected login credentials', async () => {
    vi.mocked(api.session).mockRejectedValue(new ApiError(401))
    vi.mocked(api.login).mockRejectedValue(new ApiError(401))
    render(<App />)
    await userEvent.type(await screen.findByLabelText(/local access credential/i), 'dummy-login')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-in failed')
    expect(screen.getByLabelText(/local access credential/i)).toHaveValue('')
    expect(screen.getByRole('alert')).not.toHaveTextContent('dummy-login')
  })

  it('creates, renames and deletes conversations with the session CSRF token', async () => {
    vi.mocked(api.create).mockResolvedValue(first)
    vi.mocked(api.rename).mockResolvedValue({ ...first, title: 'Renamed' })
    vi.mocked(api.remove).mockResolvedValue({ status: 'deleted' })
    vi.spyOn(window, 'prompt').mockReturnValue('Renamed')
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<App />)
    await userEvent.click(within(await screen.findByRole('complementary', { name: 'Conversation history' })).getByRole('button', { name: /new chat/i }))
    expect(api.create).toHaveBeenCalledWith('csrf-1')
    const menu = await screen.findByLabelText('Options for First chat')
    fireEvent.click(menu)
    await userEvent.click(within(menu.parentElement!).getByRole('button', { name: 'Rename' }))
    expect(api.rename).toHaveBeenCalledWith('first', 'Renamed', 'csrf-1')
    await userEvent.click(within(menu.parentElement!).getByRole('button', { name: 'Delete' }))
    expect(api.remove).toHaveBeenCalledWith('first', 'csrf-1')
  })

  it('refreshes a stale CSRF token and asks for an explicit retry', async () => {
    vi.mocked(api.create).mockRejectedValue(new ApiError(403))
    vi.mocked(api.session).mockResolvedValueOnce({ owner: 'local_user', csrf_token: 'old' })
      .mockResolvedValueOnce({ owner: 'local_user', csrf_token: 'new' })
    render(<App />)
    await userEvent.click(within(await screen.findByRole('complementary', { name: 'Conversation history' })).getByRole('button', { name: /new chat/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Please try your action again')
    expect(api.create).toHaveBeenCalledTimes(1)
  })

  it('searches and loads another page', async () => {
    vi.mocked(api.list).mockImplementation(async (search, cursor) => cursor
      ? { items: [second], next_cursor: null }
      : { items: [first], next_cursor: 'page-2' })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /load more/i }))
    expect(await screen.findByRole('button', { name: /Second chat/i })).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/search conversations/i), 'orders')
    await waitFor(() => expect(api.list).toHaveBeenCalledWith('orders', null, expect.any(AbortSignal)))
  })

  it('does not display a stale message response after switching chats', async () => {
    let resolveFirst!: (value: {items: Message[]; next_cursor: null}) => void
    vi.mocked(api.messages).mockImplementation(id => id === 'first'
      ? new Promise(resolve => { resolveFirst = resolve })
      : Promise.resolve({ items: [message('m2', 'Second answer', 'unavailable')], next_cursor: null }))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.click(screen.getByRole('button', { name: /Second chat/i }))
    expect(await screen.findByText('Second answer')).toBeInTheDocument()
    resolveFirst({ items: [message('m1', 'Stale answer')], next_cursor: null })
    await waitFor(() => expect(screen.queryByText('Stale answer')).not.toBeInTheDocument())
  })

  it('loads complete message pages and shows saved status values', async () => {
    vi.mocked(api.messages).mockImplementation(async (_id, cursor) => cursor
      ? { items: [{ ...message('m2', 'Later message', 'interrupted'), sequence: 2 }], next_cursor: null }
      : { items: [message('m1', 'Earlier message', 'pending')], next_cursor: 'message-cursor' })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    expect(await screen.findByText('In progress')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /load more messages/i }))
    expect(await screen.findByText('Later message')).toBeInTheDocument()
    expect(screen.getByText('Interrupted')).toBeInTheDocument()
  })

  it('returns to sign-in on session expiry and reports a delete conflict', async () => {
    vi.mocked(api.remove).mockRejectedValue(new ApiError(409))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<App />)
    const menu = await screen.findByLabelText('Options for First chat')
    fireEvent.click(menu)
    await userEvent.click(within(menu.parentElement!).getByRole('button', { name: 'Delete' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('unfinished work')
    vi.mocked(api.messages).mockRejectedValue(new ApiError(401))
    await userEvent.click(screen.getByRole('button', { name: /First chat/i }))
    expect(await screen.findByLabelText(/local access credential/i)).toBeInTheDocument()
  })

  it('moves focus into the mobile drawer and closes it with Escape', async () => {
    render(<App />)
    const toggle = await screen.findByRole('button', { name: 'Open conversations', hidden: true })
    fireEvent.click(toggle)
    expect(screen.getByLabelText('Search conversations')).toHaveFocus()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })

  it('creates a chat for the first question and reuses it for a follow-up', async () => {
    vi.mocked(api.create).mockResolvedValue(first)
    vi.mocked(api.submitTurn).mockResolvedValue({ turn_id: 'turn', status: 'completed', created: true,
      assistant_status: 'completed', assistant_content: 'Saved answer', domain_status: 'ok', evidence: null })
    vi.mocked(api.messages).mockResolvedValue({ items: [message('m1', 'Saved answer')], next_cursor: null })
    render(<App />)
    const composer = await screen.findByRole('textbox', { name: /message composer/i })
    await userEvent.type(composer, 'First question{enter}')
    await waitFor(() => expect(api.submitTurn).toHaveBeenCalledTimes(1))
    await screen.findByText('Saved answer')
    const [id, question, key, csrf] = vi.mocked(api.submitTurn).mock.calls[0]
    expect([id, question, csrf]).toEqual(['first', 'First question', 'csrf-1'])
    expect(key).toMatch(/^[A-Za-z0-9_-]{16,128}$/)
    await userEvent.type(composer, 'Follow-up{enter}')
    await waitFor(() => expect(api.submitTurn).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.submitTurn).mock.calls[1][0]).toBe('first')
    expect(vi.mocked(api.submitTurn).mock.calls[1][2]).not.toBe(key)
    expect(api.create).toHaveBeenCalledTimes(1)
  })

  it('uses the same key only on a user-directed check after timeout', async () => {
    vi.mocked(api.submitTurn).mockRejectedValueOnce(new ApiError(504)).mockResolvedValueOnce({
      turn_id: 'turn', status: 'pending', created: false, assistant_status: null, assistant_content: null, domain_status: null, evidence: null,
    })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    const composer = screen.getByRole('textbox', { name: /message composer/i })
    await userEvent.type(composer, 'Check this{enter}')
    expect(await screen.findByText(/may still be running/i)).toBeInTheDocument()
    expect(screen.queryByText('A fresh conversation')).not.toBeInTheDocument()
    expect(api.submitTurn).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: 'Check this request' }))
    await waitFor(() => expect(api.submitTurn).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.submitTurn).mock.calls[1][2]).toBe(vi.mocked(api.submitTurn).mock.calls[0][2])
    expect(await screen.findByText(/still running/i)).toBeInTheDocument()
  })

  it('prevents repeated Enter while a request is in flight', async () => {
    let finish!: (value: Awaited<ReturnType<typeof api.submitTurn>>) => void
    vi.mocked(api.submitTurn).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    const composer = screen.getByRole('textbox', { name: /message composer/i })
    await userEvent.type(composer, 'One question{enter}')
    fireEvent.keyDown(composer, { key: 'Enter' })
    expect(api.submitTurn).toHaveBeenCalledTimes(1)
    finish({ turn_id: 'turn', status: 'completed', created: true, assistant_status: 'completed', assistant_content: 'answer', domain_status: 'ok', evidence: null })
    await waitFor(() => expect(screen.queryByText('Sending your question…')).not.toBeInTheDocument())
  })

  it.each([[0, /could not be confirmed/i], [404, /no longer available/i], [409, /conflicts|unresolved/i], [429, /service is busy/i], [503, /storage is unavailable/i]])('keeps a safe retry option for HTTP %s', async (status, description) => {
    vi.mocked(api.submitTurn).mockRejectedValue(new ApiError(status))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question{enter}')
    expect(await screen.findByText(description)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check this request' })).toBeInTheDocument()
  })

  it('does not overwrite a different chat when a turn completes late', async () => {
    let finish!: (value: Awaited<ReturnType<typeof api.submitTurn>>) => void
    vi.mocked(api.submitTurn).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    vi.mocked(api.messages).mockImplementation(async id => ({ items: [message(id, id === 'first' ? 'First history' : 'Second history')], next_cursor: null }))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await screen.findByText('First history')
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question{enter}')
    await userEvent.click(screen.getByRole('button', { name: /Second chat/i }))
    await screen.findByText('Second history')
    finish({ turn_id: 'turn', status: 'completed', created: true, assistant_status: 'completed', assistant_content: 'answer', domain_status: 'ok', evidence: null })
    await waitFor(() => expect(screen.getByText('Second history')).toBeInTheDocument())
    expect(screen.queryByText('First history')).not.toBeInTheDocument()
  })

  it('refreshes stale turn CSRF without replaying until the user checks', async () => {
    vi.mocked(api.submitTurn).mockRejectedValueOnce(new ApiError(403)).mockResolvedValueOnce({
      turn_id: 'turn', status: 'pending', created: false, assistant_status: null, assistant_content: null, domain_status: null, evidence: null,
    })
    vi.mocked(api.session).mockResolvedValueOnce({ owner: 'local_user', csrf_token: 'old' }).mockResolvedValueOnce({ owner: 'local_user', csrf_token: 'new' })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question{enter}')
    expect(await screen.findByRole('alert')).toHaveTextContent('Please try your action again')
    expect(api.submitTurn).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: 'Check this request' }))
    await waitFor(() => expect(api.submitTurn).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.submitTurn).mock.calls[1][2]).toBe(vi.mocked(api.submitTurn).mock.calls[0][2])
    expect(vi.mocked(api.submitTurn).mock.calls[1][3]).toBe('new')
  })

  it('returns to login after a turn receives 401', async () => {
    vi.mocked(api.submitTurn).mockRejectedValue(new ApiError(401))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question{enter}')
    expect(await screen.findByLabelText(/local access credential/i)).toBeInTheDocument()
  })

  it('accepts Shift+Enter without submitting', async () => {
    render(<App />)
    const composer = await screen.findByRole('textbox', { name: /message composer/i })
    await userEvent.type(composer, 'First line')
    await userEvent.type(composer, '{Shift>}{Enter}{/Shift}Second line')
    expect(composer).toHaveValue('First line\nSecond line')
    expect(api.submitTurn).not.toHaveBeenCalled()
  })

  it('does not claim completion when reloaded history ends with a user message', async () => {
    vi.mocked(api.messages).mockResolvedValue({ items: [{ ...message('m1', 'Saved question'), role: 'user' }], next_cursor: null })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    expect(await screen.findByText(/may still be running/i)).toBeInTheDocument()
    expect(screen.getByText(/Avoid resending the same question/)).toBeInTheDocument()
    expect(screen.getByText('saved')).toBeInTheDocument()
  })

  it('reports an interrupted terminal turn without claiming an answer', async () => {
    vi.mocked(api.submitTurn).mockResolvedValue({ turn_id: 'turn', status: 'interrupted', created: false,
      assistant_status: null, assistant_content: null, domain_status: null, evidence: null })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question{enter}')
    expect(await screen.findByRole('alert')).toHaveTextContent('without a saved answer')
  })

  it('does not dispatch twice on a rapid double click', async () => {
    let finish!: (value: Awaited<ReturnType<typeof api.submitTurn>>) => void
    vi.mocked(api.submitTurn).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: /First chat/i }))
    await userEvent.type(screen.getByRole('textbox', { name: /message composer/i }), 'Question')
    const button = screen.getByRole('button', { name: 'Send message' })
    fireEvent.click(button); fireEvent.click(button)
    expect(api.submitTurn).toHaveBeenCalledTimes(1)
    finish({ turn_id: 'turn', status: 'completed', created: true, assistant_status: 'completed', assistant_content: 'answer', domain_status: 'ok', evidence: null })
    await waitFor(() => expect(screen.queryByText('Sending your question…')).not.toBeInTheDocument())
  })
})
