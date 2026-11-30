#!/usr/bin/env python3
"""GUI viewer (Windows / macOS) for the Raspberry Pi camera stream (Tkinter + Pillow)."""
import io
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import messagebox

from PIL import Image, ImageTk

from observer import DEFAULT_MODEL, Observer, is_none

SOI, EOI = b"\xff\xd8", b"\xff\xd9"
DEFAULT_HOST = "lana.local"
DEFAULT_PORT = "8000"
IS_WINDOWS = sys.platform == "win32"
UI_FONT = "Malgun Gothic" if IS_WINDOWS else "Helvetica"

# Windows speech (built-in System.Speech). The text is passed through an
# environment variable so it is never parsed as PowerShell code.
# Exit code 2 = no Korean voice installed.
NO_KOREAN_VOICE = 2
WINDOWS_TTS = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$v = $s.GetInstalledVoices() | "
    "Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'ko-KR' } | "
    "Select-Object -First 1; "
    "if (-not $v) { exit 2 }; "
    "$s.SelectVoice($v.VoiceInfo.Name); "
    "$s.Speak($env:STONE_TTS_TEXT)"
)


def start_speech(text):
    """Start speaking Korean text in a child process and return it."""
    if IS_WINDOWS:
        return subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_TTS],
            env={**os.environ, "STONE_TTS_TEXT": text},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    return subprocess.Popen(["say", "-v", "Yuna", text])


