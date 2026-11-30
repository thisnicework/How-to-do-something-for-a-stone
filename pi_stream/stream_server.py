#!/usr/bin/env python3
"""Raspberry Pi camera MJPEG streaming server (no extra packages needed).

Runs `rpicam-vid` only while at least one client is connected.
  /            simple web page with the live view
  /stream      multipart MJPEG stream
  /snapshot.jpg  latest single frame
"""
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8000
WIDTH, HEIGHT, FPS, QUALITY = 1280, 720, 25, 60
IDLE_STOP_SECONDS = 5

SOI, EOI = b"\xff\xd8", b"\xff\xd9"


class Camera:
    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.frame = None
        self.frame_id = 0
        self.clients = 0
        self.proc = None
        self.last_client_time = time.time()
        threading.Thread(target=self._reaper, daemon=True).start()

    def acquire(self):
        with self.lock:
            self.clients += 1
            self.last_client_time = time.time()
            if self.proc is None or self.proc.poll() is not None:
                self._start()

    def release(self):
        with self.lock:
            self.clients = max(0, self.clients - 1)
            self.last_client_time = time.time()

    def _start(self):
        cmd = [
            "rpicam-vid", "--nopreview", "-t", "0", "--codec", "mjpeg",
            "--width", str(WIDTH), "--height", str(HEIGHT),
            "--framerate", str(FPS), "--quality", str(QUALITY),
            "--inline", "-o", "-",
        ]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
        )
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _reader(self, proc):
        buf = b""
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                start = buf.find(SOI)
                if start < 0:
                    buf = b""
                    break
                end = buf.find(EOI, start + 2)
                if end < 0:
                    buf = buf[start:]
                    break
                frame = buf[start:end + 2]
                buf = buf[end + 2:]
                with self.cond:
                    self.frame = frame
                    self.frame_id += 1
                    self.cond.notify_all()

    def _reaper(self):
        while True:
            time.sleep(1)
            with self.lock:
                idle = self.clients == 0 and time.time() - self.last_client_time > IDLE_STOP_SECONDS
                if idle and self.proc is not None and self.proc.poll() is None:
                    self.proc.terminate()
                    self.proc = None
                    self.frame = None

    def wait_frame(self, last_id, timeout=10):
        with self.cond:
            end = time.time() + timeout
            while self.frame_id == last_id or self.frame is None:
                remaining = end - time.time()
                if remaining <= 0:
                    return None, last_id
                self.cond.wait(remaining)
            return self.frame, self.frame_id


camera = Camera()

PAGE = b"""<!doctype html><meta charset=utf-8><title>Pi Camera</title>
<body style="margin:0;background:#111;display:flex;justify-content:center">
<img src="/stream" style="max-width:100vw;max-height:100vh"></body>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)
        elif self.path.startswith("/snapshot"):
            camera.acquire()
            try:
                frame, _ = camera.wait_frame(-1, timeout=10)
            finally:
                camera.release()
            if frame is None:
                self.send_error(503, "camera not ready")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            self.wfile.write(frame)
        elif self.path.startswith("/stream"):
            self.send_response(200)
            self.send_header("Age", "0")
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
            self.end_headers()
            camera.acquire()
            last_id = -1
            try:
                while True:
                    frame, last_id = camera.wait_frame(last_id)
                    if frame is None:
                        continue
                    self.wfile.write(b"--FRAME\r\nContent-Type: image/jpeg\r\n")
                    self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(frame))
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                camera.release()
        else:
            self.send_error(404)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    print(f"Streaming on port {PORT}", flush=True)
    server.serve_forever()
