#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""my-asset-prices — 무료·공개 RSS 헤드라인으로 docs/news.json 을 만든다.

  · 수집 항목은 제목 · 언론사 · 발행일시(KST ISO) · 원문 링크 뿐이다. (기사 본문 수집 없음)
  · docs/prices.json 의 종목 목록(국내주식 · ETF · 코인)과 미국주식 별칭 목록을 읽어
    헤드라인 제목에 종목이 나오면 그 종목 뉴스로 묶는다.
  · 최근 7일(RETENTION_DAYS) 이내 기사만, 종목당 최신순 최대 5건(MAX_PER_SYMBOL)만 저장한다.
    (지난 실행의 news.json 에 남은 7일 이내 기사와 합쳐 롤링 갱신, 7일 지난 기사는 자동 삭제)

안전장치
  · 수집 성공 피드가 0건이면 기존 news.json 을 덮어쓰지 않고 보존한다.
  · 결과(updated_at 제외)가 기존과 같으면 파일을 다시 쓰지 않는다(커밋 없음).
  · prices.json · scripts/update_prices.py · update-prices 워크플로우와 완전히 분리되어 있다.

표준 라이브러리만 사용한다(외부 패키지 없음).

사용법
  python3 scripts/update_news.py                  # 피드 새로 받아 docs/news.json 갱신
  python3 scripts/update_news.py --offline RAW    # RAW 폴더의 <feed_id>.xml 재사용(네트워크 없음)
  python3 scripts/update_news.py --out /tmp/news.json
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
PRICES_PATH = ROOT / "docs" / "prices.json"
OUT_PATH = ROOT / "docs" / "news.json"
PRICES_URL = "https://yongun24.github.io/my-asset-prices/prices.json"

SCHEMA = "my-asset-news-v1"
RETENTION_DAYS = 7
MAX_PER_SYMBOL = 5
HTTP_TIMEOUT = 20
FEED_PAUSE_SEC = 1.0
USER_AGENT = "my-asset-prices-news/1.0 (+https://github.com/yongun24/my-asset-prices)"

SOURCES_NOTE = (
    "제목·언론사·발행일시·원문 링크만 수집(본문 미수집). "
    "구글뉴스 링크는 news.google.com 리다이렉트 주소."
)

# --------------------------------------------------------------------------- #
# 피드 목록 — 2026-12-31 테스트에서 200 응답하고 항목이 들어온 것만 둔다.
#   기존 성공 7개(구글뉴스 5 · 연합뉴스 경제 · 매일경제 경제)
#   + 보강 3개(미국 주요 종목 · 알파벳/조비 · 코인 검색 RSS)
#   ※ 네이버뉴스 경제(404) · 한국경제(403) · 서울경제(404) 는 응답 실패라 제외.
# --------------------------------------------------------------------------- #
def _gnews(q: str) -> str:
    return (
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote(q)
        + "&hl=ko&gl=KR&ceid=KR:ko"
    )


FEEDS = [
    ("google_kr_business", "구글뉴스 주제: 비즈니스(경제)",
     "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko", "google"),
    ("google_kr_search_jeungsi", "구글뉴스 검색: 증시", _gnews("증시"), "google"),
    ("google_kr_search_kospi", "구글뉴스 검색: 코스피", _gnews("코스피"), "google"),
    ("google_kr_search_jusik", "구글뉴스 검색: 주식", _gnews("주식"), "google"),
    ("google_kr_search_holdings", "구글뉴스 검색: 삼성전자·SK하이닉스·테슬라·엔비디아·비트코인",
     _gnews("삼성전자 OR SK하이닉스 OR 테슬라 OR 엔비디아 OR 비트코인"), "google"),
    ("google_kr_search_us", "구글뉴스 검색: 애플·마이크로소프트·팔란티어·아이온큐·TQQQ",
     _gnews("애플 OR 마이크로소프트 OR 팔란티어 OR 아이온큐 OR TQQQ"), "google"),
    ("google_kr_search_us2", "구글뉴스 검색: 알파벳·구글·조비 에비에이션·인노데이터",
     _gnews("알파벳 OR 구글 OR 조비 에비에이션 OR 인노데이터"), "google"),
    ("google_kr_search_crypto", "구글뉴스 검색: 리플·XRP·이더리움·솔라나·비트코인",
     _gnews("리플 OR XRP OR 이더리움 OR 솔라나 OR 비트코인"), "google"),
    ("yonhap_economy", "연합뉴스 경제", "https://www.yna.co.kr/rss/economy.xml", "yonhap"),
    ("mk_economy", "매일경제 경제", "https://www.mk.co.kr/rss/30000001/", "mk"),
]

