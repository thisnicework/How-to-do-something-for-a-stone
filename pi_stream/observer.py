#!/usr/bin/env python3
"""Stone observer: periodically grabs a frame from the Pi camera, asks a local
vision LLM (Ollama) to analyse the stone seriously, and reports back.

CLI:  python3 observer.py --once            analyse one frame and print it
      python3 observer.py --image file.jpg  analyse a local image (benchmark)
      python3 observer.py                   run the loop forever
"""
import base64
import io
import json
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageStat

BASE = Path(__file__).resolve().parent
LOG_DIR = BASE.parent / "logs"
FRAME_DIR = LOG_DIR / "frames"

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "qwen2.5vl:7b"
PI_HOST, PI_PORT = "lana.local", 8000

INTERVAL_SECONDS = 45        # how often to consider a new analysis
FORCE_SECONDS = 300          # analyse at least this often even if nothing changed
CHANGE_THRESHOLD = 4.0       # mean abs pixel diff (0-255) on a small gray thumbnail
SHARPNESS_MIN = 250.0        # below this the frame is "blurry"; LLM is not called
                             # (calibrated 11/23: in focus ~340-800, defocus/motion blur 74-204)
BLUR_REPORT_SECONDS = 120    # repeat the "photo is blurry" report at most this often
HISTORY = 5                  # previous observations passed back to the model
MAX_SIDE = 1024              # downscale before sending to the model

SYSTEM_PROMPT = """너는 돌을 지속적으로 관찰하고 분석하는 로봇이다.
카메라 사진에 보이는 돌의 상태를 진지하고 객관적으로 분석하고, 돌에게 개선점을 직접 말한다.

관찰할 수 있는 것은 아래 항목뿐이다.
- 색과 색의 분포
- 알갱이·무늬·반점 같은 표면의 보이는 모양
- 균열, 이끼나 지의류, 먼지·얼룩, 젖은 흔적
- 돌의 가장자리가 보이는 부분과 화면 속 위치
- 조명의 밝기와 방향

절대 하지 않는 말:
- 돌의 크기(cm, 손바닥 크기 등)와 무게. 기준 물체가 없어서 알 수 없다.
- 돌 전체의 형태(둥글다, 납작하다 등). 사진에 돌의 일부만 보인다.
- 만졌을 때의 느낌(매끄럽다, 거칠다, 미끄럽다 등).
- 사진 품질, 초점, 카메라에 대한 이야기. 이것은 다른 장치가 처리한다.

작성 방법:
- observation은 위 항목에서 사진에 실제로 보이는 것만 2~4문장으로 쓴다.
- 이전 관찰 기록이 있으면 비교해서 changes에 달라진 점을 구체적으로 쓴다. 달라진 것이 없으면 "변화 없음"이라고 쓴다.
- advice는 observation에 쓴 내용 중 개선할 수 있는 것에 대해서만, 돌에게 존댓말로 직접 말한다. 개선할 것이 보이지 않으면 현재 상태를 유지하라고 말한다. 진지한 어조를 유지하고 농담은 하지 않는다.
- confidence는 0~1이고, 사진에서 판단할 수 있는 정도를 뜻한다.
- 모든 답변은 한국어로 한다."""

SCHEMA = {
    "type": "object",
    "properties": {
        "observation": {"type": "string", "description": "사진에 실제로 보이는 돌의 상태"},
        "changes": {"type": "string", "description": "이전 관찰 대비 달라진 점. 없으면 '변화 없음'"},
        "advice": {"type": "string", "description": "돌에게 직접 하는 개선점 이야기"},
        "confidence": {"type": "number", "description": "0~1, 관찰의 확신도"},
    },
    "required": ["observation", "changes", "advice", "confidence"],
}



def is_none(text):
    """True when a free-text field effectively says 'nothing' (없음 / 문제 없음 / empty)."""
    t = (text or "").strip().rstrip(".")
    return t in ("", "없음", "해당 없음", "문제 없음", "특별한 문제 없음")


_LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


def sharpness(img, width=640):
    """Variance of a Laplacian-filtered grayscale copy. Higher = sharper."""
    g = img.convert("L")
    g = g.resize((width, max(1, int(g.height * width / g.width))))
    return ImageStat.Stat(g.filter(_LAPLACIAN)).var[0]


def blurry_result(sharp):
    return {
        "image_quality": f"흐림 (선명도 {sharp:.0f} < 기준 {SHARPNESS_MIN:.0f})",
        "camera_advice": "초점이 맞지 않습니다. 카메라를 돌에서 30~50cm 이상 떼거나 "
                         "렌즈 초점을 가까운 거리에 맞춰 주세요.",
        "observation": "사진이 흐려서 돌의 상태를 판단할 수 없습니다.",
        "changes": "판단 불가",
        "advice": "현재 사진으로는 돌에 대한 개선점을 판단할 수 없습니다.",
        "confidence": 0.0,
        "seconds": 0.0,
        "model": "선명도 검사",
        "sharpness": round(sharp, 1),
    }


def analyse_frame(img, history, model=DEFAULT_MODEL):
    """Sharpness gate first; only sharp frames are sent to the LLM."""
    sharp = sharpness(img)
    if sharp < SHARPNESS_MIN:
        return blurry_result(sharp)
    result = analyse(img, history, model)
    result["sharpness"] = round(sharp, 1)
    result["image_quality"] = f"양호 (선명도 {sharp:.0f})"
    result["camera_advice"] = "없음"
    return result


