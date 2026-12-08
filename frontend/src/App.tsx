import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type Conversation, type Message } from './api'
import { assistantText, citedFacts, evidenceSections } from './responsePresentation'

type AuthState = 'checking' | 'signed-out' | 'signed-in'
type PendingTurn = { question: string; key: string; knownMessageIds: string[]; state: 'sending' | 'pending' | 'uncertain'; message: string }

function friendlyError(error: unknown): string {
  if (error instanceof ApiError && error.status === 409) return 'This conversation has unfinished work and cannot be deleted yet.'
  if (error instanceof ApiError && error.status === 422) return 'Please check your input and try again.'
  return 'Something went wrong. Please try again.'
}

export default function App() {
  const [auth, setAuth] = useState<AuthState>('checking')
  const [csrf, setCsrf] = useState('')
  const [password, setPassword] = useState('')
  const [loginBusy, setLoginBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [search, setSearch] = useState('')
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [listCursor, setListCursor] = useState<string | null>(null)
  const [listLoading, setListLoading] = useState(false)
  const [selected, setSelected] = useState<string | null>(() => {
    const id = new URL(window.location.href).searchParams.get('conversation')
    return id && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id) ? id : null
  })
  const [selectedConversation, setSelectedConversation] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [messageCursor, setMessageCursor] = useState<string | null>(null)
  const [messagesLoading, setMessagesLoading] = useState(false)
  const [evidence, setEvidence] = useState<Message | null>(null)
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [evidenceOpen, setEvidenceOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [pendingTurns, setPendingTurns] = useState<Record<string, PendingTurn>>({})
  const pendingRef = useRef<Record<string, PendingTurn>>({})
  const sendingRef = useRef(false)
  const selectedRef = useRef<string | null>(null)
  const sessionGeneration = useRef(0)
  selectedRef.current = selected
  const activeRequest = useRef(0)
  const listRequest = useRef(0)
  const menuButton = useRef<HTMLButtonElement>(null)
  const evidenceButton = useRef<HTMLButtonElement>(null)
  const evidenceCloseButton = useRef<HTMLButtonElement>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const composerInput = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (evidenceOpen) evidenceCloseButton.current?.focus()
  }, [evidenceOpen])

  useEffect(() => {
    if (sidebarOpen) searchInput.current?.focus()
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape') return
      if (sidebarOpen) { setSidebarOpen(false); menuButton.current?.focus() }
      else if (evidenceOpen) { setEvidenceOpen(false); evidenceButton.current?.focus() }
    }
    window.addEventListener('keydown', closeOnEscape)
    return () => window.removeEventListener('keydown', closeOnEscape)
  }, [sidebarOpen, evidenceOpen])

  useEffect(() => {
    const url = new URL(window.location.href)
    if (selected) url.searchParams.set('conversation', selected)
    else url.searchParams.delete('conversation')
    window.history.replaceState(null, '', url)
  }, [selected])

  const signOut = useCallback(() => {
    sessionGeneration.current += 1
    selectedRef.current = null
    pendingRef.current = {}; setPendingTurns({}); setDraft('')
    setAuth('signed-out'); setCsrf(''); setSelected(null); setSelectedConversation(null); setMessages([])
    setConversations([]); setEvidence(null); setListCursor(null); setMessageCursor(null)
    activeRequest.current += 1; listRequest.current += 1
  }, [])

  const handleError = useCallback(async (error: unknown, mutation = false) => {
    if (error instanceof DOMException && error.name === 'AbortError') return
    if (error instanceof ApiError && error.status === 401) {
      signOut(); setNotice('Your session has ended. Please sign in again.'); return
    }
    if (mutation && error instanceof ApiError && error.status === 403) {
      try {
        const session = await api.session()
        setCsrf(session.csrf_token)
        setNotice('Your security token was refreshed. Please try your action again.')
      } catch (refreshError) {
        if (refreshError instanceof ApiError && refreshError.status === 401) signOut()
        setNotice('Your session could not be refreshed. Please sign in again if needed.')
      }
      return
    }
    setNotice(friendlyError(error))
  }, [signOut])

  useEffect(() => {
    let active = true
    api.session().then(session => { if (active) { setCsrf(session.csrf_token); setAuth('signed-in') } })
      .catch(error => { if (active) { setAuth('signed-out'); if (!(error instanceof ApiError && error.status === 401)) setNotice('The service is unavailable. Please try again.') } })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (auth !== 'signed-in') return
    const controller = new AbortController()
    const requestId = ++listRequest.current
    setListLoading(true)
    const timer = window.setTimeout(() => {
      api.list(search, null, controller.signal).then(page => {
        if (requestId === listRequest.current) { setConversations(page.items); setListCursor(page.next_cursor) }
      }).catch(error => { if (requestId === listRequest.current) void handleError(error) }).finally(() => { if (requestId === listRequest.current) setListLoading(false) })
    }, 250)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [auth, search, refresh, handleError])

  useEffect(() => {
    if (!selected || auth !== 'signed-in') return
    const controller = new AbortController()
    const requestId = ++activeRequest.current
    setMessages([]); setSelectedConversation(null); setMessageCursor(null); setEvidence(null); setMessagesLoading(true)
    Promise.all([api.get(selected, controller.signal), api.messages(selected, null, controller.signal)]).then(([conversation, page]) => {
      if (requestId === activeRequest.current) { setSelectedConversation(conversation); setMessages(page.items); setMessageCursor(page.next_cursor) }
    }).catch(error => { if (requestId === activeRequest.current) void handleError(error) }).finally(() => { if (requestId === activeRequest.current) setMessagesLoading(false) })
    return () => { controller.abort(); activeRequest.current += 1 }
  }, [selected, auth, handleError])

  async function login(event: React.FormEvent) {
    event.preventDefault(); setLoginBusy(true); setNotice('')
    try { const session = await api.login(password); setPassword(''); setCsrf(session.csrf_token); setAuth('signed-in') }
    catch (error) { setPassword(''); setNotice(error instanceof ApiError && error.status === 401 ? 'Sign-in failed. Check your credential.' : 'Sign-in is unavailable. Please try again.') }
    finally { setLoginBusy(false) }
  }

  async function mutate(action: () => Promise<void>) {
    setBusy(true); setNotice('')
    try { await action() } catch (error) { await handleError(error, true) } finally { setBusy(false) }
  }

  async function create() {
    await mutate(async () => { const conversation = await api.create(csrf); setSearch(''); setSelected(conversation.conversation_id); setSidebarOpen(false); setRefresh(value => value + 1) })
  }

  async function rename(conversation: Conversation) {
    const title = window.prompt('Rename conversation', conversation.title)
    if (title === null || title === conversation.title) return
    if (!title.trim() || [...title].length > 120 || new TextEncoder().encode(title).length > 480) { setNotice('Enter a title of up to 120 characters.'); return }
    await mutate(async () => { const updated = await api.rename(conversation.conversation_id, title, csrf); if (selected === updated.conversation_id) setSelectedConversation(updated); setRefresh(value => value + 1) })
  }

  async function remove(conversation: Conversation) {
    if (!window.confirm(`Delete “${conversation.title}”? This removes its saved messages.`)) return
    await mutate(async () => { await api.remove(conversation.conversation_id, csrf); if (selected === conversation.conversation_id) { setSelected(null); setSelectedConversation(null); setMessages([]); setEvidence(null) }; setRefresh(value => value + 1) })
  }

  async function loadMoreConversations() {
    if (!listCursor || listLoading) return
    const requestId = listRequest.current
    setListLoading(true)
    try { const page = await api.list(search, listCursor); if (requestId === listRequest.current) { setConversations(previous => [...previous, ...page.items.filter(item => !previous.some(old => old.conversation_id === item.conversation_id))]); setListCursor(page.next_cursor) } }
    catch (error) { if (requestId === listRequest.current) await handleError(error) } finally { if (requestId === listRequest.current) setListLoading(false) }
  }

  async function loadMoreMessages() {
    if (!selected || !messageCursor || messagesLoading) return
    const requestId = activeRequest.current
    setMessagesLoading(true)
    try { const page = await api.messages(selected, messageCursor); if (requestId === activeRequest.current) { setMessages(previous => [...previous, ...page.items]); setMessageCursor(page.next_cursor) } }
    catch (error) { if (requestId === activeRequest.current) await handleError(error) } finally { if (requestId === activeRequest.current) setMessagesLoading(false) }
  }

  function savePending(id: string, value: PendingTurn | null) {
    const next = { ...pendingRef.current }
    if (value) next[id] = value
    else delete next[id]
    pendingRef.current = next
    setPendingTurns(next)
  }

  async function refreshMessages(id: string, generation: number) {
    if (selectedRef.current !== id || generation !== sessionGeneration.current) return
    const requestId = ++activeRequest.current
    try {
      const page = await api.messages(id, null)
      if (requestId === activeRequest.current && selectedRef.current === id && generation === sessionGeneration.current) {
        setMessages(page.items); setMessageCursor(page.next_cursor)
        if (page.next_cursor) setNotice('More saved messages are available. Load more to see the latest messages.')
      }
    } catch (error) {
      if (requestId === activeRequest.current && generation === sessionGeneration.current) await handleError(error)
    }
  }

  async function sendTurn(existing?: { id: string; turn: PendingTurn }) {
    if (sendingRef.current) return
    const question = existing?.turn.question ?? draft
    if (!question.trim() || question.includes('\u0000') || [...question].length > 2000) {
      setNotice('Enter a question of up to 2,000 characters.')
      return
    }
    if (!existing && selected && pendingRef.current[selected]) return
    sendingRef.current = true
    setSending(true)
    const generation = sessionGeneration.current
    let id = existing?.id ?? selected
    let turn = existing?.turn
    try {
      if (!id) {
        const conversation = await api.create(csrf)
        if (generation !== sessionGeneration.current) return
        id = conversation.conversation_id
        if (selectedRef.current === null) { selectedRef.current = id; setSelected(id); setSelectedConversation(conversation) }
        setSearch(''); setRefresh(value => value + 1)
      }
      if (!turn) {
        turn = { question, key: crypto.randomUUID(), knownMessageIds: selectedRef.current === id ? messages.map(item => item.message_id) : [], state: 'sending', message: 'Sending your question…' }
        setDraft('')
        if (composerInput.current) composerInput.current.style.height = '30px'
      } else {
        turn = { ...turn, state: 'sending', message: 'Checking your request…' }
      }
      savePending(id, turn)
      const result = await api.submitTurn(id, turn.question, turn.key, csrf)
      if (generation !== sessionGeneration.current) return
      if (result.status === 'pending' || result.status === 'unknown') {
        savePending(id, { ...turn, state: 'pending', message: result.status === 'unknown' ? 'The outcome is unresolved. Check this request again later.' : 'The investigation is still running. Check this request again later.' })
      } else {
        savePending(id, null)
        if (result.status === 'interrupted' || result.status === 'failed') setNotice('This investigation ended without a saved answer.')
      }
      await refreshMessages(id, generation)
      setRefresh(value => value + 1)
    } catch (error) {
      if (generation !== sessionGeneration.current) return
      if (id && turn) {
        let message = 'The result could not be confirmed. Retry this same request or reload the conversation.'
        if (error instanceof ApiError && error.status === 504) message = 'The response timed out. The investigation may still be running. Check this same request later.'
        if (error instanceof ApiError && error.status === 503) message = 'The service or result storage is unavailable. The turn may remain unresolved; check this same request later.'
        if (error instanceof ApiError && error.status === 429) message = 'The service is busy. Retry this same request when it is available.'
        if (error instanceof ApiError && error.status === 409) message = 'Another turn is unresolved or this request conflicts. Check the conversation before retrying.'
        if (error instanceof ApiError && error.status === 404) message = 'This conversation is no longer available.'
        savePending(id, { ...turn, state: 'uncertain', message })
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) await handleError(error, true)
      } else {
        await handleError(error, true)
        if (!(error instanceof ApiError && (error.status === 401 || error.status === 403))) setNotice('The conversation could not be created. Refresh the history before trying again.')
      }
    } finally {
      sendingRef.current = false
      setSending(false)
    }
  }

  if (auth === 'checking') return <main className="login-screen"><p role="status">Checking your session…</p></main>
  if (auth === 'signed-out') return <main className="login-screen"><section className="login-card"><div className="brand-mark">✦</div><p className="eyebrow">DATAOPS COPILOT</p><h1>Your workspace for<br />clearer data operations.</h1><p className="muted">Sign in to access your saved conversations.</p><form onSubmit={login}><label htmlFor="credential">Local access credential</label><input id="credential" type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} required /><button className="primary full" disabled={loginBusy}>{loginBusy ? 'Signing in…' : 'Sign in'}</button></form>{notice && <p className="notice" role="alert">{notice}</p>}</section><p className="login-caption">Your conversations stay in your local workspace.</p></main>

  const current = selectedConversation ?? conversations.find(item => item.conversation_id === selected)
  const pending = selected ? pendingTurns[selected] : undefined
  const pendingSaved = pending && messages.some(message => message.role === 'user' && message.content === pending.question && !pending.knownMessageIds.includes(message.message_id))
  return <div className="app-shell">
    {sidebarOpen && <button className="backdrop" aria-label="Close conversations" onClick={() => { setSidebarOpen(false); menuButton.current?.focus() }} />}
    <aside id="conversation-sidebar" className={`sidebar ${sidebarOpen ? 'open' : ''}`} aria-label="Conversation history">
      <div className="sidebar-brand"><span className="brand-mark small">✦</span><span>DataOps <strong>Copilot</strong></span><button className="icon-button mobile-close" aria-label="Close conversations" onClick={() => { setSidebarOpen(false); menuButton.current?.focus() }}>×</button></div>
      <button className="new-chat" onClick={create} disabled={busy}><span>＋</span> New chat <span className="new-arrow">↗</span></button>
      <div className="search-wrap"><span aria-hidden="true">⌕</span><input ref={searchInput} aria-label="Search conversations" placeholder="Search conversations" maxLength={120} value={search} onChange={event => setSearch(event.target.value)} /></div>
      <div className="sidebar-section"><span>CONVERSATIONS</span><span>{conversations.length > 0 ? conversations.length : ''}</span></div>
      <nav className="conversation-list" aria-label="Saved conversations">
        {listLoading && conversations.length === 0 && <p className="sidebar-hint" role="status">Loading conversations…</p>}
        {!listLoading && conversations.length === 0 && <p className="sidebar-hint">{search ? 'No matching conversations.' : 'Your conversations will appear here.'}</p>}
        {conversations.map(conversation => <div className={`conversation-row ${selected === conversation.conversation_id ? 'active' : ''}`} key={conversation.conversation_id}>
          <button className="conversation-select" aria-current={selected === conversation.conversation_id ? 'page' : undefined} onClick={() => { setSelected(conversation.conversation_id); setSidebarOpen(false) }}><span aria-hidden="true">▤</span><span className="truncate">{conversation.title}</span></button>
          <details className="row-menu"><summary aria-label={`Options for ${conversation.title}`}>···</summary><div><button disabled={busy} onClick={() => rename(conversation)}>Rename</button><button disabled={busy} onClick={() => remove(conversation)}>Delete</button></div></details>
        </div>)}
        {listCursor && <button className="load-more" disabled={listLoading} onClick={loadMoreConversations}>{listLoading ? 'Loading…' : 'Load more'}</button>}
      </nav>
      <div className="sidebar-bottom"><div className="avatar">L</div><div><strong>Local workspace</strong><span>Private development session</span></div><button className="icon-button" aria-label="Sign out" title="Sign out" disabled={busy} onClick={() => mutate(async () => { await api.logout(csrf); signOut() })}>↪</button></div>
    </aside>
    <main className="workspace">
      <header className="topbar"><div className="topbar-left"><button ref={menuButton} className="icon-button menu-toggle" aria-label="Open conversations" aria-controls="conversation-sidebar" aria-expanded={sidebarOpen} onClick={() => setSidebarOpen(true)}>☰</button><span className="top-title">{current?.title ?? 'DataOps Copilot'}</span><span className="top-tag">LOCAL WORKSPACE</span></div><button ref={evidenceButton} className={`evidence-toggle ${evidenceOpen ? 'selected' : ''}`} aria-label="Toggle evidence" aria-expanded={evidenceOpen} onClick={() => setEvidenceOpen(value => !value)}><span aria-hidden="true">☷</span> <span className="evidence-label">Evidence</span></button></header>
      {notice && <div className="banner" role="alert"><span>{notice}</span><button aria-label="Dismiss notification" onClick={() => setNotice('')}>×</button></div>}
      <div className="workspace-content"><section className="chat-area" aria-label="Chat conversation">
        {!selected ? <div className="welcome"><div className="welcome-mark">✦</div><p className="eyebrow">YOUR DATAOPS WORKSPACE</p><h1>Good to see you.</h1><p>Select a conversation or start a new chat to explore your workspace.</p><button className="primary" onClick={create} disabled={busy}>＋ &nbsp; Start a new chat</button><div className="welcome-note"><span>✧</span> Your saved conversations are available in the sidebar.</div></div> : <div className="messages" aria-live="polite">
          {messagesLoading && messages.length === 0 && <p className="muted" role="status">Loading messages…</p>}
          {!messagesLoading && messages.length === 0 && !pending && <div className="empty-chat"><div className="welcome-mark">✦</div><h2>A fresh conversation</h2><p>Saved messages for this chat will appear here.</p></div>}
          {messages.map(message => <article className={`message ${message.role}`} key={message.message_id}><div className="message-avatar">{message.role === 'user' ? 'L' : '✦'}</div><div className="message-body"><div className="message-heading"><strong>{message.role === 'user' ? 'You' : 'DataOps Copilot'}</strong>{message.role === 'user' && message.status === 'completed' && <span>saved</span>}
          {message.status === 'pending' && <span>In progress</span>}
          {message.status === 'interrupted' && <span>Interrupted</span>}</div><div className="message-bubble">{message.role === 'assistant'
            ? <Markdown remarkPlugins={[remarkGfm]} skipHtml components={{ img: () => null, a: ({children}) => <span>{children}</span> }}>{assistantText(message)}</Markdown>
            : message.content}{message.role === 'assistant' && citedFacts(message).length > 0 && <ul>{citedFacts(message).map((fact, index) => <li key={index}>{fact}</li>)}</ul>}</div>{(message.evidence || message.context_data) && <button className="view-evidence" onClick={() => { setEvidence(message); setEvidenceOpen(true) }}>View evidence ↗</button>}</div></article>)}
          {!pending && !messageCursor && messages.length > 0 && messages[messages.length - 1].role === 'user' && <div className="turn-progress" role="status">No saved assistant response is visible. The turn may still be running or may have ended without a saved answer. Avoid resending the same question while its status is uncertain.</div>}
          {pending && !pendingSaved && <article className="message user"><div className="message-avatar">L</div><div className="message-body"><div className="message-heading"><strong>You</strong><span>pending</span></div><div className="message-bubble">{pending.question}</div></div></article>}
          {pending && <div className="turn-progress" role="status"><span>{pending.message}</span>{pending.state !== 'sending' && selected && <><button onClick={() => sendTurn({ id: selected, turn: pending })}>Check this request</button><span>Checking uses the same key and may start work if the request was not accepted.</span></>}</div>}
          {messageCursor && <button className="load-more message-more" disabled={messagesLoading} onClick={loadMoreMessages}>{messagesLoading ? 'Loading…' : 'Load more messages'}</button>}
        </div>}
        <div className="composer-area"><div className="composer"><textarea ref={composerInput} aria-label="Message composer" placeholder="Message DataOps Copilot" value={draft} maxLength={4000} onChange={event => { setDraft(event.target.value); event.target.style.height = 'auto'; event.target.style.height = `${Math.min(event.target.scrollHeight, 160)}px` }} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void sendTurn() } }} /><button aria-label="Send message" disabled={!draft.trim() || !!pending || sending} onClick={() => sendTurn()}>↑</button></div><p>{sending && !pending ? 'Preparing your conversation…' : 'Enter to send · Shift + Enter for a new line'}</p></div>
      </section>
      {evidenceOpen && <aside className="evidence-panel" aria-label="Technical evidence"><div className="panel-heading"><div><p className="eyebrow">INVESTIGATION DETAILS</p><h2>Evidence</h2></div><button ref={evidenceCloseButton} className="icon-button" aria-label="Close evidence" onClick={() => { setEvidenceOpen(false); evidenceButton.current?.focus() }}>×</button></div>{evidence ? <EvidenceDetails message={evidence} /> : <div className="evidence-empty"><div>▤</div><h3>No evidence selected</h3><p>Choose “View evidence” on a saved message to see its details.</p></div>}</aside>}
      </div>
    </main>
  </div>
}