# 사용자가 실제 보유 중인 미국 티커(앱 거래내역 기준) + 대표 관심 종목.
# prices.json 에는 국내주식·ETF·코인만 있어 미국 주식은 여기서 별칭을 보탠다.
US_ALIASES = {
    "TSLA": ("테슬라", "NASDAQ", ["테슬라", "Tesla", "TSLA"]),
    "NVDA": ("엔비디아", "NASDAQ", ["엔비디아", "NVIDIA", "NVDA"]),
    "AAPL": ("애플", "NASDAQ", ["애플", "Apple", "AAPL"]),
    "MSFT": ("마이크로소프트", "NASDAQ", ["마이크로소프트", "Microsoft", "MSFT"]),
    "GOOGL": ("알파벳(구글)", "NASDAQ", ["알파벳", "구글", "Google", "Alphabet", "GOOGL", "GOOG"]),
    "PLTR": ("팔란티어", "NASDAQ", ["팔란티어", "Palantir", "PLTR"]),
    "IONQ": ("아이온큐", "NYSE", ["아이온큐", "IonQ", "IONQ"]),
    "TQQQ": ("TQQQ 나스닥3배", "NASDAQ", ["TQQQ"]),
    "JOBY": ("조비에비에이션", "NYSE", ["조비에비에이션", "조비 에비에이션", "Joby", "JOBY"]),
    "INOD": ("인노데이터", "NASDAQ", ["인노데이터", "Innodata", "INOD"]),
}

# 수동 보강 별칭 (시세 목록의 공식 명칭만으로는 헤드라인에 안 잡히는 것들)
MANUAL_KR_ALIASES = {
    "005930": ["삼전"],
    "000660": ["하이닉스", "에스케이하이닉스"],
}
MANUAL_CRYPTO_ALIASES = {
    "KRW-XRP": ["리플", "엑스알피"],
    "KRW-BTC": ["비트"],
    "KRW-ETH": ["이더"],
}
MANUAL_MULTI_ALIASES = {  # 별칭 하나가 여러 종목을 가리키는 경우
    "삼전닉스": ["005930", "000660"],
}
CRYPTO_TICKER_WHITELIST = {
    "BTC", "XRP", "ETH", "PEPE", "SHIB", "SOL", "DOGE", "ADA", "USDT", "TRX",
    "BCH", "LINK", "AVAX", "DOT", "SUI",
}

# 오매칭 방지 ①: 2글자 이하 짧은 이름 중 일반 명사로 흔히 쓰이는 것들 (모든 섹션 공통)
SHORT_STOPLIST = {
    # 국내 주식 2글자 이름 (남성=KOSPI 004270 은 '북한 남성' 같은 일반 명사와 겹쳐 제외,
    # 조비=KOSPI 001550 은 미국 조비 에비에이션(JOBY) 기사에 더 자주 나와 제외)
    "대상", "신원", "상보", "태양", "진도", "삼일", "나노", "국전", "레몬", "선진", "원",
    "씨앗", "아하", "남성", "조비",
    # 코인 2글자 이름
    "가스", "메탈", "네오", "세이", "아크", "앵커", "아더", "커브", "빔", "셀로", "캡",
    "바나", "썬", "펄", "리", "보라", "자마", "조라", "디아", "사인", "헌트", "카바",
    "미나", "플룸", "돌핀", "프롬", "볼타", "젠신", "아캄", "토시", "쓰론", "수이",
}
# 오매칭 방지 ②: 긴 이름이라도 일반 명사·코너명과 겹치는 것 (모든 섹션 공통)
#   머니무브(KONEX 179720)는 증권방송 코너 이름으로도 쓰여 오매칭이 확인됨.
GENERAL_STOPLIST = {"머니무브", "질경이"}
# 오매칭 방지 ③: 코인 이름 중 일반 명사와 겹치는 것 (코인 별칭에만 적용 — 국내 주식 '하이브'는 유지)
CRYPTO_STOPLIST = {"스테이블", "사이버", "하이브"}
# 오매칭 방지 ④: 짧은 라틴 이름 중 영어 일반 단어와 같은 것 (NEW=160550 · NICE=034310)
LATIN_STOPLIST = {"NEW", "NICE"}

