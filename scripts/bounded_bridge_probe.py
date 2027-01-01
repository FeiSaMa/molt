"""ThinkPad smoke test. Run inside the documented disposable namespace only."""

import socket
from threading import Thread

from molt.bounded_host import SOCKET
from molt.bounded_run import _require
from scripts.bounded_bridge import bridge
from scripts.verify_bounded_execution_mock import isolated, opencode

if __name__ == "__main__":
    isolated()
    with socket.socket() as listener, socket.socket() as trap:
        trap.bind(("127.0.0.1", 0))
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        worker = Thread(target=bridge, args=(listener, SOCKET), daemon=True)
        worker.start()
        result = opencode(listener.getsockname()[1], trap.getsockname()[1])
        worker.join(2)
        print(result)
        _require(not worker.is_alive() and result["rc"] == 0 and result["verified"])