class StreamReader(threading.Thread):
    """Reads the MJPEG stream and keeps only the latest decoded frame."""

    def __init__(self, url):
        super().__init__(daemon=True)
        self.url = url
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.latest = None  # PIL image
        self.error = None
        self.frames = 0

    def run(self):
        try:
            # .local names can resolve to an unreachable IPv6 link-local address
            # first, so resolve to IPv4 explicitly.
            parts = urllib.parse.urlsplit(self.url)
            try:
                ip = socket.gethostbyname(parts.hostname)
                url = self.url.replace(parts.hostname, ip, 1)
            except OSError:
                url = self.url
            resp = urllib.request.urlopen(url, timeout=10)
            buf = b""
            while not self.stop_event.is_set():
                chunk = resp.read(32768)
                if not chunk:
                    raise ConnectionError("스트림이 종료되었습니다")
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
                    data = buf[start:end + 2]
                    buf = buf[end + 2:]
                    try:
                        img = Image.open(io.BytesIO(data))
                        img.load()
                    except Exception:
                        continue
                    with self.lock:
                        self.latest = img
                        self.frames += 1
        except Exception as exc:  # noqa: BLE001
            if not self.stop_event.is_set():
                self.error = str(exc)

    def stop(self):
        self.stop_event.set()

    def take(self):
        with self.lock:
            img, self.latest = self.latest, None
            return img


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Raspberry Pi 카메라 뷰어")
        self.geometry("1360x700")
        self.minsize(900, 420)
        self.reader = None
        self.last_image = None
        self.photo = None
        self.fps_count = 0
        self.fps_time = time.time()

        bar = tk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        tk.Label(bar, text="주소").pack(side="left")
        self.host = tk.Entry(bar, width=22)
        self.host.insert(0, DEFAULT_HOST)
        self.host.pack(side="left", padx=4)
        tk.Label(bar, text="포트").pack(side="left")
        self.port = tk.Entry(bar, width=6)
        self.port.insert(0, DEFAULT_PORT)
        self.port.pack(side="left", padx=4)
        self.btn = tk.Button(bar, text="연결", width=8, command=self.toggle)
        self.btn.pack(side="left", padx=6)
        tk.Button(bar, text="사진 저장", command=self.save_snapshot).pack(side="left")
        self.status = tk.Label(bar, text="연결 안 됨", anchor="e")
        self.status.pack(side="right")

        body = tk.Frame(self)
        body.pack(fill="both", expand=True)
        self.view = tk.Label(body, bg="#111", fg="#888", text="[연결]을 눌러 시작하세요")
        self.view.pack(side="left", fill="both", expand=True)

        # --- stone observer panel ---
        panel = tk.Frame(body, width=360)
        panel.pack(side="right", fill="y", padx=(6, 8), pady=(0, 8))
        panel.pack_propagate(False)
        tk.Label(panel, text="돌 관찰 분석", font=(UI_FONT, 14, "bold")).pack(anchor="w")
        ctl = tk.Frame(panel)
        ctl.pack(fill="x", pady=4)
        self.obs_btn = tk.Button(ctl, text="분석 시작", command=self.toggle_observer)
        self.obs_btn.pack(side="left")
        self.voice = tk.BooleanVar(value=True)
        tk.Checkbutton(ctl, text="음성", variable=self.voice,
                       command=self.on_voice_toggle).pack(side="left", padx=8)
        self.obs_status = tk.Label(panel, text="분석 중지됨", anchor="w", fg="#666")
        self.obs_status.pack(fill="x")
        txt_frame = tk.Frame(panel)
        txt_frame.pack(fill="both", expand=True, pady=(4, 0))
        scroll = tk.Scrollbar(txt_frame)
        scroll.pack(side="right", fill="y")
        self.log = tk.Text(txt_frame, wrap="word", state="disabled", yscrollcommand=scroll.set,
                           font=(UI_FONT, 12), padx=6, pady=6)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.log.yview)
        self.log.tag_config("time", foreground="#888")
        self.log.tag_config("head", font=(UI_FONT, 12, "bold"))

        self.observer = None
        self.obs_queue = queue.Queue()
        self.speech_queue = queue.Queue()
        self.speech_proc = None
        self.voice_on = True
        threading.Thread(target=self.speech_worker, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Return>", lambda e: self.toggle())
        self.after(15, self.update_frame)
        self.after(200, self.poll_observer)

    def toggle(self):
        if self.reader:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        url = f"http://{self.host.get().strip()}:{self.port.get().strip()}/stream"
        self.reader = StreamReader(url)
        self.reader.start()
        self.btn.config(text="연결 해제")
        self.status.config(text="연결 중…")
        self.fps_count, self.fps_time = 0, time.time()

    def disconnect(self, message="연결 안 됨"):
        if self.reader:
            self.reader.stop()
            self.reader = None
        self.btn.config(text="연결")
        self.status.config(text=message)
        self.view.config(image="", text="[연결]을 눌러 시작하세요")
        self.photo = None

    def update_frame(self):
        if self.reader:
            if self.reader.error:
                err = self.reader.error
                self.disconnect(f"오류: {err}")
            else:
                img = self.reader.take()
                if img is not None:
                    self.last_image = img
                    self.fps_count += 1
                    w, h = max(self.view.winfo_width(), 1), max(self.view.winfo_height(), 1)
                    scale = min(w / img.width, h / img.height)
                    size = (max(int(img.width * scale), 1), max(int(img.height * scale), 1))
                    self.photo = ImageTk.PhotoImage(img.resize(size, Image.BILINEAR))
                    self.view.config(image=self.photo, text="")
                    now = time.time()
                    if now - self.fps_time >= 1:
                        fps = self.fps_count / (now - self.fps_time)
                        self.status.config(text=f"{img.width}x{img.height}  {fps:.0f} fps")
                        self.fps_count, self.fps_time = 0, now
        self.after(15, self.update_frame)

    def save_snapshot(self):
        if self.last_image is None:
            messagebox.showinfo("사진 저장", "저장할 화면이 없습니다. 먼저 연결해 주세요.")
            return
        folder = Path.home() / "Pictures" / "PiCamera"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"pi_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        self.last_image.convert("RGB").save(path, quality=95)
        self.status.config(text=f"저장됨: {path.name}")

    # ---- stone observer ----
    def toggle_observer(self):
        if self.observer:
            self.observer.stop()
            self.observer = None
            self.obs_btn.config(text="분석 시작")
            self.obs_status.config(text="분석 중지됨")
            self.stop_speaking()
            return
        host = self.host.get().strip()
        self.observer = Observer(
            on_result=lambda r: self.obs_queue.put(("result", r)),
            on_status=lambda s: self.obs_queue.put(("status", s)),
            model=DEFAULT_MODEL, host=host,
        )
        self.observer.start()
        self.obs_btn.config(text="분석 중지")

    def poll_observer(self):
        try:
            while True:
                kind, payload = self.obs_queue.get_nowait()
                if kind == "status":
                    self.obs_status.config(text=payload)
                else:
                    self.show_result(payload)
        except queue.Empty:
            pass
        self.after(200, self.poll_observer)

    def show_result(self, r):
        self.log.config(state="normal")
        self.log.insert("end", f"[{r['time']}] ", "time")
        self.log.insert("end", f"확신도 {r['confidence']:.2f}\n", "time")
        has_camera_note = not is_none(r.get("camera_advice"))
        rows = [("화질", "image_quality"), ("관찰", "observation"),
                ("변화", "changes"), ("개선점", "advice")]
        if has_camera_note:
            rows.append(("촬영", "camera_advice"))
        for label, key in rows:
            self.log.insert("end", f"{label}  ", "head")
            self.log.insert("end", f"{r[key]}\n")
        self.log.insert("end", "\n")
        self.log.see("end")
        self.log.config(state="disabled")
        if self.voice.get():
            if has_camera_note and r["confidence"] < 0.4:
                # Photo unusable: say what to fix on the camera, not stone advice.
                parts = [f"사진이 불분명합니다. {r['camera_advice']}"]
            else:
                parts = [r["observation"]]
                if "변화 없음" not in r["changes"]:
                    parts.append(r["changes"])
                parts.append(r["advice"])
                if has_camera_note:
                    parts.append(r["camera_advice"])
            self.speech_queue.put(" ".join(parts))

    def on_voice_toggle(self):
        # The speech thread must not touch Tk variables, so mirror the value.
        self.voice_on = self.voice.get()
        if not self.voice_on:
            self.stop_speaking()

    def speech_worker(self):
        while True:
            text = self.speech_queue.get()
            if not self.voice_on:
                continue
            try:
                self.speech_proc = start_speech(text)
                code = self.speech_proc.wait()
            except OSError as exc:
                self.obs_queue.put(("status", f"음성 오류: {exc}"))
                continue
            if IS_WINDOWS and code == NO_KOREAN_VOICE:
                self.obs_queue.put(("status", "한국어 음성이 없습니다 (README 참고)"))

    def stop_speaking(self):
        while not self.speech_queue.empty():
            try:
                self.speech_queue.get_nowait()
            except queue.Empty:
                break
        if self.speech_proc and self.speech_proc.poll() is None:
            self.speech_proc.terminate()

    def on_close(self):
        if self.observer:
            self.observer.stop()
        self.stop_speaking()
        self.disconnect()
        self.destroy()


def selftest(host, port, count=60):
    reader = StreamReader(f"http://{host}:{port}/stream")
    reader.start()
    start = time.time()
    while reader.frames < count and time.time() - start < 30 and not reader.error:
        time.sleep(0.05)
    elapsed = time.time() - start
    reader.stop()
    if reader.error or reader.frames == 0:
        print("FAIL", reader.error)
        return 1
    size = reader.latest.size if reader.latest else "?"
    print(f"OK frames={reader.frames} in {elapsed:.1f}s ({reader.frames / elapsed:.1f} fps) size={size}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        sys.exit(selftest(DEFAULT_HOST, DEFAULT_PORT))
    App().mainloop()