# 단신 제외 필터 — 부고·인사·동정·알림 등 사람·공지 단신은 종목 뉴스가 아니다.
EXCLUDE_TITLE_RE = re.compile(
    r"\[(?:부고|부음|인사|동정|알림|포고)\]\s*"
    r"|(?:별세|타계|부친상|모친상|시부상|빙부상|장인상|장모상|조부상|조모상|형제상|자매상|자녀상|숙부상|숙모상)"
)

# 조사(허용 접미사): 이름 뒤에 바로 붙는 한글이 이 목록으로 시작하면 같은 단어로 본다.
PARTICLES = (
    "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "와", "과", "로", "서",
    "야", "요", "다", "까", "나", "며", "임", "였", "주", "측", "쪽", "株", "제", "발",
    "행", "급", "선", "력", "용", "계", "사", "상", "분", "차", "년", "월", "일", "시",
    "수", "비", "당", "율", "률", "값",
)

HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
ALNUM_ASCII_RE = re.compile(r"[A-Za-z0-9]")


def warn(msg: str) -> None:
    """GitHub Actions 로그에 경고 주석을 남긴다."""
    print(f"::warning::{msg}")


def _safe_err(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code} {e.reason}"[:200]
    if isinstance(e, urllib.error.URLError):
        return f"URLError {e.reason}"[:200]
    return f"{type(e).__name__}: {e}"[:200]


def http_get(url: str, retries: int = 1, accept: str = "*/*"):
    """GET → bytes. 실패하면 짧게 쉬었다가 한 번 더. 그래도 실패면 예외."""
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise last  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# 피드 수집 · 파싱
# --------------------------------------------------------------------------- #
def load_feed_xml(feed_id: str, url: str, offline_dir: str | None):
    """(status, data) — offline_dir 가 있으면 그 폴더의 <feed_id>.xml 을 읽는다(네트워크 없음)."""
    if offline_dir:
        p = Path(offline_dir) / (feed_id + ".xml")
        if p.exists():
            return "ok(cache)", p.read_bytes()
        return "skip(no cache)", None
    try:
        data = http_get(url, retries=1, accept="application/rss+xml, application/xml, text/xml, */*")
        return "http 200", data
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", None)
        return (f"fail http {code}" if code else f"fail {type(e).__name__}"), None


def clean_title(title: str) -> str:
    t = html.unescape(title or "")
    t = unicodedata.normalize("NFKC", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def parse_pubdate(pub: str):
    """RFC822 pubDate → KST ISO(+09:00). '+09:00' 꼴 오프셋은 email.utils 가 naive 로 돌려주므로 직접 보정."""
    if not pub:
        return None
    try:
        dt = parsedate_to_datetime(pub)
    except Exception:  # noqa: BLE001
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        m = re.search(r"([+-])(\d{2}):?(\d{2})\s*$", pub)
        if m:
            sign = 1 if m.group(1) == "+" else -1
            off = timedelta(hours=int(m.group(2)), minutes=int(m.group(3))) * sign
            dt = dt.replace(tzinfo=timezone(off))
        else:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).isoformat(timespec="seconds")


def parse_items(data: bytes, feed_id: str, feed_kind: str):
    root = ET.fromstring(data)
    out = []
    for it in root.findall("./channel/item"):
        title = clean_title(it.findtext("title") or "")
        link = (it.findtext("link") or "").strip()
        src = (it.findtext("source") or it.findtext("{http://purl.org/dc/elements/1.1/}creator") or "").strip()
        if feed_kind == "yonhap":
            src = "연합뉴스"
        elif feed_kind == "mk":
            src = "매일경제"
        # 구글뉴스 제목 끝의 " - 언론사" 접미사 제거 (출처는 source 필드로 분리)
        if feed_kind == "google" and src and title.endswith(" - " + src):
            title = title[: -(len(src) + 3)].strip()
        published = parse_pubdate((it.findtext("pubDate") or "").strip())
        if not title or not link or not published:
            continue
        out.append({
            "title": title, "source": src or "(출처 없음)", "published_at": published,
            "url": link, "feed": feed_id,
        })
    return out


