#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""my-asset-prices — 무료 공개 API에서 시세를 모아 docs/prices.json 을 만든다.

소스
  - 국내 주식 : 공공데이터포털 금융위원회_주식시세정보 (getStockPriceInfo_V3)
  - 국내 ETF  : 공공데이터포털 금융위원회_증권상품시세정보 (getETFPriceInfo_V3)
  - 가상화폐  : 업비트 공개 API (키 불필요)
  - 환율      : Frankfurter API (키 불필요, 각국 중앙은행 기준환율 교차환산)

안전장치
  - 어느 소스가 실패하거나 결과가 0건(또는 비정상적으로 적음)이면 기존 prices.json 의
    해당 섹션을 덮어쓰지 않고 그대로 유지한다.
  - 데이터가 이전과 같으면 파일을 다시 쓰지 않는다(updated_at 유지 → 커밋 없음).
  - API 키는 환경변수 DATA_GO_KR_API_KEY 로만 받는다. 출력·파일·로그에 남기지 않는다.

표준 라이브러리만 사용한다(외부 패키지 없음).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "docs" / "prices.json"

USER_AGENT = "my-asset-prices/1.0 (+https://github.com/yongun24/my-asset-prices)"
HTTP_TIMEOUT = 45

SOURCE_NOTE = (
    "국내 주식·ETF: 금융위원회·한국거래소(공공데이터포털, 전일 종가 기준, "
    "영업일 다음 날 13시 이후 갱신) / 가상화폐: 업비트 공개 API"
)
FX_SOURCE_NOTE = (
    "환율: Frankfurter API(각국 중앙은행 기준환율 교차환산, 키 불필요) "
    "— 한국수출입은행 고시환율은 키 등록 후 대체 예정"
)

PD_STOCK_URL = (
    "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3"
)
PD_ETF_URL = (
    "https://apis.data.go.kr/1160100/GetSecuritiesProductInfoService_V3/getETFPriceInfo_V3"
)
UPBIT_MARKETS_URL = "https://api.upbit.com/v1/market/all"
UPBIT_TICKER_URL = "https://api.upbit.com/v1/ticker"
FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest"

PAGE_SIZE = 5000
MAX_PAGES = 10
LOOKBACK_DAYS = 12

# 비정상적으로 적게 들어온 응답은 실패로 본다(기존 데이터 유지).
MIN_STOCK_ITEMS = 100
MIN_ETF_ITEMS = 50
MIN_CRYPTO_RATIO = 0.5

# (통화코드, 표시 이름, 단위)
FX_LIST = [
    ("USD", "미국 달러", 1),
    ("CNY", "중국 위안", 1),
    ("JPY", "일본 엔", 100),
    ("HKD", "홍콩 달러", 1),
    ("EUR", "유로", 1),
]

_SECRET_GUARD = ""  # 로그에 키가 섞이지 않도록 치환할 값(값 자체는 절대 출력하지 않음)


def warn(msg: str) -> None:
    """GitHub Actions 로그에 경고 주석을 남긴다."""
    if _SECRET_GUARD:
        msg = msg.replace(_SECRET_GUARD, "***")
    print(f"::warning::{msg}")


