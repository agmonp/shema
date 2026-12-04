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
_listening = False               # the responder holds its UDP socket (for the connect-a-phone readiness check)
_probe_ports = set()             # local ports of this PC's own probes: answered, but they do not keep the PC awake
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
    global _listening
    s = None
    while True:
        try:
            if s is None:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", port))
                _listening = True
                log(f"discovery: listening on udp :{port}")
            data, addr = s.recvfrom(256)
            r = answer(data, get_token(), port)
            if r:
                s.sendto(r, addr)
                if addr[1] not in _probe_ports:
                    touch()
        except Exception as exc:  # noqa: BLE001
            _listening = False
            log(f"discovery error {exc!r}")
            try:
                s and s.close()
            except Exception:  # noqa: BLE001
                pass
            s = None
            time.sleep(30)


def running():
    return _listening


def probe(ip, port, token, timeout=0.5):
    """Ask this PC's own responder the phone's question on its LAN address: True when the right answer comes back.
    The datagram goes to this machine's own address, so nothing leaves the PC."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    me = None
    try:
        s.settimeout(timeout)
        s.bind(("", 0))
        me = s.getsockname()[1]
        _probe_ports.add(me)
        want = f"SHEMA! {pair_id(token)} {port}".encode("ascii")
        s.sendto(f"SHEMA? {pair_id(token)}".encode("ascii"), (ip, port))
        end = time.time() + timeout
        while time.time() < end:
            data, _ = s.recvfrom(256)
            if data.strip() == want:
                return True
        return False
    except OSError:
        return False
    finally:
        _probe_ports.discard(me)
        s.close()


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
