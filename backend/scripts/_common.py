"""scripts 폴더 공통 설정: app 모듈 import 경로, 데이터 폴더, .env 인증키 읽기"""
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"   # 받은 데이터 저장 위치 (git에 안 올라감)
DATA_DIR.mkdir(exist_ok=True)

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Windows 콘솔에서 한글이 깨지지 않도록
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def get_haccp_key() -> str:
    """환경변수 → backend/.env 순서로 HACCP 인증키(Decoding)를 찾습니다."""
    key = os.environ.get("HACCP_SERVICE_KEY") or os.environ.get("HACCP_KEY")
    if key:
        return key.strip()
    env_file = BACKEND_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().upper().startswith("HACCP_SERVICE_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""
