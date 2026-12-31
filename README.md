# my-asset-prices

`내자산통합관리` 앱이 읽는 **무료 시세 데이터(`prices.json`)** 를 매일 자동으로 모아 공개하는 저장소입니다.
서버비 0원 · 개인정보 0 · 공개 데이터만 담습니다.

- 공개 주소 (GitHub Pages): <https://yongun24.github.io/my-asset-prices/prices.json>
- 안내 페이지: <https://yongun24.github.io/my-asset-prices/>
- 갱신: GitHub Actions, **평일 13:30 · 15:30 KST** (04:30 · 06:30 UTC) + 수동 실행(`workflow_dispatch`)

## 담기는 데이터

| 섹션 | 내용 | 출처 |
| --- | --- | --- |
| `kr_stocks` | 국내 주식 전종목 (전일 종가) | 공공데이터포털 금융위원회_주식시세정보 (`getStockPriceInfo_V3`) |
| `kr_etfs` | 국내 ETF 전종목 (커버드콜 포함) | 공공데이터포털 금융위원회_증권상품시세정보 (`getETFPriceInfo_V3`) |
| `crypto` | 업비트 KRW 마켓 전체 | 업비트 공개 API (키 불필요) |
| `fx` | USD · CNY · JPY · HKD · EUR 원화 환율 | Frankfurter API (각국 중앙은행 기준환율, 키 불필요) |

> 금융위 API는 **전일 종가** 기준이며 **영업일 다음 날 13시 이후** 갱신됩니다
> (금요일 데이터 → 다음 주 월요일 13시 이후).

## `prices.json` 구조

```jsonc
{
  "updated_at": "2026-12-29T16:20:00+09:00",   // 이 파일을 마지막으로 실제 갱신한 시각 (KST)
  "source_note": "국내 주식·ETF: 금융위원회·한국거래소(공공데이터포털, 전일 종가 기준, 영업일 다음 날 13시 이후 갱신) / 가상화폐: 업비트 공개 API",
  "fx_source_note": "환율: Frankfurter API(각국 중앙은행 기준환율 교차환산, 키 불필요) — 한국수출입은행 고시환율은 키 등록 후 대체 예정",
  "kr_bas_dt": "20261228",                      // 국내 주식·ETF 기준 영업일 (YYYYMMDD)
  "counts": { "kr_stocks": 2883, "kr_etfs": 1206, "crypto": 309, "fx": 5 },

  "kr_stocks": {
    "005930": { "code": "005930", "name": "삼성전자", "price": 178700, "chg": 1300, "pct": 0.73, "market": "KOSPI", "basDt": "20261228" }
  },
  "kr_etfs": {
    "0219E0": { "code": "0219E0", "name": "KODEX 200커버드콜액티브", "price": 5760, "chg": -95, "pct": -1.62, "nav": 5567.63, "basDt": "20261228" }
  },
  "crypto": {
    "KRW-BTC": { "name": "비트코인", "price": 128500000, "pct": 1.23 }
  },
  "fx": {
    "USD": { "name": "미국 달러", "unit": 1, "krw": 1339.41, "date": "2026-12-28" },
    "JPY": { "name": "일본 엔", "unit": 100, "krw": 823.86, "date": "2026-12-28" }
  }
}
```

- `kr_stocks` · `kr_etfs` · `crypto` 는 **코드/심볼을 키로 하는 객체**입니다 (예: `prices.kr_stocks["005930"].price`).
- `pct` 는 전일 대비 등락률(%), `chg` 는 전일 대비 가격 변화량입니다.
- `nav` 는 ETF에 있을 때만 들어갑니다.

## 안전장치

- 어느 소스가 실패하거나 0건(또는 비정상적으로 적게)이면 **기존 `prices.json`의 해당 섹션을 그대로 유지**합니다.
- 데이터가 이전과 같으면 파일을 다시 쓰지 않습니다(`updated_at` 유지 → 커밋 없음).
- `DATA_GO_KR_API_KEY` 는 GitHub Repository Secret 으로만 보관하며 코드·로그·파일 어디에도 남기지 않습니다.

## 직접 실행

```bash
DATA_GO_KR_API_KEY=... python3 scripts/update_prices.py
```

표준 라이브러리만 사용합니다(Python 3.10+).

## 종목별 최근 뉴스 (`news.json`)

`내자산통합관리` 앱의 **종목 상세 > 최근 뉴스** 섹션이 읽는 헤드라인 목록입니다.
`prices.json` 과는 별도 파일 · 별도 스크립트(`scripts/update_news.py`) · 별도 워크플로우(`update-news.yml`)로 동작합니다.

- 공개 주소 (GitHub Pages): <https://yongun24.github.io/my-asset-prices/news.json>
- 갱신: GitHub Actions, **매일 09:00 · 14:00 · 18:30 KST** (00:00 · 05:00 · 09:30 UTC) + 수동 실행(`workflow_dispatch`)
- 수집: 무료 공개 RSS 10개(구글뉴스 주제·검색 8 + 연합뉴스 경제 + 매일경제 경제)를 순차 요청 — **제목 · 언론사 · 발행일시(KST ISO) · 원문 링크만**(본문 미수집)
- 보관: **최근 7일** 이내 기사만, **종목당 최신순 최대 5건** (지난 파일과 합쳐 롤링, 7일 지난 기사 자동 삭제)
- 안전장치: 수집 성공 피드가 0건이면 기존 `news.json` 을 덮어쓰지 않고 보존, 결과가 이전과 같으면 다시 쓰지 않음(커밋 없음)

```jsonc
{
  "schema": "my-asset-news-v1",
  "updated_at": "2026-12-31T18:35:00+09:00",
  "retention_days": 7,
  "max_per_symbol": 5,
  "stats": { "feeds_ok": 10, "items": 123, "symbols": 54, ... },
  "names": { "삼성전자": "005930", "테슬라": "TSLA", "비트코인": "KRW-BTC", ... },  // 종목명 정확 일치 폴백
  "items": {
    "005930": [ { "title": "...", "source": "연합뉴스", "published_at": "2026-12-31T17:52:00+09:00", "url": "https://..." } ]
  }
}
```

- `items` 키: 국내주식·ETF = 종목코드(6자리), 코인 = `KRW-BTC` 처럼 `KRW-` 심볼, 미국주식 = 영문 티커(`TSLA`·`NVDA`·`AAPL`·`MSFT`·`GOOGL`·`PLTR`·`IONQ`·`TQQQ`·`JOBY`·`INOD`)
- 오매칭 방지: 긴 별칭 우선 · 한글 경계+조사 · 2글자 일반명사 스톱리스트 · 짧은 라틴 이름 제외 · 코인 화이트리스트 · `[부고]`·`[인사]`·`[동정]`·`[알림]`·별세·부친상 등 단신 제외

## 나중에 추가할 것

- **한국수출입은행 환율 키**: 공식 고시환율(매매기준율)로 `fx` 대체.
- **해외 주식 무료 키**(Finnhub / Twelve Data / Alpha Vantage): 주요 미국 주식·ETF 티커 추가.