# --------------------------------------------------------------------------- #
# 종목 별칭 역인덱스 · 제목 매칭
# --------------------------------------------------------------------------- #
def build_alias_index(prices: dict):
    """alias(정규화) -> list[(ticker, name, market, section)]"""
    idx = defaultdict(list)
    stats = {"skipped": 0}

    def add(alias, ticker, name, market, section):
        a = unicodedata.normalize("NFKC", alias).strip()
        if not a:
            return
        is_latin = not HANGUL_RE.search(a)
        if is_latin:
            if len(a) < 3:  # LG·SK·CJ·KT 등 1~2글자 라틴 이름 제외
                stats["skipped"] += 1
                return
            if a.upper() in LATIN_STOPLIST:  # Brand New·nice 처럼 영어 일반 단어와 겹치는 것
                stats["skipped"] += 1
                return
        else:
            if len(a) < 2:
                stats["skipped"] += 1
                return
            if a in SHORT_STOPLIST or a in GENERAL_STOPLIST:
                stats["skipped"] += 1
                return
            if section == "crypto" and a in CRYPTO_STOPLIST:
                stats["skipped"] += 1
                return
        rec = (ticker, name, market, section)
        if rec not in idx[a]:
            idx[a].append(rec)

    for code, v in (prices.get("kr_stocks") or {}).items():
        add(v.get("name", ""), code, v.get("name", ""), v.get("market", "KR"), "kr")
        for extra in MANUAL_KR_ALIASES.get(code, []):
            add(extra, code, v.get("name", ""), v.get("market", "KR"), "kr")
    for code, v in (prices.get("kr_etfs") or {}).items():
        add(v.get("name", ""), code, v.get("name", ""), "ETF", "etf")
    kr_aliases = set(idx.keys())
    for key, v in (prices.get("crypto") or {}).items():
        ticker = key.split("-", 1)[-1]
        name = v.get("name", "")
        base = re.sub(r"\(.*?\)", "", name).strip()
        if len(name) >= 3 or name == "페페":
            add(name, key, name, "CRYPTO", "crypto")
        if base and base != name:
            add(base, key, name, "CRYPTO", "crypto")
        # 코인 이름이 국내 주식명과 같으면(예: 하이브) 국내 주식만 인정
        if name in kr_aliases:
            idx[name] = [t for t in idx[name] if t[0] != key]
        if ticker in CRYPTO_TICKER_WHITELIST:
            add(ticker, key, name, "CRYPTO", "crypto")
        for extra in MANUAL_CRYPTO_ALIASES.get(key, []):
            add(extra, key, name, "CRYPTO", "crypto")
    for ticker, (name, market, aliases) in US_ALIASES.items():
        for a in aliases:
            add(a, ticker, name, market, "us")
    for alias, tickers in MANUAL_MULTI_ALIASES.items():
        for tk in tickers:
            if tk in (prices.get("kr_stocks") or {}):
                v = prices["kr_stocks"][tk]
                add(alias, tk, v.get("name", ""), v.get("market", "KR"), "kr")
    return idx, stats


def valid_korean_boundary(title, start, end):
    prev = title[start - 1] if start > 0 else ""
    nxt = title[end] if end < len(title) else ""
    # 앞 글자가 한글이거나 영문/숫자면 더 긴 단어의 일부로 본다 (예: 실"효성", "웰크론"한텍)
    if prev and (HANGUL_RE.match(prev) or ALNUM_ASCII_RE.match(prev)):
        return False
    if nxt and ALNUM_ASCII_RE.match(nxt):
        return False
    if nxt and HANGUL_RE.match(nxt):
        rest = title[end:]
        return any(rest.startswith(p) for p in PARTICLES)
    return True


def valid_latin_boundary(title, start, end):
    prev = title[start - 1] if start > 0 else ""
    nxt = title[end] if end < len(title) else ""
    if prev and ALNUM_ASCII_RE.match(prev):
        return False
    if nxt and ALNUM_ASCII_RE.match(nxt):
        return False
    return True


