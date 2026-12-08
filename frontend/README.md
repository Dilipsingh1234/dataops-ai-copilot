# Local frontend

Configure the local login credential and restricted conversation database credentials in the ignored `.env` file, using `.env.example` for the variable names. The database must have migration 004 applied and the restricted `conversation_app` and `conversation_session_app` roles provisioned through the reviewed setup. Start FastAPI from the project root:

```sh
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

From this directory run:

```sh
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. Vite proxies `/api` to the loopback backend. The session cookie is HttpOnly and the CSRF token remains in memory. This is a local development prototype. CORS is not authentication and the service is not approved for unauthenticated public deployment.

The composer uses a new in-memory idempotency key for each question. After a timeout or uncertain result, use **Check this request** to retry the same key. The backend may still be working, and the UI does not automatically retry. A full page reload loses the key. Reload saved messages to inspect the conversation, but the current history API does not expose the pending turn state or recover a lost key.

An unresolved turn can continue to block new turns in that conversation. Recovery requires a trusted operator to establish that the worker has stopped before using the separately controlled database recovery operation. An HTTP timeout alone does not establish this, and the interface does not provide an automatic recovery action.

Run `npm test`, `npm run typecheck`, and `npm run build` for verification.