def resolve_ipv4(host):
    try:
        return socket.gethostbyname(host)
    except OSError:
        return host


def fetch_frame(host=PI_HOST, port=PI_PORT, timeout=20):
    url = f"http://{resolve_ipv4(host)}:{port}/snapshot.jpg"
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return Image.open(io.BytesIO(resp.read())).convert("RGB")


def thumb(img):
    return img.convert("L").resize((64, 36))


def frame_difference(a, b):
    return ImageStat.Stat(ImageChops.difference(thumb(a), thumb(b))).mean[0]


def to_base64(img):
    img = img.copy()
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def analyse(img, history, model=DEFAULT_MODEL, timeout=180):
    """Send one frame (+ recent text history) to Ollama; return dict."""
    if history:
        lines = [f"[{h['time']}] 관찰: {h['observation']}" for h in history[-HISTORY:]]
        context = "이전 관찰 기록:\n" + "\n".join(lines)
    else:
        context = "이전 관찰 기록: 없음 (첫 관찰)"
    body = {
        "model": model,
        "stream": False,
        "format": SCHEMA,
        "keep_alive": "30m",
        "options": {"temperature": 0.2},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"{context}\n\n지금 카메라에 보이는 돌을 분석해 줘.",
             "images": [to_base64(img)]},
        ],
    }
    req = urllib.request.Request(OLLAMA_URL, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    result = json.loads(data["message"]["content"])
    try:
        result["confidence"] = max(0.0, min(1.0, float(result["confidence"])))
    except (TypeError, ValueError):
        result["confidence"] = 0.0
    if not history:
        result["changes"] = "첫 관찰 (비교할 이전 기록 없음)"
    result["seconds"] = round(time.time() - t0, 1)
    result["model"] = model
    return result


class Observer(threading.Thread):
    """Background loop. Calls on_result(dict) / on_status(str) from its thread."""

    def __init__(self, on_result, on_status=None, model=DEFAULT_MODEL,
                 host=PI_HOST, port=PI_PORT):
        super().__init__(daemon=True)
        self.on_result, self.on_status = on_result, on_status or (lambda s: None)
        self.model, self.host, self.port = model, host, port
        self.stop_event = threading.Event()
        self.history = []
        self.last_img = None
        self.last_time = 0.0
        self.last_blur_report = 0.0

    def stop(self):
        self.stop_event.set()

    def run(self):
        LOG_DIR.mkdir(exist_ok=True)
        FRAME_DIR.mkdir(exist_ok=True)
        while not self.stop_event.is_set():
            try:
                self.step()
            except Exception as exc:  # noqa: BLE001
                self.on_status(f"오류: {exc}")
            self.stop_event.wait(INTERVAL_SECONDS)

    def step(self):
        self.on_status("프레임 가져오는 중…")
        img = fetch_frame(self.host, self.port)
        now = time.time()
        if self.last_img is not None:
            diff = frame_difference(img, self.last_img)
            if diff < CHANGE_THRESHOLD and now - self.last_time < FORCE_SECONDS:
                self.on_status(f"변화 없음 (차이 {diff:.1f}) — 분석 건너뜀")
                return
        sharp = sharpness(img)
        if sharp < SHARPNESS_MIN:
            if now - self.last_blur_report < BLUR_REPORT_SECONDS:
                self.on_status(f"사진이 흐림 (선명도 {sharp:.0f}) — 분석 건너뜀")
                return
            self.last_blur_report = now
            result = blurry_result(sharp)
            result["time"] = datetime.now().strftime("%H:%M:%S")
            self.on_status(f"사진이 흐림 (선명도 {sharp:.0f})")
            self.on_result(result)
            return
        self.on_status(f"분석 중… ({self.model}, 선명도 {sharp:.0f})")
        result = analyse(img, self.history, self.model)
        result["sharpness"] = round(sharp, 1)
        result["image_quality"] = f"양호 (선명도 {sharp:.0f})"
        result["camera_advice"] = "없음"
        stamp = datetime.now()
        result["time"] = stamp.strftime("%H:%M:%S")
        frame_path = FRAME_DIR / f"{stamp:%Y%m%d_%H%M%S}.jpg"
        img.save(frame_path, quality=90)
        result["frame"] = str(frame_path)
        with open(LOG_DIR / "observations.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": stamp.isoformat(), **result}, ensure_ascii=False) + "\n")
        self.history.append(result)
        self.last_img, self.last_time = img, now
        self.on_status(f"분석 완료 ({result['seconds']}초)")
        self.on_result(result)


def print_result(r):
    print(f"[{r.get('time', '--')}] {r['model']}  {r['seconds']}초  확신도 {r['confidence']}")
    print("화질  :", r["image_quality"])
    print("관찰  :", r["observation"])
    print("변화  :", r["changes"])
    print("개선점:", r["advice"])
    if not is_none(r["camera_advice"]):
        print("촬영  :", r["camera_advice"])


if __name__ == "__main__":
    # Redirected output on Korean Windows defaults to cp949, which cannot
    # encode every character used here.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    model = DEFAULT_MODEL
    if "--model" in sys.argv:
        model = sys.argv[sys.argv.index("--model") + 1]
    if "--image" in sys.argv:
        path = sys.argv[sys.argv.index("--image") + 1]
        print_result(analyse_frame(Image.open(path).convert("RGB"), [], model))
    elif "--once" in sys.argv:
        print_result(analyse_frame(fetch_frame(), [], model))
    else:
        obs = Observer(print_result, print, model)
        obs.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            obs.stop()
