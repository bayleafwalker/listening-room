"""Helper of listening-uxq-s-acceptance.py: the real session socket server over the session test double, as its own process.

    uxq_s_session_server.py SOCKET STATE_DIR

The probe's mini-player part kills this process to "kill the service" and starts it again to bring the service back.
No real player is started: the backend is the session suite's FakeBackend. Prints READY once the socket answers.
"""
from pathlib import Path
import sys
import threading

sock, state = sys.argv[1], sys.argv[2]
import room_session  # noqa: E402
import session_service  # noqa: E402
from test_listening_session import FakeBackend  # noqa: E402

controller = room_session.Controller(FakeBackend(), Path(state))
controller._home_action = lambda *_: None
controller._route_preferred = lambda: None
service = session_service.Service(controller)
server, _descriptor = session_service.make_server(sock, service)
assert server is not None, 'the socket is locked by another server'
threading.Thread(target=session_service.refresh_loop, args=(controller, threading.Event()), daemon=True).start()
print('READY', flush=True)
server.serve_forever()
