"""Control a running ReadAloud from a terminal or a desktop shortcut (starts it if needed).

    readaloud                    start the background service
    readaloud settings           open the settings window
    readaloud read_selection     read the highlighted text (any hotkey action works here:
                                 read_clipboard, pause_resume, stop, next_voice, faster, slower, quit)
    readaloud say "Some text"    read this text
    readaloud status             is it running, and what is it doing?

Imports only light standard modules, so a shortcut responds at once.
"""
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

PORT = 47891
HERE = Path(__file__).resolve().parent
ACTIONS = ("read_selection", "read_clipboard", "pause_resume", "stop", "next_voice",
           "faster", "slower", "open_settings", "quit")


def send(msg: dict) -> dict:
    with socket.create_connection(("127.0.0.1", PORT), timeout=3) as s:
        s.sendall(json.dumps(msg).encode())
        s.shutdown(socket.SHUT_WR)
        data = b""
        while part := s.recv(65536):
            data += part
    return json.loads(data or b"{}")


def launch(script: str) -> None:
    subprocess.Popen([sys.executable, str(HERE / script)], cwd=str(HERE), start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "start"
    if cmd == "start":
        launch("readaloud.py")
        return 0
    if cmd in ("settings", "open_settings"):
        launch("readaloud_gui.py")
        return 0
    if cmd == "say":
        msg = {"cmd": "speak", "text": " ".join(argv[1:])}
    elif cmd == "status":
        msg = {"cmd": "status"}
    elif cmd in ACTIONS:
        msg = {"cmd": "action", "name": cmd}
    else:
        print(__doc__)
        return 0 if cmd in ("-h", "--help", "help") else 2
    try:
        reply = send(msg)
    except OSError:
        if cmd in ("status", "stop", "quit", "pause_resume"):
            print("ReadAloud isn't running")
            return 1
        launch("readaloud.py")
        for _ in range(50):
            time.sleep(0.2)
            try:
                reply = send(msg)
                break
            except OSError:
                continue
        else:
            print("ReadAloud did not start; see ~/.config/readaloud/readaloud.log")
            return 1
    if cmd == "status":
        print("running,", reply.get("state"))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
