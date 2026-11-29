import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")

API_KEY = os.environ["DATA_API_KEY"]
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

KEYWORDS = ["창호", "유리", "샷시", "창문", "창틀", "방충망"]
LOOKBACK_DAYS = 2       # 조회 구간
ROWS = 999

# 허용 지역: 제한지역에 아래 단어가 하나라도 있거나, 지역제한이 없으면(전국) 통과
REGIONS = ["부산", "대구", "경상", "경남", "경북", "김해"]
# 응답에서 참가가능지역이 들어있는 필드 후보 (API 버전에 따라 이름이 다를 수 있어 여러 개 확인)
REGION_FIELDS = ["prtcptPsblRgnNm", "prtcptLmtRgnNm", "rgnLmtNm", "ntceInsttRgnNm"]
ICONS = {"물품": "🛒 [물품]", "공사": "🏗️ [공사]"}
DEBUG = os.environ.get("DEBUG") == "1"

BASE = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService"
TARGETS = {
    "물품": "getBidPblancListInfoThng",
    "공사": "getBidPblancListInfoCnstwk",
}


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    r = requests.post(url, data={"chat_id": CHAT_ID, "text": text}, timeout=30)
    r.raise_for_status()


def send_chunks(header, blocks, limit=3500):
    """텔레그램 4096자 제한 때문에 잘리지 않도록 나눠서 전송"""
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
    # 일부 응답은 [{"item": {...}}] 형태
    return [i["item"] if isinstance(i, dict) and "item" in i else i for i in items]


def get_bid_data(operation, start, end):
    all_items = []
    for page in range(1, 11):
        params = {
            "serviceKey": API_KEY, "type": "json", "numOfRows": str(ROWS),
            "pageNo": str(page), "inqryDiv": "1",
            "inqryBgnDt": start, "inqryEndDt": end,
        }
        res = requests.get(f"{BASE}/{operation}", params=params, timeout=30)
        res.raise_for_status()
        try:
            data = res.json()
        except ValueError:
            # 인증키 오류 등은 type=json이어도 XML로 내려옴
            raise RuntimeError(f"{operation} JSON 아님: {res.text[:200]}")

        resp = data.get("response", {})
        code = resp.get("header", {}).get("resultCode")
        if code != "00":
            raise RuntimeError(f"{operation} 오류 {code}: {resp.get('header', {}).get('resultMsg')}")

        body = resp.get("body", {})
        items = extract_items(body)
        all_items.extend(items)
        total = int(body.get("totalCount", 0) or 0)
        if not items or page * ROWS >= total:
            break
    return all_items


def region_ok(it):
    """(통과 여부, 표시용 지역문구)"""
    text = ", ".join(str(it[f]) for f in REGION_FIELDS[:3] if it.get(f))
    if not text or "전국" in text:
        return True, "전국/제한없음"
    return any(r in text for r in REGIONS), text


def main():
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    start = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d") + "0000"
    end = now.strftime("%Y%m%d") + "2359"

    found = []
    total_count = 0

    try:
        for cat, op in TARGETS.items():
            items = get_bid_data(op, start, end)
            total_count += len(items)
            for it in items:
                title = it.get("bidNtceNm", "")
                if not title or not any(k in title for k in KEYWORDS):
                    continue

                if DEBUG and not found:
                    print(sorted(it.keys()))
                    print({f: it.get(f) for f in REGION_FIELDS})

                ok, region = region_ok(it)
                if not ok:
                    continue

                close = it.get("bidClseDt") or ""
                if close and close[:10] < today:      # 이미 마감된 공고 제외
                    continue

                found.append(
                    f"{ICONS[cat]} {title}\n"
                    f"🏢 {it.get('ntceInsttNm') or '기관명없음'}\n"
                    f"📌 지역: {region}\n"
                    f"📅 게시: {it.get('bidNtceDt') or '미상'}\n"
                    f"⏳ 마감: {close or '미상'}\n"
                    f"🔗 {it.get('bidNtceDtlUrl') or it.get('bidNtceUrl') or '#'}"
                )
    except Exception as e:
        # 오류를 '공고 없음'으로 착각하지 않도록 따로 알림
        send_telegram(f"⚠️ 나라장터 봇 오류\n{e}")
        sys.exit(1)

    found.sort(key=lambda x: not x.startswith("🛒"))   # 물품 먼저, 공사 다음
    if found:
        header = f"✅ {now:%Y-%m-%d %H:%M} 창호/유리 공고 {len(found)}건 (조회 {total_count}건)"
        send_chunks(header, found)
    else:
        send_telegram(f"🔍 {now:%Y-%m-%d %H:%M} 확인 완료\n진행 중인 해당 공고가 없습니다.")


if __name__ == "__main__":
    main()
