#!/usr/bin/env python3
"""
국토교통부 아파트 매매 실거래가(RTMSDataSvcAptTrade)를 받아
docs/data/trades.json (부동산 레이더 압축 형식)으로 저장합니다.

- 표준 라이브러리만 사용 (pip 설치 불필요)
- 환경변수
    MOLIT_SERVICE_KEY  공공데이터포털 인증키 (필수, 일반 인증키 Decoding/Encoding 모두 가능)
    MONTHS             받아올 개월 수 (기본 36 = 3년)
    MIN_MANWON         저장할 최저 거래가, 만원 (기본 100000 = 10억)
    MAX_MANWON         저장할 최고 거래가, 만원 (기본 350000 = 35억)
    FULL               "true"면 전체 기간을 다시 받음, 아니면 최근 RECENT_MONTHS개월만 받고 나머지는 기존 데이터 유지
    RECENT_MONTHS      평소 다시 받을 최근 개월 수 (기본 4 — 신고·해제·등기 변동이 몰리는 기간)
- 로컬 실행:  MOLIT_SERVICE_KEY=... python scripts/fetch_molit.py
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))

ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"

# 앱의 8개 권역이 걸치는 시군구 (index.html의 SGG/REGIONS와 같게 유지)
LAWD_CODES = {
    "41135": "성남 분당구",
    "41117": "수원 영통구",
    "41465": "용인 수지구",
    "11680": "서울 강남구",
    "11650": "서울 서초구",
    "11710": "서울 송파구",
}

# 알림 감시 지역(서판교·동판교·정자동)은 가격과 상관없이 모든 거래를 저장
ALL_PRICE_DONGS = {("41135", d) for d in ("판교동", "운중동", "하산운동", "삼평동", "백현동", "정자동")}

OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "data", "trades.json")
FIELDS = ["d", "sgg", "umd", "apt", "jibun", "area", "floor", "price", "by", "gbn", "rg", "bd"]


def service_key() -> str:
    key = os.environ.get("MOLIT_SERVICE_KEY", "").strip()
    if not key:
        sys.exit("MOLIT_SERVICE_KEY 환경변수가 없습니다. GitHub Secrets 또는 로컬 환경변수로 설정하세요.")
    # '인코딩 키'(%2B 등 포함)를 넣었으면 한 번 풀어서 이중 인코딩을 막음
    if "%" in key:
        key = urllib.parse.unquote(key)
    return key


def months_back(n: int):
    today = datetime.now(KST).date()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return out


def fetch_page(key: str, lawd: str, ymd: str, page: int, rows: int = 1000) -> ET.Element:
    q = urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": lawd, "DEAL_YMD": ymd, "pageNo": page, "numOfRows": rows})
    req = urllib.request.Request(f"{ENDPOINT}?{q}", headers={"User-Agent": "budongsan-radar/1.0"})
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read()
            root = ET.fromstring(body)
            code = (root.findtext(".//resultCode") or "").strip()
            if code not in ("00", "000"):
                msg = (root.findtext(".//resultMsg") or root.findtext(".//returnAuthMsg") or "").strip()
                raise RuntimeError(f"API 오류 {code or '?'}: {msg or body[:200]!r}")
            return root
        except Exception as e:  # 네트워크 일시 오류 재시도
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{lawd} {ymd} p{page}: {last_err}")


def txt(item: ET.Element, tag: str) -> str:
    return (item.findtext(tag) or "").strip()


def norm_date(raw: str) -> str:
    """등기일자: '24.05.20' / '2024-05-20' / '20240520' → '2024-05-20', 없으면 ''"""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 6:
        digits = "20" + digits
    if len(digits) != 8:
        return ""
    y, m, d = digits[:4], digits[4:6], digits[6:]
    return f"{y}-{m}-{d}" if 1 <= int(m) <= 12 and 1 <= int(d) <= 31 else ""


def parse_items(root: ET.Element, lawd: str):
    for it in root.iter("item"):
        if txt(it, "cdealType"):           # 해제(취소)된 거래 제외
            continue
        try:
            price = int(txt(it, "dealAmount").replace(",", ""))
            area = round(float(txt(it, "excluUseAr")), 2)
            y, m, d = int(txt(it, "dealYear")), int(txt(it, "dealMonth")), int(txt(it, "dealDay"))
        except ValueError:
            continue
        floor = txt(it, "floor")
        by = txt(it, "buildYear")
        yield {
            "d": f"{y:04d}-{m:02d}-{d:02d}",
            "sgg": (txt(it, "sggCd") or lawd)[:5],
            "umd": txt(it, "umdNm"),
            "apt": txt(it, "aptNm"),
            "jibun": txt(it, "jibun"),
            "area": area,
            "floor": int(floor) if floor.lstrip("-").isdigit() else None,
            "price": price,
            "by": int(by) if by.isdigit() else None,
            "gbn": txt(it, "dealingGbn"),
            "rg": norm_date(txt(it, "rgstDate")),  # 소유권이전 등기일 (등기 전이면 빈 값)
            "bd": txt(it, "aptDong"),               # 동 (등기 완료 건만 공개, 없으면 빈 값)
        }


def ym_dash(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:]}"


def load_previous():
    try:
        with open(OUT, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        return []
    fields = j.get("fields", [])
    return [[dict(zip(fields, r)).get(f, "") for f in FIELDS] for r in j.get("rows", [])]


def main():
    key = service_key()
    n_months = int(os.environ.get("MONTHS", "36")) + 1   # 이번 달(신고 진행 중) + 직전 N개월
    lo = int(os.environ.get("MIN_MANWON", "100000"))
    hi = int(os.environ.get("MAX_MANWON", "350000"))
    window = months_back(n_months)                        # 보관할 전체 기간 (최신 → 과거)
    previous = load_previous()
    full = os.environ.get("FULL", "").lower() == "true" or not previous
    targets = window if full else window[: int(os.environ.get("RECENT_MONTHS", "4"))]
    print(f"모드: {'전체' if full else '최근'} {len(targets)}개월 × {len(LAWD_CODES)}개 시군구", flush=True)

    fetched, ok, calls, failures, streak = {}, set(), 0, [], 0
    jobs = [(lawd, name, ymd) for lawd, name in LAWD_CODES.items() for ymd in targets]
    for lawd, name, ymd in jobs:
        if True:
            page, got, part = 1, 0, []
            success = True
            while True:
                try:
                    root = fetch_page(key, lawd, ymd, page)
                    streak = 0
                except RuntimeError as e:
                    failures.append(str(e))
                    streak += 1
                    success = False
                    break
                calls += 1
                total = int(root.findtext(".//totalCount") or 0)
                n_items = len(root.findall(".//item"))
                for t in parse_items(root, lawd):
                    # 가격 범위 안 거래 + 84㎡대(80~86㎡)는 가격과 무관하게 모두 (지역별 실제 시세 계산용)
                    is84 = 80 <= t["area"] <= 86
                    watched = (t["sgg"], t["umd"]) in ALL_PRICE_DONGS
                    if t["apt"] and (lo <= t["price"] <= hi or is84 or watched):
                        part.append([t[f] for f in FIELDS])
                got += n_items
                if n_items == 0 or got >= total:
                    break
                page += 1
                time.sleep(0.15)
            if success:
                ok.add((lawd, ymd_dash := ym_dash(ymd)))
                fetched.setdefault((lawd, ymd_dash), []).extend(part)
            print(f"{name} {ymd}: {'실패' if not success else f'{len(part):,}건'}", flush=True)
            # 국토부 서버가 응답하지 않으면 오래 기다리지 말고 기존 데이터를 그대로 둔 채 종료
            if streak >= 3 and not ok:
                print("국토부 API가 응답하지 않아 이번 갱신을 건너뜁니다 (기존 데이터 유지).\n" + "\n".join(failures[:3]), file=sys.stderr)
                return
            if streak >= 6:   # 도중에 서버가 멈춤 → 받은 것까지만 반영하고 나머지는 기존 데이터 유지
                print("국토부 API가 도중에 응답을 멈춰 남은 요청을 건너뜁니다.", file=sys.stderr)
                break

    # 합치기: 이번에 성공한 (시군구, 월)은 새 데이터로 교체, 실패했거나 받지 않은 달은 기존 데이터 유지
    oldest = ym_dash(window[-1])
    I_D, I_SGG = FIELDS.index("d"), FIELDS.index("sgg")
    rows = [r for r in previous if str(r[I_D])[:7] >= oldest and (str(r[I_SGG]), str(r[I_D])[:7]) not in ok]
    for part in fetched.values():
        rows.extend(part)
    seen, merged = set(), []
    for r in rows:
        k = tuple(r[FIELDS.index(f)] for f in ("d", "sgg", "umd", "apt", "jibun", "area", "floor", "price"))
        if k not in seen:
            seen.add(k)
            merged.append(r)
    if failures:
        print(f"경고: {len(failures)}건 호출 실패 — 해당 달은 기존 데이터 유지\n" + "\n".join(failures[:5]), file=sys.stderr)

    merged.sort(key=lambda r: r[I_D], reverse=True)
    payload = {
        "schema": 1,
        "source": "국토교통부 아파트 매매 실거래가 (공공데이터포털 RTMSDataSvcAptTrade)",
        "generatedAt": datetime.now(KST).isoformat(timespec="seconds"),
        "params": {"months": n_months, "minManwon": lo, "maxManwon": hi, "lawd": list(LAWD_CODES), "mode": "full" if full else "recent"},
        "fields": FIELDS,
        "rows": merged,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"저장: {os.path.relpath(OUT)} — {len(merged):,}건, API 호출 {calls}회, 실패 {len(failures)}회")


if __name__ == "__main__":
    main()
