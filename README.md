<div align="center">

# notionfreemcp

**API 토큰 없이, integration 없이. 지금 로그인한 Notion 세션 그대로 AI에게 워크스페이스를 연결하는 MCP 서버**

[![CI](https://github.com/dmae97/notionfreemcp/actions/workflows/ci.yml/badge.svg)](https://github.com/dmae97/notionfreemcp/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio-000000)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

<img src="docs/demo.gif" alt="notionfreemcp 데모: MCP 도구 호출(왼쪽)과 실시간으로 바뀌는 Notion 화면(오른쪽)" width="100%">

<sub>실제 녹화. 왼쪽은 MCP 클라이언트의 도구 호출과 응답, 오른쪽은 같은 시점의 Notion 화면이다. 페이지 읽기 → Markdown으로 페이지 생성 → 본문 추가 → 태그 → 댓글·답글 → 태그로 DB 조회.</sub>

[설치](#설치) · [MCP 클라이언트 연결](#mcp-클라이언트-연결) · [사용 예](#사용-예) · [도구 목록](#도구-목록) · [문제 해결](#문제-해결)

</div>

---

## 무엇이 다른가

공식 Notion MCP와 Notion API는 integration을 만들고 페이지마다 "연결"을 눌러 공유해야 보인다. notionfreemcp는 그 과정이 없다.

chrome-devtools MCP처럼 Chrome DevTools Protocol(CDP)로 로그인된 `notion.so` 탭에 붙어서, Notion 웹앱이 스스로 쓰는 `/api/v3` 요청을 그 탭 안에서 실행한다. 그래서 **브라우저에서 내가 볼 수 있는 페이지는 AI도 전부 본다.**

| | 공식 API / 공식 MCP | notionfreemcp |
|---|---|---|
| 인증 | integration 토큰 또는 OAuth | 브라우저 로그인 세션 |
| 볼 수 있는 범위 | integration에 공유한 페이지만 | 내 계정이 볼 수 있는 전부 |
| 검색 | 제목만 | 제목 + 본문 (Quick Find와 같음) |
| 설정 | integration 생성, 페이지마다 공유 | Chrome 하나 띄우기 |

할 수 있는 것: 워크스페이스 탐색, 본문 검색, 페이지 읽기(Markdown), 페이지·DB 행 생성, 본문 추가, 속성 변경, 태그 추가/제거, 댓글과 답글, 휴지통 이동.

```
AI 클라이언트 ──stdio──> notionfreemcp ──CDP(9222)──> Chrome의 notion.so 탭 ──fetch──> notion.so/api/v3
                                                     (내 쿠키로 요청)
```

---

## 설치

### 요구 사항

- Python 3.10+ 그리고 [uv](https://docs.astral.sh/uv/) (권장) 또는 pip
- Google Chrome (또는 Chromium, Edge 같은 Chromium 계열 브라우저)
- Notion 계정

### 1단계: 디버깅 포트를 연 Chrome 띄우기

**전용 프로필로 띄운다.** Chrome 136부터 보안상 기본 프로필에서는 `--remote-debugging-port`가 무시되므로 `--user-data-dir`로 따로 폴더를 지정해야 한다. 이 프로필에 Notion 로그인이 저장되어 다음부터는 다시 로그인할 필요가 없다.

<details open>
<summary><b>macOS</b></summary>

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.notionfreemcp-chrome" \
  https://www.notion.so
```
</details>

<details>
<summary><b>Windows (PowerShell)</b></summary>

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-port=9222 `
  --user-data-dir="$env:USERPROFILE\.notionfreemcp-chrome" `
  https://www.notion.so
```
</details>

<details>
<summary><b>Linux</b></summary>

```bash
google-chrome \
  --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.notionfreemcp-chrome" \
  https://www.notion.so
```
</details>

열린 창에서 Notion에 **한 번 로그인**한다. 그다음 연결을 확인한다.

```bash
curl -s http://127.0.0.1:9222/json/version
# {"Browser": "Chrome/...", "webSocketDebuggerUrl": "ws://..."} 가 나오면 성공
```

> **WSL에서 Windows Chrome을 쓸 때**: WSL에서 Windows의 127.0.0.1:9222가 바로 보이지 않으면 `.wslconfig`에 `networkingMode=mirrored`를 켜거나, `NOTION_CDP_URL=http://<윈도우 호스트 IP>:9222`를 지정한다.

### 2단계: 서버 설치

**설치 없이 바로 실행 (권장)**

```bash
uvx --from git+https://github.com/dmae97/notionfreemcp notionfreemcp
```

**전역 도구로 설치**

```bash
uv tool install git+https://github.com/dmae97/notionfreemcp
notionfreemcp   # 대기 상태가 되면 정상. Ctrl+C로 종료
```

**소스에서 설치 (개발용)**

```bash
git clone https://github.com/dmae97/notionfreemcp
cd notionfreemcp
uv venv && uv pip install -e '.[dev]'
.venv/bin/notionfreemcp
```

<details>
<summary>uv 없이 pip로</summary>

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install git+https://github.com/dmae97/notionfreemcp
```
</details>

---

## MCP 클라이언트 연결

모든 클라이언트에서 설정은 같다. 실행 명령 하나, 필요하면 환경변수 하나.

<details open>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add notion -- uvx --from git+https://github.com/dmae97/notionfreemcp notionfreemcp
```
</details>

<details>
<summary><b>Claude Desktop</b> (<code>claude_desktop_config.json</code>)</summary>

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

설정 파일 위치: macOS `~/Library/Application Support/Claude/claude_desktop_config.json`, Windows `%APPDATA%\Claude\claude_desktop_config.json`
</details>

<details>
<summary><b>Cursor</b> (<code>~/.cursor/mcp.json</code>)</summary>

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
</details>

<details>
<summary><b>VS Code</b> (<code>.vscode/mcp.json</code>)</summary>

```json
{
  "servers": {
    "notion": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/dmae97/notionfreemcp", "notionfreemcp"]
    }
  }
}
```
</details>

<details>
<summary><b>Codex CLI</b> (<code>~/.codex/config.toml</code>)</summary>

```toml
[mcp_servers.notion]
command = "uvx"
args = ["--from", "git+https://github.com/dmae97/notionfreemcp", "notionfreemcp"]
```
</details>

### 환경변수

| 변수 | 기본값 | 설명 |
|---|---|---|
| `NOTION_CDP_URL` | `http://127.0.0.1:9222` | Chrome DevTools 주소. 포트나 호스트가 다르면 지정 |

예: `"env": { "NOTION_CDP_URL": "http://127.0.0.1:9333" }`

열린 `notion.so` 탭이 있으면 그 탭을 쓰고, 없으면 서버가 새 탭을 연다.

---

## 사용 예

AI에게 평소 말투로 시키면 된다. 아래는 실제로 호출되는 도구 흐름이다.

**워크스페이스 둘러보기**

> "내 노션에 어떤 워크스페이스가 있어? 최근에 고친 페이지 10개 보여줘"

`notion_workspaces` → `notion_search(query="", sort="lastEdited", limit=10)`

**원하는 내용 찾아서 읽기**

> "회의록 중에 '출시 일정' 얘기 나온 페이지 찾아서 요약해줘"

`notion_search(query="출시 일정")` → 결과마다 본문 스니펫과 위치 확인 → `notion_read_page(page_id)`

**하위 페이지와 DB 타고 들어가기**

`notion_read_page`는 하위 항목을 이렇게 보여준다. 이 id를 다시 넘기면 된다.

```
[page] 2026 로드맵 (id: 3a1f...)
[database] (id: 9c2e...)
```

**DB 조회**

> "할 일 DB에서 태그가 AI인 것만"

`notion_get_database(database_id)` → `notion_query_database(database_id, where={"Tags": "AI"})`

**페이지 쓰기**

> "프로젝트 페이지 아래 '주간 회고' 페이지 만들고 체크리스트 넣어줘"

```python
notion_create_page(
    parent_id="https://www.notion.so/Project-3a1f...",  # URL 그대로 넣어도 된다
    title="주간 회고",
    markdown="""## 잘한 것
- 배포 자동화
## 다음 주
- [ ] 문서 정리
- [x] 버그 수정""",
)
```

**DB 행 만들기와 태그**

```python
notion_create_page(parent_id=DB_ID, title="논문 리뷰", properties={"Tags": ["AI", "연구"]})
notion_tag(page_id=ROW_ID, property="Tags", add=["완료"], remove=["진행중"])
```

DB 스키마에 없는 태그 이름은 자동으로 옵션에 추가된다.

**댓글과 답글**

```python
notion_comment(page_id=PAGE_ID, text="이 부분 수치 확인 부탁")  # 새 스레드 → discussion_id 반환
notion_comment(discussion_id=DISC_ID, text="확인했습니다")  # 답글
notion_list_comments(page_id=PAGE_ID)
```

---

## 도구 목록

| 도구 | 종류 | 하는 일 |
|---|---|---|
| `notion_workspaces` | 읽기 | 접근 가능한 워크스페이스와 id |
| `notion_search` | 읽기 | 제목 + 본문 검색. 결과에 스니펫과 소속 페이지. 빈 query면 최근 수정 순 |
| `notion_read_page` | 읽기 | 제목, DB 행 속성, 본문 Markdown, 댓글. `depth`, `max_blocks`로 범위 조절 |
| `notion_get_database` | 읽기 | DB 스키마, 속성 타입, 태그·선택 옵션 |
| `notion_query_database` | 읽기 | DB 행 목록. `search` 텍스트, `where` 속성 필터 |
| `notion_list_comments` | 읽기 | 댓글 스레드(discussion_id, 해결 여부, 메시지) |
| `notion_create_page` | 쓰기 | 하위 페이지 또는 DB 행 생성. Markdown 본문, 행 속성 |
| `notion_append` | 쓰기 | 페이지 끝에 Markdown 추가 |
| `notion_comment` | 쓰기 | 페이지에 댓글, 또는 스레드에 답글 |
| `notion_update_page` | 수정 | 제목 변경, DB 행 속성 설정 |
| `notion_tag` | 수정 | multi_select 태그 추가/제거, select/status 값 설정 |
| `notion_trash_page` | 수정 | 휴지통으로 이동(Notion에서 30일 동안 복구 가능) |

모든 id 인자는 32자 id, 하이픈 UUID, Notion URL을 모두 받는다.

### 지원하는 Markdown

| 쓰기 | Notion 블록 |
|---|---|
| `# ` `## ` `### ` | 제목 1·2·3 |
| `- ` `* ` | 글머리 목록 |
| `1. ` | 번호 목록 |
| `- [ ]` `- [x]` | 할 일 |
| `> ` | 인용 |
| ```` ```lang ```` | 코드 블록 |
| `---` | 구분선 |
| 그 외 줄 | 텍스트 |

인라인 서식은 본문, 목록, 할 일, 인용, 댓글 어디에서나 Notion 서식으로 들어가고, 읽을 때 같은 Markdown으로 돌아온다.

| 쓰기 | Notion 서식 |
|---|---|
| `**굵게**` | 굵게 |
| `*기울임*` `_기울임_` | 기울임 |
| `***둘 다***`, `**굵게 *안쪽 기울임***` | 겹친 서식 |
| `~~취소~~` | 취소선 |
| `` `코드` `` | 인라인 코드 |
| `[텍스트](https://...)` | 링크 |
| `\*별표\*` | 서식 없이 별표 그대로 |

`snake_case`나 `2 * 3 * 4`처럼 단어 안의 밑줄, 공백으로 둘러싼 별표는 서식으로 바뀌지 않는다.

읽기에서는 페이지·사용자 멘션과 날짜가 `[page:id]`, `@user-id` 형태로 보인다.

---

## 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `Chrome DevTools not reachable at http://127.0.0.1:9222` | 디버깅 포트를 연 Chrome이 꺼져 있다. 1단계 명령으로 다시 띄운다. `--user-data-dir`를 빠뜨리면 Chrome 136+에서 포트가 열리지 않는다 |
| `Notion session is logged out` | 그 Chrome 창에서 notion.so에 다시 로그인한다 |
| `not found, deleted, or not visible to your account` | id가 틀렸거나, 휴지통에 있거나, 내 계정에 권한이 없다 |
| 검색 결과가 비어 있음 | `workspace_id`를 지정해 보거나 `notion_workspaces`로 워크스페이스를 확인한다 |
| `/api/v3/... -> 400` | Notion 웹앱 내부 API가 바뀌었을 수 있다. 이슈로 알려주면 고친다 |

---

## 보안과 주의

- **디버깅 포트는 열쇠다.** 9222 포트에 접근할 수 있는 프로그램은 그 Chrome의 로그인 세션을 쓸 수 있다. 신뢰하는 내 기기에서만 띄우고, 포트를 외부에 노출하지 않는다(기본은 127.0.0.1에만 열린다).
- 전용 `--user-data-dir` 프로필을 쓰면 평소 브라우저의 다른 로그인과 분리된다.
- 서버는 쿠키나 비밀번호를 읽거나 저장하지 않는다. 모든 요청은 브라우저 탭 안의 `fetch`로 실행된다.
- Notion의 **비공식 내부 API**를 쓴다. Notion 웹앱이 업데이트되면 동작이 바뀔 수 있고, Notion 이용약관에 맞게 본인 계정으로만 쓴다.
- 쓰기 도구는 실제 워크스페이스를 바꾼다. 처음에는 테스트 페이지에서 써 보길 권한다.

## 한계

- 인라인 서식은 굵게·기울임·취소선·코드·링크만 지원한다. 글자 색, 밑줄, 멘션을 새로 쓰는 기능은 없다.
- `notion_query_database`는 DB의 첫 번째 뷰 결과를 받아 `where`로 걸러낸다. 뷰에 필터가 걸려 있으면 그 결과만 보인다.
- 휴지통 비우기(영구 삭제)는 일부러 넣지 않았다.

---

## 개발

```bash
git clone https://github.com/dmae97/notionfreemcp && cd notionfreemcp
uv venv && uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python -m pytest -q      # 가짜 /api/v3로 도는 단위 테스트, 브라우저 불필요
```

push와 PR마다 GitHub Actions가 Python 3.10, 3.13에서 같은 세 명령을 돌린다([`ci.yml`](.github/workflows/ci.yml)).

구조:

```
notionfreemcp/
├─ cdp.py      CDP로 notion.so 탭에 붙어 /api/v3 fetch 실행, 재연결, 재시도
├─ md.py       Notion 내부 블록 <-> Markdown, 속성 값 변환 (순수 함수)
└─ server.py   레코드 읽기(get)·트랜잭션 쓰기(save) 위에 MCP 도구 12개
docs/demo.gif  README 데모. 실제 MCP stdio 호출과 CDP 스크린샷으로 녹화
```

## 라이선스

[MIT](LICENSE)
