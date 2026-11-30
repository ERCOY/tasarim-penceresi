"""Bağımlılıksız, tek istemcili küçük bir WebSocket sunucusu.

Arka plan iş parçacığında çalışır; gelen mesajları bir kuyruğa koyar.
Blender API'sine burada asla dokunulmaz (yalnızca ana iş parçacığı dokunur).
"""

import base64
import hashlib
import queue
from collections import deque
import socket
import struct
import threading

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_PAYLOAD = 32 * 1024 * 1024

OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA

# Kuyruğa giren olay türleri
EV_CONNECTED = "connected"
EV_DISCONNECTED = "disconnected"
EV_TEXT = "text"
EV_BINARY = "binary"
EV_ERROR = "error"


class _Client:
    """Gönderim arka planda, sırayla yapılır (Blender büyük mesaj gönderirken takılmaz).
    Anahtarlı mesajlarda (ör. aynı objenin şekli) kuyrukta henüz gitmemiş eski sürüm
    yenisiyle DEĞİŞTİRİLİR: gereksiz eski kareler hiç gönderilmez."""

    def __init__(self, sock):
        self.sock = sock
        self.alive = True
        self._queue = deque()          # (anahtar|None, çerçeve baytları)
        self._cond = threading.Condition()
        self._sender = threading.Thread(target=self._send_loop, name="KameraKopruSend", daemon=True)
        self._sender.start()

    @staticmethod
    def _frame(opcode, payload: bytes) -> bytes:
        n = len(payload)
        if n < 126:
            header = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        return header + payload

    def send(self, opcode, payload: bytes, key=None):
        if not self.alive:
            return
        frame = self._frame(opcode, payload)
        with self._cond:
            if key is not None:
                for i, (k, _f) in enumerate(self._queue):
                    if k == key:
                        self._queue[i] = (key, frame)   # eski sürümün yerine geç
                        self._cond.notify()
                        return
            self._queue.append((key, frame))
            self._cond.notify()

    def queued_bytes(self):
        with self._cond:
            return sum(len(f) for _k, f in self._queue)

    def drop(self, keys):
        """Kuyrukta bekleyen, verilen anahtarlı mesajları atar (ör. silinen objenin şekli)."""
        with self._cond:
            self._queue = deque(item for item in self._queue if item[0] not in keys)

    def _send_loop(self):
        while True:
            with self._cond:
                while self.alive and not self._queue:
                    self._cond.wait(0.5)
                if not self.alive and not self._queue:
                    return
                _key, frame = self._queue.popleft()
            try:
                self.sock.sendall(frame)
            except OSError:
                self.alive = False
                return

    def send_text(self, text: str, key=None):
        self.send(OP_TEXT, text.encode("utf-8"), key)

    def close(self):
        if self.alive:
            try:
                self.sock.sendall(self._frame(OP_CLOSE, b""))
            except OSError:
                pass
        self.alive = False
        with self._cond:
            self._queue.clear()
            self._cond.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("bağlantı kapandı")
        buf.extend(chunk)
    return bytes(buf)


class Server:
    def __init__(self, port: int):
        self.port = port
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self._listen = None
        self._thread = None
        self._running = False
        self._client = None
        self._client_lock = threading.Lock()

    # ------------------------------------------------------------ yaşam döngüsü
    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", self.port))
        s.listen(2)
        s.settimeout(0.5)
        self._listen = s
        self._running = True
        self._thread = threading.Thread(target=self._accept_loop, name="KameraKopruAccept", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        with self._client_lock:
            if self._client:
                self._client.close()
                self._client = None
        if self._listen:
            try:
                self._listen.close()
            except OSError:
                pass
            self._listen = None

    @property
    def client(self):
        return self._client

    def send_text(self, text: str, key=None):
        c = self._client
        if c and c.alive:
            c.send_text(text, key)

    def send_binary(self, data: bytes, key=None):
        c = self._client
        if c and c.alive:
            c.send(OP_BIN, data, key)

    def queued_bytes(self):
        c = self._client
        return c.queued_bytes() if c and c.alive else 0

    def drop(self, keys):
        c = self._client
        if c and c.alive:
            c.drop(set(keys))

    # ------------------------------------------------------------ iş parçacıkları
    def _accept_loop(self):
        while self._running:
            try:
                sock, addr = self._listen.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=self._client_loop, args=(sock, addr),
                             name="KameraKopruClient", daemon=True).start()

    def _handshake(self, sock):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                return False
            data += chunk
            if len(data) > 65536:
                return False
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = head.split("\r\n")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        key = headers.get("sec-websocket-key")
        if headers.get("upgrade", "").lower() != "websocket" or not key:
            return False
        accept = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        sock.sendall(("HTTP/1.1 101 Switching Protocols\r\n"
                      "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        return True

    def _client_loop(self, sock, addr):
        try:
            if not self._handshake(sock):
                sock.close()
                return
        except OSError:
            sock.close()
            return

        client = _Client(sock)
        with self._client_lock:
            # Yeni bağlanan tablet eskisinin yerini alır.
            old, self._client = self._client, client
        if old:
            old.close()
        self.events.put((EV_CONNECTED, f"{addr[0]}:{addr[1]}"))

        frag_op, frag_buf = None, bytearray()
        reason = "bağlantı kapandı"
        try:
            while self._running and client.alive:
                b1, b2 = _recv_exact(sock, 2)
                fin = b1 & 0x80
                op = b1 & 0x0F
                masked = b2 & 0x80
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", _recv_exact(sock, 2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", _recv_exact(sock, 8))[0]
                if n > _MAX_PAYLOAD:
                    raise ConnectionError("mesaj çok büyük")
                mask = _recv_exact(sock, 4) if masked else None
                payload = _recv_exact(sock, n) if n else b""
                if mask:
                    payload = _unmask(payload, mask)

                if op == OP_PING:
                    client.send(OP_PONG, payload)
                    continue
                if op == OP_PONG:
                    continue
                if op == OP_CLOSE:
                    code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 0
                    reason = f"tablet bağlantıyı kapattı (kod {code})"
                    break
                if op in (OP_TEXT, OP_BIN):
                    if fin:
                        self._deliver(op, payload)
                    else:
                        frag_op, frag_buf = op, bytearray(payload)
                elif op == OP_CONT and frag_op is not None:
                    frag_buf.extend(payload)
                    if len(frag_buf) > _MAX_PAYLOAD:
                        raise ConnectionError("mesaj çok büyük")
                    if fin:
                        self._deliver(frag_op, bytes(frag_buf))
                        frag_op, frag_buf = None, bytearray()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as exc:
            reason = f"ağ bağlantısı koptu ({type(exc).__name__})"
        except (OSError, ConnectionError, ValueError) as exc:
            reason = str(exc)
            if client.alive and self._running and str(exc) != "bağlantı kapandı":
                self.events.put((EV_ERROR, str(exc)))
        finally:
            client.close()
            with self._client_lock:
                is_current = self._client is client
                if is_current:
                    self._client = None
            if is_current:
                self.events.put((EV_DISCONNECTED, reason))

    def _deliver(self, op, payload):
        if op == OP_TEXT:
            self.events.put((EV_TEXT, payload.decode("utf-8", "replace")))
        else:
            self.events.put((EV_BINARY, payload))


def _unmask(payload: bytes, mask: bytes) -> bytes:
    n = len(payload)
    if n == 0:
        return payload
    # Hızlı XOR: maskeyi tam uzunluğa yayıp tamsayı olarak XOR'la.
    full = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "little") ^ int.from_bytes(full, "little")).to_bytes(n, "little")
