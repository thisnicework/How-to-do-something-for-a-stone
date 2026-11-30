# How to do something for a stone (Windows)

Raspberry Pi 카메라로 돌을 보고, Windows PC의 로컬 비전 모델이 돌의 상태를 분석해
글자와 한국어 음성으로 알려 줍니다.

```
Raspberry Pi (카메라 스트리밍)  ──Wi-Fi──>  Windows PC (뷰어 + Ollama 분석 + 음성)
```

## 파일

| 파일 | 설명 |
| --- | --- |
| `pi_stream/run_viewer.bat` | Windows 실행 파일 (더블클릭) |
| `pi_stream/viewer.py` | 영상 뷰어와 분석 패널 |
| `pi_stream/observer.py` | 선명도 검사와 돌 분석 |
| `pi_stream/gui_selftest.py` | 연결, 분석, 음성 자동 점검 |
| `pi_stream/stream_server.py` | Pi에서 실행하는 스트리밍 서버 |
| `pi_stream/pi-stream.service` | Pi 부팅 자동 실행 설정 |

## 1. Windows PC 준비 (Windows 10/11)

1. [Python 3.10 이상](https://www.python.org/downloads/)을 설치합니다.
   설치 화면에서 **Add python.exe to PATH**를 선택합니다. (`tcl/tk` 옵션은 기본값 그대로 둡니다.)
2. [Ollama](https://ollama.com/download)를 설치하고 모델을 받습니다. 약 6GB이며 GPU가 있으면 빠릅니다.

   ```bat
   ollama pull qwen2.5vl:7b
   ```

3. 한국어 음성: **설정 > 시간 및 언어 > 언어 및 지역**에서 한국어를 추가하고 음성 기능을 설치합니다.
   (한국어 Windows에는 보통 이미 있습니다.)

## 2. Raspberry Pi 준비

Pi OS와 카메라가 동작하는 상태에서, 사용자 이름이 `pi`인 경우입니다.
다르면 `pi-stream.service`의 `User`와 경로를 바꿔 주세요.

PC의 `pi_stream` 폴더에서:

```bat
scp stream_server.py pi-stream.service pi@lana.local:/home/pi/
```

Pi에 접속해서:

```bash
sudo cp /home/pi/pi-stream.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pi-stream
```

`lana.local`은 Pi의 호스트 이름입니다. 본인의 Pi 이름이나 IP 주소로 바꿔 쓰세요.

## 3. 실행

1. `pi_stream\run_viewer.bat`을 더블클릭합니다.
2. [연결]을 누릅니다. 연결되지 않으면 **주소** 칸에 Pi의 IP 주소를 입력합니다.
3. 오른쪽 패널의 [분석 시작]을 누릅니다.

분석 기록은 `logs/observations.jsonl`, 분석에 쓴 사진은 `logs/frames/`에 저장됩니다.
[사진 저장]은 `사진\PiCamera` 폴더에 저장합니다.

## 설정 (`observer.py`)

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `PI_HOST` | `lana.local` | 명령줄 실행 때의 Pi 주소 |
| `DEFAULT_MODEL` | `qwen2.5vl:7b` | 분석 모델 |
| `INTERVAL_SECONDS` | 45 | 분석 확인 주기(초) |
| `SHARPNESS_MIN` | 250 | 이보다 흐린 사진은 분석하지 않고 카메라 조정을 안내 |

선명도 기준은 카메라 v1(고정 초점)과 한 가지 돌로 맞춘 값입니다. 환경이 다르면 조정하세요.

## 명령줄 점검

`pi_stream` 폴더에서:

```bat
python observer.py --once
python observer.py --image 사진.jpg
python gui_selftest.py
```
