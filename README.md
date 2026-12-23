<div align="center">

# notionfreemcp

**API 토큰 없이 로그인된 Notion 세션 그대로 AI와 CLI에 워크스페이스를 연결하는 MCP 서버**

[![CI](https://github.com/dmae97/notionfreemcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dmae97/notionfreemcp/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio-000000)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

<img src="docs/demo.gif" alt="notionfreemcp 데모. 왼쪽은 MCP 도구 호출, 오른쪽은 실시간으로 바뀌는 Notion 화면이다." width="100%">

<sub>실제 녹화. 왼쪽은 MCP 클라이언트의 도구 호출과 응답, 오른쪽은 같은 시점의 Notion 화면이다.</sub>

[설치](#설치) · [MCP 클라이언트 연결](#mcp-클라이언트-연결) · [도구 목록](#도구-목록) · [자동 일지 CLI](#자동-일지-cli와-git-훅) · [문제 해결](#문제-해결)

</div>

---

## 무엇이 다른가

공식 Notion API는 integration을 만들고 페이지마다 공유를 눌러야 한다. notionfreemcp는 Chrome DevTools Protocol(CDP)로 로그인된 `app.notion.com` 또는 `www.notion.so` 탭에 붙어 Notion 웹앱의 `/api/v3` 요청을 실행한다.

| 항목 | 공식 API / 공식 MCP | notionfreemcp |
|---|---|---|
| 인증 | integration 토큰 또는 OAuth | 브라우저 로그인 세션 |
| 접근 범위 | 공유된 페이지만 | 계정이 볼 수 있는 전체 |
| 검색 | 제목 위주 | 제목과 본문, BM25F + RRF 재정렬 |
| 설정 | integration 생성 및 공유 | 디버깅 포트 Chrome 실행 |

```
AI 클라이언트 ──stdio──> notionfreemcp ──CDP(9222)──> Chrome Notion 탭 ──fetch──> /api/v3
```

---

## 설치

### 요구 사항

- Python 3.10 이상, [uv](https://docs.astral.sh/uv/) 또는 pip
- Google Chrome, Chromium, Edge 등 Chromium 계열 브라우저
- Notion 계정

### 1단계. 디버깅 포트를 연 Chrome 실행

Chrome 136부터 기본 프로필에서는 `--remote-debugging-port`가 무시된다. 전용 `--user-data-dir` 폴더를 지정해 한 번 로그인하면 세션이 유지된다.

**Linux (헤드리스 포함)**

```bash
google-chrome \
  --headless=new \
  --remote-debugging-port=9222 \
  --remote-debugging-address=127.0.0.1 \
  --user-data-dir="$HOME/.notionfreemcp-chrome" \
  https://app.notion.com
```

**macOS**

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.notionfreemcp-chrome" \
  https://app.notion.com
```

**Windows (PowerShell)**

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-port=9222 `
  --user-data-dir="$env:USERPROFILE\.notionfreemcp-chrome" `
  https://app.notion.com
```

### 2단계. 서버 설치

**설치 없이 바로 실행**

```bash
uvx --from git+https://github.com/dmae97/notionfreemcp notionfreemcp
```

**전역 도구로 설치**

```bash
uv tool install git+https://github.com/dmae97/notionfreemcp
notionfreemcp doctor
```

**소스에서 설치 (개발용)**

```bash
git clone https://github.com/dmae97/notionfreemcp
cd notionfreemcp
uv venv && uv pip install -e '.[dev]'
.venv/bin/notionfreemcp doctor
```

---

## MCP 클라이언트 연결

인자 없이 실행하면 stdio MCP 서버로 동작한다.

```bash
claude mcp add notion -- uvx --from git+https://github.com/dmae97/notionfreemcp notionfreemcp
```

```json
{
  "mcpServers": {
    "notion": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/dmae97/notionfreemcp", "notionfreemcp"]
    }
  }
}
```

### 환경변수

| 변수 | 기본값 | 설명 |
|---|---|---|
| `NOTION_CDP_URL` | `http://127.0.0.1:9222` | Chrome DevTools 주소 |
| `NOTION_AUTO_HEADLESS` | `0` | `1`이면 로컬 CDP 미연결 시 헤드리스 Chrome 자동 실행 |
| `NOTION_CHROME_USER_DATA_DIR` | `~/.notionfreemcp-chrome` | 헤드리스 자동 실행 프로필 경로 |
| `NOTION_CHROME_BIN` | 자동 탐색 | Chrome 실행 파일 경로 |
| `NOTION_CHROME_LAUNCHER` | `auto` | `auto`, `native`, `wsl-windows` 중 선택 |
| `NOTION_TAB_READY_TIMEOUT` | `15` | 새 탭 준비 및 헤드리스 기동 대기 초 |
| `NOTION_CACHE_TTL` | `15` | 워크스페이스·컬렉션·뷰 메타데이터 캐시 초 (`0`이면 비활성) |

Notion 마케팅 페이지(`www.notion.com`)로 리다이렉트되거나 `/api/v3`가 HTML 404를 반환하면 `app.notion.com`과 `www.notion.so` 사이에서 자동으로 전환한다. 429 및 5xx 응답은 `Retry-After` 헤더 또는 지터가 적용된 백오프로 최대 3회 재시도한다.

---

## 도구 목록

MCP 도구는 총 16개다. 리소스 2개(`skill://notionfreemcp/anti-ai-slop`, `skill://notionfreemcp/anti-ai-slop/rules.json`)와 프롬프트 1개(`notion_antislop_report`)를 함께 제공한다. 모든 id 인자는 32자 id, 하이픈 UUID, Notion URL을 받는다.

| 도구 | 종류 | 하는 일 |
|---|---|---|
| `notion_workspaces` | 읽기 | 접근 가능한 워크스페이스 목록과 id |
| `notion_search` | 읽기 | 제목·본문 검색. 관련도 정렬 시 한국어/CJK 바이그램 포함 BM25F + RRF 재정렬 및 중복 제거 |
| `notion_read_page` | 읽기 | 제목, DB 행 속성, 본문 Markdown(표 포함), 댓글 |
| `notion_get_database` | 읽기 | DB 스키마, 속성 타입, 옵션, 뷰 목록(id·이름·타입) |
| `notion_query_database` | 읽기 | 뷰 지정(`view="all"` 또는 이름/id), `where` 연산자 필터(`contains`, `in`, `neq`, `gte`, `lte`, `gt`, `lt`, `is_empty`), 정렬 |
| `notion_list_comments` | 읽기 | 댓글 스레드 조회 |
| `notion_antislop_skill` | 읽기 | 내장 anti-AI-slop 스킬 문서(`markdown`), 메타데이터(`json`), 규칙 카탈로그(`rules`) 반환 |
| `notion_check_antislop` | 읽기 | 한국어·영어 텍스트 anti-AI-slop 5항목 점수(0-50, 등급 A-D) 산출, 자동 정리, 4축 보존 검사 |
| `notion_create_page` | 쓰기 | 하위 페이지 또는 DB 행 생성. 중첩 목록·표·콜아웃·수식 지원, 선택적 `antislop_mode` 적용 |
| `notion_append` | 쓰기 | 페이지 끝에 Markdown 블록 트리 추가 |
| `notion_write_journal` | 쓰기 | Git 당일 작업 보고서와 메모, 사용자 보고서를 내장 anti-AI-slop 스킬로 검증해 idempotent 업서트 |
| `notion_comment` | 쓰기 | 댓글 생성 및 스레드 답글 |
| `notion_update_page` | 수정 | 제목 변경, DB 행 속성 수정 (`person`에 `"me"` 지원) |
| `notion_tag` | 수정 | `multi_select` 태그 추가/제거, `select`/`status` 설정 |
| `notion_sync_page` | 수정 | 블록 트리 LCS diff로 최소 변경만 반영. 하위 페이지·인라인 DB를 보호하며 선택적 `antislop_mode` 지원 |
| `notion_trash_page` | 수정 | 휴지통으로 이동 (30일 복구 가능) |

### 내장 anti-AI-slop 스킬

`notionfreemcp`는 한국어와 영어 보고서 작성 규칙을 `notionfreemcp/skills/anti_ai_slop/SKILL.md`로 내장한다. `notion_write_journal`, `notionfreemcp journal`, `notion_create_page(..., antislop_mode="clean"|"enforce")`, `notion_sync_page(..., antislop_mode="clean"|"enforce")`가 같은 규칙 엔진을 공유한다.

- 심각도 체계는 S1(고위험 차단), S2(중간 감점), S3(권고 정보, 감점 0점)다.
- 한국어 규칙은 이중 피동, 번역투, 연결어미 쉼표, 조사 앞 공백, 대칭 대구, 보고서 상투구, 분열문, 생성형 은유, 공백 가운뎃점 나열(`성능·품질` 같은 복합어는 유지), 의견 종결 밀도, 문두 접속사 비율, 종결어미 혼용 경고를 포함한다.
- 영어 규칙은 AI 어휘, 도입 군더더기, 분사 꼬리, 과장 평가, 안내 문구, 일반론 결말, 모호한 출처, 제목 대문자화, 이중 하이픈 대시를 포함한다.
- 등급은 `A`(45점 이상, high 0), `B`(40점 이상, high 0), `C`(35점 이상, high 0), `D`(35점 미만 또는 high 1건 이상)다.
- 4축 보존 검사는 사실 토큰(인라인 코드, URL, 본문 숫자), 본문 변경률 상한(200자 이상에서 30% 경고, 50% 차단), 당위·추측 표지 유지, 역주입 차단을 확인한다.

### 지원하는 Markdown과 속성

블록은 제목(`#`~`###`), 중첩 글머리·번호·할 일 목록, 인용(`>`), GitHub 스타일 콜아웃(`> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`), 코드 블록(```` ``` ```` / `~~~`), GFM 표(`| a | b |`), 수식(`$$ ... $$`), 구분선(`---`)을 지원한다.

인라인 서식은 `**굵게**`, `*기울임*`, `_기울임_`, `~~취소~~`, `` `코드` ``, `[링크](https://...)`, 중첩 서식, 백슬래시 이스케이프를 지원한다.

DB 속성은 `title`, `text`, `number`(bool·NaN·Inf 거부), `checkbox`, `select`, `multi_select`, `status`, `date`(단일 날짜·범위·일시 ISO 검증), `url`, `person`, `relation`을 인코딩하고 디코딩한다. `formula`, `created_time`, `created_by`, `last_edited_time`, `last_edited_by`, `rollup`은 읽기 전용으로 보호한다.

---

## 자동 일지 CLI와 Git 훅

`notionfreemcp` CLI는 MCP 서버 외에 연결 점검, anti-AI-slop 검사, Git 푸시 연동 자동 일지 발행을 제공한다.

```bash
# 연결 점검 (헤드리스 자동 기동)
notionfreemcp doctor --headless

# 문서 anti-AI-slop 검사 (0-50점, 등급 A-D, 4축 보존 검사)
notionfreemcp antislop --file README.md --min-score 40

# 내장 anti-AI-slop 스킬 확인과 외부 폴더 내보내기
notionfreemcp skill info --json
notionfreemcp skill rules --lang ko
notionfreemcp skill show
notionfreemcp skill export --out ./skills/anti-ai-slop

# 당일 Git 작업 보고서 미리보기 (메모 또는 사용자 보고서 파일 포함 가능)
notionfreemcp journal --dry-run --json
notionfreemcp journal --notes "추가 검증 메모" --dry-run
notionfreemcp journal --report-file ./report.md --dry-run

# 로컬 .git/config + .git/hooks/pre-push에 자동 보고 훅 설치 (Git에 추적되지 않음)
notionfreemcp hook install \
  --event pre-push \
  --target <notion-page-or-db-id> \
  --headless \
  --source GitHub \
  --role 개발 \
  --min-score 40 \
  --fail-open

notionfreemcp hook status
notionfreemcp hook uninstall --purge-config
```

대상 id가 일반 페이지이고 내부에 인라인 DB가 하나 있으면 해당 DB를 자동으로 찾는다. 같은 날짜·같은 저장소·같은 출처 행이 있으면 `notion_update_page`와 `notion_sync_page`로 기존 행을 갱신하므로 중복 행이 생기지 않는다. 훅 실행을 한 번 건너뛰려면 `NOTION_JOURNAL_SKIP=1 git push`를 사용한다.

타깃 id, 프로필 경로, 작성자 설정은 모두 `.git/config`의 `notionfreemcp.*` 로컬 섹션에만 저장한다. 공개 저장소에 개인 정보나 Notion id를 커밋하지 않아도 된다.

---

## 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `Chrome DevTools not reachable` | 디버깅 포트 Chrome이 꺼져 있다. `--headless=new`와 `--user-data-dir`로 실행하거나 `NOTION_AUTO_HEADLESS=1`을 사용한다 |
| `Notion session redirected away from the app` | Chrome 프로필에서 `app.notion.com`에 다시 로그인한다 |
| `not found, deleted, or not visible` | id가 틀렸거나 권한이 없다 |
| `Anti-AI-slop gate failed` | 보고서 문장에 금지어, 과장 부사, 엠대시, 근거 없는 표현이 섞여 있다. `notionfreemcp antislop --clean`으로 확인한다 |

---

## 보안과 주의

- 디버깅 포트 `9222`는 loopback(`127.0.0.1`)에만 열고 외부에 노출하지 않는다.
- 헤드리스 자동 실행은 loopback 주소가 아니면 거부한다.
- 서버는 쿠키나 비밀번호를 파일에 저장하지 않고 탭 내부 `fetch`로만 요청한다.
- Notion 비공식 `/api/v3` API를 사용하므로 본인 계정 범위에서만 사용한다.

---

## 개발

```bash
uv venv && uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python -m pytest -v
.venv/bin/notionfreemcp antislop --file README.md --min-score 40
.venv/bin/notionfreemcp antislop --file notionfreemcp/skills/anti_ai_slop/SKILL.md --min-score 40
```

구조:

```
notionfreemcp/
├─ __init__.py          패키지 버전 (0.3.0)
├─ cdp.py               app.notion.com 우선 탐색, 헤드리스 자동 기동, Retry-After 백오프, 404 호스트 전환
├─ md.py                BlockSpec 트리 Markdown, 중첩 목록·표·콜아웃·수식, 전체 속성 코덱
├─ diff.py              블록 트리 LCS diff, 최소 트랜잭션 패치, 하위 페이지 보호, 청크 분할
├─ search.py            한국어/CJK 바이그램 포함 BM25F + RRF 검색 재정렬 및 중복 제거
├─ antislop.py          선언적 한국어·영어 anti-AI-slop 규칙 엔진, 등급 A-D, 4축 보존 검사
├─ skills/
│  ├─ __init__.py       내장 스킬 로더, 메타데이터, 내보내기, 보고서 프롬프트 빌더
│  └─ anti_ai_slop/
│     └─ SKILL.md       보고서 내장용 한국어·영어 anti-AI-slop 스킬 문서
├─ server.py            메타데이터 캐시, MCP 도구 16개, 리소스 2개, 프롬프트 1개
├─ journal.py           Git 활동 수집, 스킬 감사 줄 포함 보고서 생성, idempotent 업서트
└─ cli.py               MCP stdio 서버, doctor, antislop, skill, journal, hook 관리 CLI
tests/
├─ test_cdp.py          CDP 호스트 판별, 헤드리스 가드, 404 전환, Retry-After 테스트
├─ test_core.py         Markdown 트리, 표, 속성 코덱, 서버 도구와 antislop_mode 테스트
├─ test_diff.py         LCS diff, idempotency, 보호 블록, 청크 분할 테스트
├─ test_search.py       토크나이저, BM25F+RRF 순위, 중복 제거 테스트
├─ test_antislop.py     한국어·영어 S1/S2/S3 규칙, 등급, 4축 보존 검사 테스트
├─ test_skill.py        내장 SKILL.md dogfood, 리소스·프롬프트·도구, skill CLI 테스트
└─ test_journal.py      Git 수집, 보고서 감사 줄, 메모/커스텀 보고서, 업서트, 훅 테스트
docs/demo.gif           실제 MCP 호출과 화면 녹화 데모
```

## 라이선스

[MIT](LICENSE)