def match_title(title, idx, aliases_by_len):
    """제목에서 별칭을 찾는다. 겹치면 긴 별칭 우선(예: 카카오뱅크 > 카카오, SK하이닉스 > 하이닉스)."""
    cands = []
    t_low = title.lower()
    for alias in aliases_by_len:
        is_latin = not HANGUL_RE.search(alias)
        # 라틴 별칭(Tesla·TSLA·BTC·TQQQ 등)은 대소문자 무시, 한글 별칭은 원문 그대로
        hay = t_low if is_latin else title
        al = alias.lower() if is_latin else alias
        start = 0
        while True:
            i = hay.find(al, start)
            if i < 0:
                break
            j = i + len(al)
            ok = valid_latin_boundary(title, i, j) if is_latin else valid_korean_boundary(title, i, j)
            if ok:
                cands.append((i, j, alias))
            start = i + 1
    if not cands:
        return []
    # 긴 별칭 우선, 같은 길이면 왼쪽 우선 → 겹치는 짧은 매칭 제거
    cands.sort(key=lambda c: (-(c[1] - c[0]), c[0]))
    chosen = []
    for c in cands:
        if all(c[1] <= o[0] or c[0] >= o[1] for o in chosen):
            chosen.append(c)
    chosen.sort(key=lambda c: c[0])
    out = []
    for i, j, alias in chosen:
        for ticker, name, market, section in idx[alias]:
            out.append({"ticker": ticker, "name": name, "market": market,
                        "section": section, "alias": alias})
    return out


def norm_title_key(title: str) -> str:
    t = (title or "").lower()
    return re.sub(r"[\W_]+", "", t, flags=re.UNICODE)


def norm_name(name: str) -> str:
    """앱(normHoldText)과 같은 방식 — 공백 제거 + 소문자."""
    return re.sub(r"\s+", "", (name or "")).lower()


# --------------------------------------------------------------------------- #
# 기존 news.json 읽기 · 쓰기
# --------------------------------------------------------------------------- #
def load_existing(out_path: Path):
    try:
        with out_path.open(encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), dict):
        return None
    return doc


def comparable(doc: dict) -> str:
    """updated_at 을 뺀 비교용 문자열."""
    rest = {k: v for k, v in doc.items() if k != "updated_at"}
    return json.dumps(rest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_doc(out_path: Path, doc: dict) -> None:
    """한 종목 한 줄 형식으로 쓴다(파일 크기는 작게, git diff 는 읽기 쉽게)."""
    dumps = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))  # noqa: E731
    lines = ["{"]
    lines.append(f'"schema":{dumps(doc["schema"])},')
    lines.append(f'"updated_at":{dumps(doc["updated_at"])},')
    lines.append(f'"retention_days":{dumps(doc["retention_days"])},')
    lines.append(f'"max_per_symbol":{dumps(doc["max_per_symbol"])},')
    lines.append(f'"sources_note":{dumps(doc["sources_note"])},')
    lines.append(f'"stats":{dumps(doc["stats"])},')
    lines.append(f'"names":{dumps(doc["names"])},')
    lines.append('"items":{')
    items = list(doc["items"].items())
    for i, (k, v) in enumerate(items):
        comma = "," if i < len(items) - 1 else ""
        lines.append(f"{dumps(k)}:{dumps(v)}{comma}")
    lines.append("}")
    lines.append("}")
    text = "\n".join(lines) + "\n"
    json.loads(text)  # 유효성 자체 검증

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(out_path)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def load_prices(prices_arg: str, offline: bool):
    p = Path(prices_arg)
    if offline and p.exists():
        return json.loads(p.read_text(encoding="utf-8")), "local"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")), "local"
    raw = http_get(PRICES_URL, retries=1, accept="application/json")
    return json.loads(raw.decode("utf-8")), "live"


