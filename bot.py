import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")

API_KEY = os.environ["DATA_API_KEY"]
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

KEYWORDS = ["창호", "유리", "샷시", "창문", "창틀", "방충망"]
# 참가가능지역에 아래 글자가 하나라도 있거나, 지역 제한이 없으면(전국) 알림
REGIONS = ["부산", "대구", "경상", "경남", "경북", "김해"]

LOOKBACK_DAYS = 2
ROWS = 300   # 한 번에 너무 많이 요청하면 시간 초과가 잘 나서 줄임

# 명세서(OpenAPI 활용가이드 1.3) 기준 서비스 주소: BidPublicInfoService02
BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02"
TARGETS = {
    "물품": "getBidPblancListInfoThng02",
    "공사": "getBidPblancListInfoCnstwk02",
}
# 참가가능지역 조회 오퍼레이션 (명세서상 이름에 02가 붙지 않음)
REGION_OPS = ["getBidPblancListInfoPrtcptPsblRgn02", "getBidPblancListInfoPrtcptPsblRgn"]
ICONS = {"물품": "🛒 [물품]", "공사": "🏗️ [공사]"}


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    r = requests.post(url, data={"chat_id": CHAT_ID, "text": text}, timeout=30)
    r.raise_for_status()


def send_chunks(header, blocks, limit=3500):
    buf = header
    for b in blocks:
        if len(buf) + len(b) + 2 > limit:
            send_telegram(buf)
            buf = ""
        buf += ("\n\n" if buf else "") + b
    if buf:
        send_telegram(buf)


def extract_items(body):
    items = body.get("items") or []
    if isinstance(items, dict):
        items = items.get("item", [])
    if isinstance(items, dict):
        items = [items]
    return [i["item"] if isinstance(i, dict) and "item" in i else i for i in items]


def http_get(url, params, tries=4):
    """시간 초과/연결 오류는 재시도 (공공데이터포털은 응답이 느리거나 끊기는 일이 잦음)"""
    last = None
    for i in range(tries):
        try:
            return requests.get(url, params=params, timeout=(10, 90))
        except (requests.Timeout, requests.ConnectionError) as e:
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url.rsplit('/', 1)[-1]} 접속 실패(재시도 {tries}회): {type(last).__name__}")


def fetch_all(operation, start, end, rows=ROWS):
    all_items = []
    for page in range(1, 101):
        params = {
            "serviceKey": API_KEY, "type": "json", "numOfRows": str(rows),
            "pageNo": str(page), "inqryDiv": "1",
            "inqryBgnDt": start, "inqryEndDt": end,
        }
        res = http_get(f"{BASE}/{operation}", params)
        if res.status_code != 200:
            # 주소(키 포함)는 숨기고 오퍼레이션명과 서버 응답만 보여줌
            raise RuntimeError(f"{operation} HTTP {res.status_code}: {res.text[:200]}")
        try:
            data = res.json()
        except ValueError:
            raise RuntimeError(f"{operation} JSON 아님: {res.text[:200]}")

        resp = data.get("response", {})
        header = resp.get("header", {})
        if header.get("resultCode") != "00":
            raise RuntimeError(f"{operation} 오류 {header.get('resultCode')}: {header.get('resultMsg')}")

        body = resp.get("body", {})
        items = extract_items(body)
        all_items.extend(items)
        total = int(body.get("totalCount", 0) or 0)
        if not items or page * rows >= total:
            break
    return all_items


def load_regions(start, end):
    """{(공고번호, 차수): [참가가능지역명, ...]}  - 기간 내 전체를 한 번에 조회"""
    errors = []
    for op in REGION_OPS:
        try:
            rows = fetch_all(op, start, end, rows=100)
        except RuntimeError as e:
            errors.append(str(e))
            continue
        regions = {}
        for r in rows:
            key = (r.get("bidNtceNo"), r.get("bidNtceOrd"))
            name = r.get("prtcptPsblRgnNm")
            if name:
                regions.setdefault(key, []).append(name)
        return regions, None
    return None, " | ".join(errors)


def region_ok(names):
    if not names or any("전국" in n for n in names):
        return True, "전국/제한없음"
    text = ", ".join(names)
    return any(r in text for r in REGIONS), text


def won(v):
    try:
        n = int(float(v))
        return f"{n:,}원" if n > 0 else None
    except (TypeError, ValueError):
        return None


def money_line(it):
    parts = []
    presmpt = won(it.get("presmptPrce"))
    budget = won(it.get("asignBdgtAmt") or it.get("bdgtAmt"))
    if presmpt:
        parts.append(f"추정가격 {presmpt}")
    if budget:
        parts.append(f"예산 {budget}")
    return " / ".join(parts) if parts else "미공개"


def main():
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    start = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d") + "0000"
    end = now.strftime("%Y%m%d") + "2359"

    found = []
    total_count = 0

    try:
        regions, region_err = load_regions(start, end)
        if regions is None:
            send_telegram(f"⚠️ 지역 조회 실패 - 이번 알림은 지역 필터 없이 전송합니다.\n{region_err}")
            regions = {}
        for cat, op in TARGETS.items():
            items = fetch_all(op, start, end)
            total_count += len(items)
            for it in items:
                title = it.get("bidNtceNm", "")
                if not title or not any(k in title for k in KEYWORDS):
                    continue

                ok, region = region_ok(regions.get((it.get("bidNtceNo"), it.get("bidNtceOrd"))))
                if not ok:
                    continue

                close = it.get("bidClseDt") or ""
                if close and close[:10] < today:      # 마감된 공고 제외
                    continue

                found.append(
                    f"{ICONS[cat]} {title}\n"
                    f"🏢 {it.get('ntceInsttNm') or '기관명없음'}\n"
                    f"💰 {money_line(it)}\n"
                    f"📌 지역: {region}\n"
                    + (f"🚧 현장: {it['cnstrtsiteRgnNm']}\n" if it.get("cnstrtsiteRgnNm") else "")
                    +
                    f"📅 게시: {it.get('bidNtceDt') or '미상'}\n"
                    f"⏳ 마감: {close or '미상'}\n"
                    f"🔗 {it.get('bidNtceDtlUrl') or it.get('bidNtceUrl') or '#'}"
                )
    except Exception as e:
        send_telegram(f"⚠️ 나라장터 봇 오류\n{e}")
        sys.exit(1)

    found.sort(key=lambda x: not x.startswith("🛒"))   # 물품 먼저, 공사 다음
    if found:
        header = f"✅ {now:%Y-%m-%d %H:%M} 창호/유리 공고 {len(found)}건 (조회 {total_count}건)"
        send_chunks(header, found)
    else:
        send_telegram(f"🔍 {now:%Y-%m-%d %H:%M} 확인 완료\n조건에 맞는 공고가 없습니다.")


if __name__ == "__main__":
    main()
