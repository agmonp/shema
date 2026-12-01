"""Phone <-> PC on the home network without a fixed address, and a PC that stays awake while it has work.

Discovery: the phone broadcasts one UDP datagram on the server's port ("SHEMA? <pair id>") and the PC answers
("SHEMA! <pair id> <port>") to the sender only. The pair id is a hash of the access code, so a phone that was paired
before (QR with an old IP) finds the PC again without pairing anew, and nobody on the network learns the code or can
list Shema PCs without it. The phone then checks the answer with its normal token request before using the address.

Keep-awake: Windows may sleep while a phone is sending or the worker is transcribing. touch() marks activity; a
thread asks Windows not to sleep (SetThreadExecutionState, as lifegraph keep_awake.py does) until AWAKE_S seconds
after the last activity. It does not keep the screen on and never wakes a PC that is already asleep.
"""
import hashlib
import os
import socket
import threading
import time

AWAKE_S = 600                    # stay awake this long after the last phone request / transcription step
_last = 0.0
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def pair_id(token: str) -> str:
    return hashlib.sha256(("shema-pair:" + token).encode()).hexdigest()[:16]


def answer(data: bytes, token: str, port: int):
    """The reply to one datagram, or None (not ours / another PC's phone)."""
    try:
        parts = data.decode("ascii", "replace").strip().split()
    except Exception:  # noqa: BLE001
        return None
    if len(parts) != 2 or parts[0] != "SHEMA?" or parts[1] != pair_id(token):
        return None
    return f"SHEMA! {parts[1]} {port}".encode("ascii")


def _responder(port, get_token, log):
    s = None
    while True:
        try:
            if s is None:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", port))
                log(f"discovery: listening on udp :{port}")
            data, addr = s.recvfrom(256)
            r = answer(data, get_token(), port)
            if r:
                s.sendto(r, addr)
                touch()
        except Exception as exc:  # noqa: BLE001
            log(f"discovery error {exc!r}")
            try:
                s and s.close()
            except Exception:  # noqa: BLE001
                pass
            s = None
            time.sleep(30)


def touch():
    global _last
    _last = time.time()


def _awake_loop(log):
    held = False
    while True:
        want = time.time() - _last < AWAKE_S
        if want != held and os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(
                    _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if want else 0))
                held = want
                log("keep-awake: " + ("on (phone / transcription active)" if want else "off"))
            except Exception as exc:  # noqa: BLE001
                log(f"keep-awake error {exc!r}")
                held = want
        time.sleep(20)


def start(port, get_token, log=print):
    threading.Thread(target=_responder, args=(port, get_token, log), daemon=True, name="discovery").start()
    threading.Thread(target=_awake_loop, args=(log,), daemon=True, name="keep-awake").start()
