#!/usr/bin/env python3
"""Drives the real viewer window programmatically and reports what happened.

Checks: stream connects and frames arrive, the observer produces a result,
the result appears in the panel, and speech is started.
"""
import sys
import time

from viewer import App

TIMEOUT = 150


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def main():
    app = App()
    app.voice.set("--mute" not in sys.argv)
    app.on_voice_toggle()
    pump(app, 0.5)

    app.connect()
    t0 = time.time()
    while app.last_image is None and time.time() - t0 < 20:
        pump(app, 0.2)
    print("stream frames :", "OK" if app.last_image is not None else "FAIL",
          app.last_image.size if app.last_image is not None else "")

    app.toggle_observer()
    t0 = time.time()
    while time.time() - t0 < TIMEOUT:
        pump(app, 0.5)
        if app.log.get("1.0", "end").strip():
            break
    text = app.log.get("1.0", "end").strip()
    print("panel result  :", "OK" if text else "FAIL")
    print("status line   :", app.obs_status.cget("text"))
    print("---- panel text ----")
    print(text)
    print("--------------------")
    pump(app, 2)
    spoke = app.speech_proc is not None
    print("speech started:", "OK" if spoke else ("skipped (muted)" if "--mute" in sys.argv else "FAIL"))
    if spoke:
        app.speech_proc.wait(timeout=60)
    app.on_close()
    return 0 if (app.last_image is not None and text) else 1


if __name__ == "__main__":
    sys.exit(main())
