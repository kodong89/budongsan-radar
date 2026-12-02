#!/usr/bin/env python3
"""
새로 신고된 실거래를 텔레그램으로 알립니다.

수집 직전 데이터(PREV)와 새 데이터(docs/data/trades.json)를 비교해,
감시 권역·예산에 들어오는 '새로 나타난 거래'만 보냅니다.

환경변수
  TELEGRAM_BOT_TOKEN   텔레그램 봇 토큰 (없으면 알림 없이 종료)
  TELEGRAM_CHAT_ID     받을 채팅 ID
  PREV                 직전 trades.json 경로 (기본 /tmp/prev_trades.json)
  ALERT_ZONES          감시 권역 (기본 "seopangyo,dongpangyo,jeongja")
  ALERT_MIN_MANWON     최저가, 만원 (기본 0 = 제한 없음)
  ALERT_MAX_MANWON     최고가, 만원 (기본 0 = 제한 없음)
  ALERT_SKIP_DIRECT    "1"이면 직거래 제외 (기본 1)
  SITE_URL             메시지에 붙일 웹앱 주소
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(__file__)
NEW = os.path.join(HERE, "..", "docs", "data", "trades.json")

# 웹앱 REGIONS와 같은 정의 (분당구 41135)
ZONES = {
    "seopangyo": ("서판교", "41135", {"판교동", "운중동", "하산운동"}),
    "dongpangyo": ("동판교", "41135", {"삼평동", "백현동"}),
    "jeongja": ("정자동", "41135", {"정자동"}),
    "daejang": ("대장동", "41135", {"대장동"}),
    "gwanggyo": ("광교", "41117", {"이의동", "원천동", "하동"}),
}
MAX_LINES = 25
RECENT_DAYS = 75   # 실거래 신고는 계약 후 30일 내 → 계약일이 이보다 오래된 '새' 거래는 수집 누락 복구로 보고 무시
API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")


def load(path):
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    fields = j["fields"]
    return [dict(zip(fields, r)) for r in j["rows"]]


def key(t):
    # 등기일·동은 나중에 채워지므로 비교 키에서 뺌 → 같은 거래가 '새 거래'로 다시 오지 않음
    return (t["d"], t["sgg"], t["umd"], t["apt"], t.get("jibun", ""), t["area"], t.get("floor"), t["price"])


def eok(manwon):
    e, m = divmod(int(manwon), 10000)
    return f"{e}억 {m:,}만" if m else f"{e}억"


def send(token, chat, text):
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"{API}/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        desc = e.read().decode("utf-8", "replace")
        hint = ""
        if "chat not found" in desc:
            hint = " → 봇과 대화를 먼저 시작(START)했는지, TELEGRAM_CHAT_ID가 숫자만 정확히 들어갔는지 확인하세요."
        elif "Unauthorized" in desc:
            hint = " → TELEGRAM_BOT_TOKEN이 틀렸습니다."
        elif "bot was blocked" in desc:
            hint = " → 텔레그램에서 봇을 차단 해제하세요."
        raise RuntimeError(f"텔레그램 오류 {e.code}: {desc}{hint}") from None
    if not res.get("ok"):
        raise RuntimeError(res)


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip('"').strip("'").replace("Id:", "").replace("ID:", "").strip()
    if not token or not chat:
        print("텔레그램 설정(TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)이 없어 알림을 건너뜁니다.")
        return
    if os.environ.get("TEST_ALERT", "").lower() == "true":
        send(token, chat, "🏠 부동산 레이더 알림 연결 완료!\n서판교·동판교·정자동에 새 실거래가 신고되면 가격과 상관없이 여기로 알려드립니다.")
        print("테스트 메시지 보냄")
    prev_path = os.environ.get("PREV", "/tmp/prev_trades.json")
    if not os.path.exists(prev_path):
        print("직전 데이터가 없어 비교하지 않습니다 (첫 실행).")
        return

    zones = [z.strip() for z in os.environ.get("ALERT_ZONES", "seopangyo,dongpangyo,jeongja").split(",") if z.strip() in ZONES]
    lo = int(os.environ.get("ALERT_MIN_MANWON", "0") or 0)
    hi = int(os.environ.get("ALERT_MAX_MANWON", "0") or 0) or 10**9
    skip_direct = os.environ.get("ALERT_SKIP_DIRECT", "1") == "1"
    site = os.environ.get("SITE_URL", "").strip()

    since = (datetime.now(timezone(timedelta(hours=9))).date() - timedelta(days=RECENT_DAYS)).isoformat()
    prev_keys = {key(t) for t in load(prev_path)}
    new = []
    for t in load(NEW):
        if t["d"] < since or key(t) in prev_keys or not (lo <= t["price"] <= hi):
            continue
        if skip_direct and t.get("gbn") == "직거래":
            continue
        for z in zones:
            label, sgg, dongs = ZONES[z]
            if t["sgg"] == sgg and t["umd"] in dongs:
                new.append((label, t))
                break

    if not new:
        print("새 거래 없음")
        return
    # 데이터 범위를 바꾼 직후처럼 비정상적으로 많으면 요약만 (알림 폭탄 방지)
    if len(new) > 150:
        send(token, chat, f"🏠 부동산 레이더: 데이터 범위가 바뀌어 비교를 건너뜁니다 (차이 {len(new)}건).")
        return

    order = {ZONES[z][0]: i for i, z in enumerate(zones)}
    new.sort(key=lambda x: (order.get(x[0], 9), x[1]["d"]), reverse=False)
    rng = "" if lo <= 0 and hi >= 10**9 else f" ({eok(lo)}~{eok(hi)})"
    lines = [f"🏠 새 실거래 {len(new)}건{rng}"]
    cur = None
    for label, t in new[:MAX_LINES]:
        if label != cur:
            lines.append(f"\n[{label}]")
            cur = label
        floor = f"{t['floor']}층" if t.get("floor") is not None else ""
        py = round(t["area"] * 1.32 / 3.3058)
        lines.append(f"• {t['apt']} {int(t['area'])}㎡({py}평형) {floor} — {eok(t['price'])}  (계약 {t['d'][5:].replace('-', '.')}, {t['umd']})")
    if len(new) > MAX_LINES:
        lines.append(f"\n…외 {len(new) - MAX_LINES}건")
    if site:
        lines.append(f"\n{site}")
    send(token, chat, "\n".join(lines))
    print(f"알림 보냄: {len(new)}건")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # 알림 실패가 데이터 갱신을 막지 않도록
        print(f"알림 실패: {e}", file=sys.stderr)