def _safe_err(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        msg = f"HTTP {e.code} {e.reason}"
    elif isinstance(e, urllib.error.URLError):
        msg = f"URLError {e.reason}"
    else:
        msg = f"{type(e).__name__}: {e}"
    if _SECRET_GUARD:
        msg = msg.replace(_SECRET_GUARD, "***")
    return msg[:200]


def http_get_json(url: str, params: dict | None = None, retries: int = 2):
    """GET → JSON. 실패 시 짧게 쉬었다가 재시도. URL(키 포함)은 로그에 남기지 않는다."""
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                raw = resp.read()
            return json.loads(raw.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                print(f"[retry {attempt + 1}] {_safe_err(e)}")
                time.sleep(2 * (attempt + 1))
    raise last  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# 공공데이터포털 (국내 주식 · ETF)
# --------------------------------------------------------------------------- #


def _pd_call(api_url: str, key: str, params: dict):
    p = dict(params)
    p["serviceKey"] = key
    p["resultType"] = "json"
    data = http_get_json(api_url, p)
    resp = data.get("response") or {}
    header = resp.get("header") or {}
    if str(header.get("resultCode")) != "00":
        raise RuntimeError(
            f"공공데이터포털 오류 {header.get('resultCode')} {header.get('resultMsg')}"
        )
    body = resp.get("body") or {}
    total = int(body.get("totalCount") or 0)
    items = body.get("items")
    if isinstance(items, dict):
        items = items.get("item")
    if items in (None, ""):
        items = []
    elif not isinstance(items, list):
        items = [items]
    return total, items


def find_latest_bas_dt(key: str) -> str | None:
    """오늘(KST)부터 거슬러 올라가며 데이터가 있는 가장 최근 영업일(basDt)을 찾는다."""
    today = datetime.now(KST).date()
    for offset in range(LOOKBACK_DAYS):
        d = (today - timedelta(days=offset)).strftime("%Y%m%d")
        try:
            total, _ = _pd_call(
                PD_STOCK_URL, key, {"basDt": d, "numOfRows": 1, "pageNo": 1}
            )
        except Exception as e:  # noqa: BLE001
            warn(f"주식시세 기준일 조회 실패({d}): {_safe_err(e)}")
            return None
        if total > 0:
            return d
    return None


def fetch_pd_all(api_url: str, key: str, bas_dt: str):
    """basDt 하루치 전종목을 페이지 순회로 모두 가져온다."""
    items = []
    total = None
    page = 1
    while page <= MAX_PAGES:
        t, batch = _pd_call(
            api_url,
            key,
            {"basDt": bas_dt, "numOfRows": PAGE_SIZE, "pageNo": page},
        )
        if total is None:
            total = t
        items.extend(batch)
        if not batch or len(items) >= total:
            break
        page += 1
    return total or 0, items


def to_num(v):
    """문자열·숫자를 JSON 숫자로. 빈 값은 None. 정수값이면 int 로."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    else:
        s = str(v).strip()
        if s == "":
            return None
        try:
            f = float(s)
        except ValueError:
            return None
    return int(f) if f.is_integer() else f


def to_pct(v):
    n = to_num(v)
    return None if n is None else round(float(n), 4)


def collect_kr_stocks(key: str, bas_dt: str) -> dict:
    if not key:
        raise RuntimeError("DATA_GO_KR_API_KEY 없음")
    total, items = fetch_pd_all(PD_STOCK_URL, key, bas_dt)
    out = {}
    for it in items:
        if str(it.get("basDt", "")) != bas_dt:
            continue
        code = str(it.get("srtnCd", "")).strip()
        price = to_num(it.get("clpr"))
        if not code or price is None:
            continue
        out[code] = {
            "code": code,
            "name": str(it.get("itmsNm", "")).strip(),
            "price": price,
            "chg": to_num(it.get("vs")),
            "pct": to_pct(it.get("fltRt")),
            "market": str(it.get("mrktCtg", "")).strip(),
            "basDt": bas_dt,
        }
    if len(out) < MIN_STOCK_ITEMS:
        raise RuntimeError(f"주식 수집 건수 부족({len(out)}건 / totalCount={total})")
    return dict(sorted(out.items()))


def collect_kr_etfs(key: str, bas_dt: str) -> dict:
    if not key:
        raise RuntimeError("DATA_GO_KR_API_KEY 없음")
    total, items = fetch_pd_all(PD_ETF_URL, key, bas_dt)
    out = {}
    for it in items:
        if str(it.get("basDt", "")) != bas_dt:
            continue
        code = str(it.get("srtnCd", "")).strip()
        price = to_num(it.get("clpr"))
        if not code or price is None:
            continue
        rec = {
            "code": code,
            "name": str(it.get("itmsNm", "")).strip(),
            "price": price,
            "chg": to_num(it.get("vs")),
            "pct": to_pct(it.get("fltRt")),
            "basDt": bas_dt,
        }
        nav = to_num(it.get("nav"))
        if nav is not None:
            rec["nav"] = nav
        out[code] = rec
    if len(out) < MIN_ETF_ITEMS:
        raise RuntimeError(f"ETF 수집 건수 부족({len(out)}건 / totalCount={total})")
    return dict(sorted(out.items()))


# --------------------------------------------------------------------------- #
# 업비트 (가상화폐, 키 불필요)
# --------------------------------------------------------------------------- #


def collect_crypto() -> dict:
    markets = http_get_json(UPBIT_MARKETS_URL)
    if not isinstance(markets, list) or not markets:
        raise RuntimeError("업비트 마켓 목록이 비어 있음")
    krw = {
        str(m.get("market")): str(m.get("korean_name") or m.get("market"))
        for m in markets
        if str(m.get("market", "")).startswith("KRW-")
    }
    if not krw:
        raise RuntimeError("업비트 KRW 마켓이 없음")

    syms = sorted(krw)
    tickers = []
    for i in range(0, len(syms), 100):
        batch = syms[i : i + 100]
        data = http_get_json(UPBIT_TICKER_URL, {"markets": ",".join(batch)})
        if not isinstance(data, list):
            raise RuntimeError("업비트 시세 응답 형식 오류")
        tickers.extend(data)

    out = {}
    for t in tickers:
        sym = t.get("market")
        if sym not in krw:
            continue
        price = to_num(t.get("trade_price"))
        rate = to_num(t.get("signed_change_rate"))
        if price is None or rate is None:
            continue
        out[sym] = {
            "name": krw[sym],
            "price": price,
            "pct": round(float(rate) * 100, 4),
        }
    minimum = max(10, int(len(krw) * MIN_CRYPTO_RATIO))
    if len(out) < minimum:
        raise RuntimeError(f"업비트 수집 건수 부족({len(out)}/{len(krw)})")
    return dict(sorted(out.items()))


# --------------------------------------------------------------------------- #
# Frankfurter (환율, 키 불필요)
# --------------------------------------------------------------------------- #


def collect_fx() -> dict:
    data = http_get_json(
        FRANKFURTER_URL,
        {"base": "KRW", "symbols": "USD,CNY,JPY,HKD,EUR"},
    )
    if not isinstance(data, dict):
        raise RuntimeError("환율 응답 형식 오류")
    rates = data.get("rates") or {}
    date = str(data.get("date") or "")
    out = {}
    for code, name, unit in FX_LIST:
        r = to_num(rates.get(code))
        if not r:
            continue
        out[code] = {
            "name": name,
            "unit": unit,
            "krw": round(unit / float(r), 2),
            "date": date,
        }
    if len(out) < len(FX_LIST):
        raise RuntimeError(f"환율 항목 부족({len(out)}/{len(FX_LIST)})")
    return out


# --------------------------------------------------------------------------- #
# 합치기 · 쓰기
# --------------------------------------------------------------------------- #


def load_existing() -> dict:
    try:
        with OUT_PATH.open(encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:  # noqa: BLE001
        warn(f"기존 prices.json 읽기 실패(무시하고 새로 만듦): {e}")
        return {}


def section_or_keep(existing: dict, name: str, collector, default):
    try:
        data = collector()
        print(f"[ok] {name}: {len(data)}건")
        return data
    except Exception as e:  # noqa: BLE001
        kept = existing.get(name, default)
        if not isinstance(kept, dict):
            kept = default
        warn(f"{name} 수집 실패 — 기존 데이터 유지({len(kept)}건): {_safe_err(e)}")
        return kept


def comparable(doc: dict) -> str:
    """updated_at 을 뺀 나머지를 비교용 문자열로."""
    rest = {k: v for k, v in doc.items() if k != "updated_at"}
    return json.dumps(rest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_doc(doc: dict) -> None:
    """한 레코드 한 줄 형식으로 쓴다(파일 크기는 작게, git diff 는 읽기 쉽게)."""
    dumps = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))  # noqa: E731
    lines = ["{"]
    lines.append(f'"updated_at":{dumps(doc["updated_at"])},')
    lines.append(f'"source_note":{dumps(doc["source_note"])},')
    lines.append(f'"fx_source_note":{dumps(doc["fx_source_note"])},')
    lines.append(f'"kr_bas_dt":{dumps(doc["kr_bas_dt"])},')
    lines.append(f'"counts":{dumps(doc["counts"])},')
    sections = ("kr_stocks", "kr_etfs", "crypto", "fx")
    for sec in sections:
        obj = doc.get(sec) or {}
        lines.append(f'"{sec}":{{')
        items = list(obj.items())
        for i, (k, v) in enumerate(items):
            comma = "," if i < len(items) - 1 else ""
            lines.append(f"{dumps(k)}:{dumps(v)}{comma}")
        lines.append("}" + ("," if sec != sections[-1] else ""))
    lines.append("}")
    text = "\n".join(lines) + "\n"
    json.loads(text)  # 유효성 자체 검증

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(OUT_PATH)


def main() -> int:
    global _SECRET_GUARD
    key = os.environ.get("DATA_GO_KR_API_KEY", "").strip()
    _SECRET_GUARD = key

    existing = load_existing()

    bas_dt = find_latest_bas_dt(key) if key else None
    if bas_dt:
        print(f"[info] 최신 영업일(basDt): {bas_dt}")
        stocks = section_or_keep(
            existing, "kr_stocks", lambda: collect_kr_stocks(key, bas_dt), {}
        )
        etfs = section_or_keep(
            existing, "kr_etfs", lambda: collect_kr_etfs(key, bas_dt), {}
        )
    else:
        if not key:
            warn("DATA_GO_KR_API_KEY 가 없어 국내 주식·ETF 는 기존 데이터를 유지합니다.")
        else:
            warn("최근 영업일 데이터를 찾지 못해 국내 주식·ETF 는 기존 데이터를 유지합니다.")
        stocks = existing.get("kr_stocks") or {}
        etfs = existing.get("kr_etfs") or {}

    crypto = section_or_keep(existing, "crypto", collect_crypto, {})
    fx = section_or_keep(existing, "fx", collect_fx, {})

    # kr_bas_dt: 실제로 prices.json 에 담긴 국내 데이터의 최신 기준일
    dates = []
    for sec in (stocks, etfs):
        for rec in sec.values():
            d = str(rec.get("basDt") or "")
            if d:
                dates.append(d)
    kr_bas_dt = max(dates) if dates else str(existing.get("kr_bas_dt") or "")

    doc = {
        "updated_at": str(existing.get("updated_at") or ""),
        "source_note": SOURCE_NOTE,
        "fx_source_note": FX_SOURCE_NOTE,
        "kr_bas_dt": kr_bas_dt,
        "counts": {
            "kr_stocks": len(stocks),
            "kr_etfs": len(etfs),
            "crypto": len(crypto),
            "fx": len(fx),
        },
        "kr_stocks": stocks,
        "kr_etfs": etfs,
        "crypto": crypto,
        "fx": fx,
    }

    if existing and comparable(existing) == comparable(doc):
        print("변경 없음 — docs/prices.json 그대로 유지")
        return 0

    doc["updated_at"] = datetime.now(KST).isoformat(timespec="seconds")
    write_doc(doc)
    print(
        "docs/prices.json 갱신 완료: "
        f"{OUT_PATH.stat().st_size:,} bytes, updated_at={doc['updated_at']}, "
        f"counts={json.dumps(doc['counts'], ensure_ascii=False)}"
    )

    for code in ("005930", "0219E0"):
        rec = stocks.get(code) or etfs.get(code)
        if rec:
            print(f"[sample] {code} {rec['name']} {rec['price']}")
    btc = crypto.get("KRW-BTC")
    if btc:
        print(f"[sample] KRW-BTC {btc['name']} {btc['price']} ({btc['pct']}%)")
    usd = fx.get("USD")
    if usd:
        print(f"[sample] USD {usd['krw']}원 ({usd['date']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
