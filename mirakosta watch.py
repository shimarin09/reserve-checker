#!/usr/bin/env python3
"""
mirakosta_watch.py
Hotel MiraCosta (DHM) のキャンセル空きを検出して LINE Messaging API でプッシュ通知する。

GitHub Actions 想定の動作:
  - secrets: LINE_CHANNEL_TOKEN, LINE_USER_ID は環境変数経由
  - 監視対象 URL/ラベル: config.json (リポジトリにcommit)
  - state.json: Actions cache で前回状態を引き継ぐ

ローカル実行時:
  python3 mirakosta_watch.py --debug
  python3 mirakosta_watch.py --test-line
  python3 mirakosta_watch.py --reset
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"
STATE_PATH = SCRIPT_DIR / "state.json"
LOG_PATH = SCRIPT_DIR / "watch.log"
DEBUG_DIR = SCRIPT_DIR / "debug"

AVAILABLE_KEYWORDS = [
    "空室あり",
    "残りわずか",
    "予約可能",
    "ご予約はこちら",
    "空室照会",
]

UNAVAILABLE_KEYWORDS = [
    "満室",
    "空室なし",
    "ご予約いただけません",
    "予約不可",
    "受付停止",
    "受付を終了",
    "お取り扱いできません",
    "該当する宿泊プランはありません",
]

LINE_PUSH_ENDPOINT = "https://api.line.me/v2/bot/message/push"


@dataclass
class Config:
    line_channel_token: str
    line_user_id: str
    target_url: str
    label: str = "ミラコスタ"
    user_agent: str = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    )
    timeout_sec: int = 20
    notify_on_unchanged_available: bool = False

    @classmethod
    def load(cls, path: Path) -> "Config":
        # 1. config.json から非秘匿値を読む(オプショナル)
        data: dict = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))

        # 2. 環境変数で上書き(GitHub Actions の secrets/vars 用)
        env_map = {
            "LINE_CHANNEL_TOKEN": "line_channel_token",
            "LINE_USER_ID": "line_user_id",
            "TARGET_URL": "target_url",
            "LABEL": "label",
        }
        for env_key, attr in env_map.items():
            if os.environ.get(env_key):
                data[attr] = os.environ[env_key]

        required = ["line_channel_token", "line_user_id", "target_url"]
        missing = [k for k in required if not data.get(k)]
        if missing:
            sys.exit(
                f"[ERROR] 必須項目が未設定: {missing}\n"
                f"  GitHub Actions: secrets に LINE_CHANNEL_TOKEN / LINE_USER_ID を設定\n"
                f"  ローカル: config.json に line_channel_token / line_user_id / target_url を設定"
            )

        # dataclass で受け取れないキーは捨てる
        valid_keys = {f for f in cls.__dataclass_fields__}
        data = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**data)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("mirakosta")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    fh = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def fetch_page(cfg: Config, logger: logging.Logger) -> Optional[str]:
    time.sleep(random.uniform(0.5, 2.5))

    headers = {
        "User-Agent": cfg.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ja,en-US;q=0.7,en;q=0.3",
        "Accept-Encoding": "gzip, deflate, br",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Referer": "https://reserve.tokyodisneyresort.jp/sp/hotel/",
    }
    try:
        resp = requests.get(cfg.target_url, headers=headers, timeout=cfg.timeout_sec)
        resp.encoding = resp.apparent_encoding or "utf-8"
        logger.info(f"HTTP {resp.status_code}, len={len(resp.text)}")
        if resp.status_code != 200:
            return None
        return resp.text
    except requests.RequestException as e:
        logger.error(f"fetch failed: {e}")
        return None


def detect_status(html: str) -> tuple[str, list[str]]:
    """status: 'AVAILABLE' / 'UNAVAILABLE' / 'UNKNOWN'"""
    text = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style\b[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)

    unavailable_hits = [k for k in UNAVAILABLE_KEYWORDS if k in text]
    available_hits = [k for k in AVAILABLE_KEYWORDS if k in text]

    if unavailable_hits and not available_hits:
        return "UNAVAILABLE", unavailable_hits
    if available_hits and not unavailable_hits:
        return "AVAILABLE", available_hits
    if available_hits and unavailable_hits:
        decisive_unavail = any(
            k in text for k in ["該当する宿泊プランはありません", "受付を終了", "予約不可"]
        )
        if decisive_unavail:
            return "UNAVAILABLE", unavailable_hits
        return "AVAILABLE", available_hits
    return "UNKNOWN", []


def send_line(cfg: Config, text: str, logger: logging.Logger) -> bool:
    headers = {
        "Authorization": f"Bearer {cfg.line_channel_token}",
        "Content-Type": "application/json",
    }
    payload = {
        "to": cfg.line_user_id,
        "messages": [{"type": "text", "text": text[:4900]}],
    }
    try:
        r = requests.post(LINE_PUSH_ENDPOINT, headers=headers, json=payload, timeout=15)
        if r.status_code == 200:
            logger.info("LINE push sent OK")
            return True
        logger.error(f"LINE push failed: {r.status_code} {r.text}")
        return False
    except requests.RequestException as e:
        logger.error(f"LINE push exception: {e}")
        return False


def run_check(cfg: Config, logger: logging.Logger, debug: bool = False) -> None:
    html = fetch_page(cfg, logger)
    if html is None:
        return

    if debug:
        DEBUG_DIR.mkdir(exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap = DEBUG_DIR / f"snapshot_{ts}.html"
        snap.write_text(html, encoding="utf-8")
        logger.info(f"[debug] saved {snap}")

    status, hits = detect_status(html)
    logger.info(f"status={status} hits={hits}")

    state = load_state()
    prev_status = state.get("status", "INIT")

    if status == "UNKNOWN":
        logger.warning(
            "status UNKNOWN — キーワード未一致。debug-snapshot ワークフローでHTML確認を。"
        )
        state["last_unknown_at"] = datetime.now().isoformat(timespec="seconds")
        save_state(state)
        return

    now = datetime.now().isoformat(timespec="seconds")
    should_notify = False
    if status == "AVAILABLE":
        if prev_status != "AVAILABLE":
            should_notify = True
        elif cfg.notify_on_unchanged_available:
            should_notify = True

    if should_notify:
        msg = (
            f"🎉 空きが出ました!\n"
            f"{cfg.label}\n"
            f"検出: {', '.join(hits)}\n"
            f"確認: {cfg.target_url}\n"
            f"({now})"
        )
        send_line(cfg, msg, logger)
        state["last_notified_at"] = now

    state["status"] = status
    state["last_checked_at"] = now
    if status != prev_status:
        state["last_changed_at"] = now
        state["previous_status"] = prev_status
    save_state(state)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true", help="HTMLスナップショットを保存")
    parser.add_argument("--test-line", action="store_true", help="LINE通知のテスト送信のみ")
    parser.add_argument("--reset", action="store_true", help="状態ファイルをリセット")
    args = parser.parse_args()

    logger = setup_logger()
    cfg = Config.load(CONFIG_PATH)

    if args.reset:
        if STATE_PATH.exists():
            STATE_PATH.unlink()
        logger.info("state reset.")
        return 0

    if args.test_line:
        ok = send_line(
            cfg,
            f"✅ mirakosta_watch テスト通知 ({datetime.now().isoformat(timespec='seconds')})",
            logger,
        )
        return 0 if ok else 1

    try:
        run_check(cfg, logger, debug=args.debug)
    except Exception as e:
        logger.exception(f"unhandled error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