function EvidenceDetails({ message }: { message: Message }) {
  const supervisor = message.evidence?.supervisor_result as { tool_results?: { tool: string; arguments: unknown; result: unknown }[] } | undefined
  if (Array.isArray(supervisor?.tool_results) && supervisor.tool_results.length) {
    return <div className="evidence-content">{supervisor.tool_results.map((entry, index) =>
      <details key={index}><summary>{entry.tool.replaceAll('_', ' ')}</summary>
        <pre>{JSON.stringify({ parameters: entry.arguments, evidence: entry.result }, null, 2)}</pre></details>)}</div>
  }
  const { query, columns, rows, limitations, sources, findings, diagnostics } = evidenceSections(message)
  return <div className="evidence-content">
    <p className="muted">Saved with {message.role} message {message.sequence}</p>
    {query && <section><h3>Query</h3><pre>{query}</pre></section>}
    {columns.length > 0 && <section><h3>Data</h3><pre>{JSON.stringify({ columns, rows }, null, 2)}</pre></section>}
    {sources != null && <section><h3>Sources</h3><pre>{JSON.stringify(sources, null, 2)}</pre></section>}
    {findings != null && <section><h3>Findings</h3><pre>{JSON.stringify(findings, null, 2)}</pre></section>}
    {limitations.length > 0 && <section><h3>Limitations</h3><ul>{limitations.map((item, i) => <li key={i}>{item}</li>)}</ul></section>}
    {Object.keys(diagnostics).length > 0 && <details><summary>Details</summary><pre>{JSON.stringify(diagnostics, null, 2)}</pre></details>}
    {!query && !columns.length && !sources && !findings && !limitations.length && !Object.keys(diagnostics).length && <p>No supported evidence details are available for display.</p>}
  </div>
}