def main() -> int:
    ap = argparse.ArgumentParser(description="my-asset-prices news.json 갱신")
    ap.add_argument("--prices", default=str(PRICES_PATH), help="prices.json 경로(없으면 라이브 URL)")
    ap.add_argument("--out", default=str(OUT_PATH), help="출력 news.json 경로")
    ap.add_argument("--offline", metavar="RAW_DIR", default=None,
                    help="RAW_DIR 의 <feed_id>.xml 캐시 재사용(네트워크 요청 없음)")
    ap.add_argument("--days", type=int, default=RETENTION_DAYS, help="보관 일수(기본 7)")
    ap.add_argument("--max-per-symbol", type=int, default=MAX_PER_SYMBOL, help="종목당 최대 건수(기본 5)")
    args = ap.parse_args()

    out_path = Path(args.out)
    t_all = time.time()

    # 1) 종목 목록 (prices.json) — 같은 저장소 파일 우선
    try:
        prices, prices_src = load_prices(args.prices, bool(args.offline))
    except Exception as e:  # noqa: BLE001
        warn(f"prices.json 을 읽지 못해 뉴스 수집을 건너뜁니다(기존 news.json 유지): {_safe_err(e)}")
        return 0
    n_kr = len(prices.get("kr_stocks") or {})
    n_etf = len(prices.get("kr_etfs") or {})
    n_coin = len(prices.get("crypto") or {})
    print(f"[prices] {prices_src} updated_at={prices.get('updated_at')} kr={n_kr} etf={n_etf} crypto={n_coin}")

    # 2) 피드 순차 수집 (한 번에 하나씩, 1초 간격)
    feed_report = []
    all_items = []
    for feed_id, label, url, kind in FEEDS:
        status, data = load_feed_xml(feed_id, url, args.offline)
        n = 0
        if data:
            try:
                items = parse_items(data, feed_id, kind)
                n = len(items)
                all_items.extend(items)
            except Exception as e:  # noqa: BLE001
                status = f"parse fail {type(e).__name__}"
        feed_report.append({"id": feed_id, "label": label, "status": status, "items": n})
        print(f"[feed] {feed_id}: {status} items={n}")
        if not args.offline:
            time.sleep(FEED_PAUSE_SEC)

    feeds_ok = sum(1 for f in feed_report if f["items"] > 0)

    # 3) 안전장치 — 수집 성공 피드가 0건이면 기존 news.json 보존(덮어쓰지 않음)
    if feeds_ok == 0:
        warn("수집 성공 피드가 0건이라 기존 docs/news.json 을 그대로 보존합니다.")
        print("[abort] feeds_ok=0 — 기존 news.json 유지")
        return 0

    # 4) 중복 제거(제목 정규화, 먼저 나온 피드 우선) · 단신 제외 · 최근 N일 필터
    now_kst = datetime.now(KST)
    cutoff = (now_kst - timedelta(days=args.days)).isoformat(timespec="seconds")
    seen_titles = set()
    unique = []
    dup_count = 0
    excluded_notice = 0
    for it in all_items:
        k = norm_title_key(it["title"])
        if k in seen_titles:
            dup_count += 1
            continue
        seen_titles.add(k)
        if EXCLUDE_TITLE_RE.search(it["title"]):
            excluded_notice += 1
            continue
        if not it["published_at"] or it["published_at"] < cutoff:
            continue
        rec = {kk: it[kk] for kk in ("title", "source", "published_at", "url")}
        unique.append(rec)

    # 5) 역인덱스 매칭 → 종목별 목록 (최신순)
    idx, idx_stats = build_alias_index(prices)
    aliases_by_len = sorted(idx.keys(), key=len, reverse=True)
    print(f"[index] aliases={len(idx)} skipped={idx_stats['skipped']}")

    new_by_symbol = defaultdict(list)
    name_by_key = {}
    matched_articles = 0
    for it in unique:
        matches = match_title(it["title"], idx, aliases_by_len)
        if not matches:
            continue
        matched_articles += 1
        seen_tk = set()
        for m in matches:
            tk = m["ticker"]
            if tk in seen_tk:
                continue
            seen_tk.add(tk)
            new_by_symbol[tk].append({
                "title": it["title"], "source": it["source"],
                "published_at": it["published_at"], "url": it["url"],
            })
            name_by_key.setdefault(tk, m["name"])

    # 6) 지난 실행분과 합쳐 롤링 — 최근 N일 이내만, 종목당 최신순 최대 M건
    existing = load_existing(out_path)
    old_raw = {}
    old_names_rev = {}
    if existing:
        for k, arr in (existing.get("items") or {}).items():
            if isinstance(arr, list):
                old_raw[str(k).upper()] = arr
        for nk, key in (existing.get("names") or {}).items():
            if isinstance(key, str):
                old_names_rev[nk] = key.upper()

    # 지난 실행분도 지금 규칙으로 다시 매칭해 본다 — 스톱리스트 보강 등으로 더 이상
    # 그 종목에 맞지 않는 옛 기사(오매칭)는 같이 걷어낸다.
    old_items = defaultdict(list)
    for tk, arr in old_raw.items():
        for rec in arr:
            if not isinstance(rec, dict):
                continue
            title = str(rec.get("title") or "").strip()
            if not title:
                continue
            hit = None
            for m in match_title(title, idx, aliases_by_len):
                if m["ticker"] == tk:
                    hit = m
                    break
            if not hit:
                continue
            old_items[tk].append(rec)
            name_by_key.setdefault(tk, hit["name"])
    # 이전 names 키(정규화 이름) — 이름을 알 수 없는 옛 종목의 폴백
    for nk, key in old_names_rev.items():
        if key not in name_by_key and (key in new_by_symbol or key in old_items):
            name_by_key[key] = nk

    final = {}
    all_keys = set(new_by_symbol.keys()) | set(old_items.keys()) | set(name_by_key.keys())
    for tk in all_keys:
        cands = []
        for rec in list(new_by_symbol.get(tk, [])) + list(old_items.get(tk, [])):
            if not isinstance(rec, dict):
                continue
            title = str(rec.get("title") or "").strip()
            url = str(rec.get("url") or "").strip()
            pub = str(rec.get("published_at") or "").strip()
            if not title or not url or not pub or pub < cutoff:
                continue
            if EXCLUDE_TITLE_RE.search(title):
                continue
            cands.append({
                "title": title,
                "source": str(rec.get("source") or "").strip() or "(출처 없음)",
                "published_at": pub,
                "url": url,
            })
        if not cands:
            continue
        cands.sort(key=lambda r: r["published_at"], reverse=True)
        kept, seen_u, seen_t = [], set(), set()
        for rec in cands:
            u = rec["url"]
            t = norm_title_key(rec["title"])
            if u in seen_u or t in seen_t:
                continue
            seen_u.add(u)
            seen_t.add(t)
            kept.append(rec)
            if len(kept) >= args.max_per_symbol:
                break
        if kept:
            final[tk] = kept

    # 종목명 정확 일치 폴백용 names 맵 (서로 다른 종목이 같은 이름이면 뺀다)
    name_collide = set()
    names = {}
    for tk in final.keys():
        nm = name_by_key.get(tk)
        if not nm:
            continue
        nk = norm_name(nm)
        if not nk:
            continue
        if nk in names and names[nk] != tk:
            name_collide.add(nk)
            continue
        names[nk] = tk
    for nk in name_collide:
        names.pop(nk, None)
    names = dict(sorted(names.items()))

    items_out = dict(sorted(final.items(), key=lambda kv: (-len(kv[1]), kv[0])))
    total_items = sum(len(v) for v in items_out.values())
    pubs = [r["published_at"] for v in items_out.values() for r in v]

    doc = {
        "schema": SCHEMA,
        "updated_at": "",
        "retention_days": args.days,
        "max_per_symbol": args.max_per_symbol,
        "sources_note": SOURCES_NOTE,
        "stats": {
            "feeds_tried": len(feed_report),
            "feeds_ok": feeds_ok,
            "raw_items": len(all_items),
            "duplicates_removed": dup_count,
            "excluded_notices": excluded_notice,
            "unique_items": len(unique),
            "matched_articles": matched_articles,
            "symbols": len(items_out),
            "items": total_items,
            "published_from": min(pubs) if pubs else None,
            "published_to": max(pubs) if pubs else None,
        },
        "names": names,
        "items": items_out,
    }

    # 7) 결과가 기존과 같으면 파일 유지(updated_at 도 그대로 — 커밋 없음)
    if existing and comparable(existing) == comparable(doc):
        print("변경 없음 — docs/news.json 그대로 유지")
        return 0

    doc["updated_at"] = datetime.now(KST).isoformat(timespec="seconds")
    write_doc(out_path, doc)
    size = out_path.stat().st_size
    elapsed = round(time.time() - t_all, 2)
    print(f"[out] {out_path} {size:,} bytes ({size / 1024:.1f} KB) in {elapsed}s")
    print(f"[stats] {json.dumps(doc['stats'], ensure_ascii=False)}")
    top = sorted(items_out.items(), key=lambda kv: -len(kv[1]))[:15]
    print("[top symbols]")
    for tk, arr in top:
        print(f"  {len(arr):2d} {tk:9s} {arr[0]['title'][:70]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
