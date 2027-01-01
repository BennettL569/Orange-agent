"""Orange local server: FastAPI (127.0.0.1 only), REST + SSE, DBOS durable jobs.

Entry points:

* :func:`orange_server.app.create_app` — the ASGI application (``app.state.orange`` is the
  :class:`~orange_server.state.AppState`);
* ``python -m orange_server`` (:mod:`orange_server.__main__`) — run / detach / stop / status, see
  :mod:`orange_server.lifecycle` for ``~/.orange/server.json``, the instance lock and the sockets.
"""

__version__ = "0.1.0"

#: Major version of the REST + SSE API (``GET /api/version`` → ``api_version``); see ``orange_cli.sdk.API_VERSION``.
API_VERSION = 2
#: Oldest client (CLI / web) this server still talks to.
MIN_CLIENT_VERSION = "0.1.0"
