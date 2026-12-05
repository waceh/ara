# ARA

소스(Git) · 문서(Markdown/Wiki) · 티켓(Jira)으로 **외부 반출 없이** 조직 전용 LLM + RAG를 구축하는 로컬 애플리케이션.
지식은 로컬의 **SQLite + Markdown**에만 저장하고, 클라우드 LLM·관리형 RAG(Bedrock 등)는 사용하지 않습니다.

요구사항을 받아 **판정(READY / AMBIGUOUS / NEEDS_INFO) → 인계 패키지 → 테스트로 검증된 수정 제안**까지 하는 것이 최종 목표이며,
그 과정에서 쌓인 색인·사내 정책·학습 모델은 `ara serve` 하나로 **OpenAI 호환 API · MCP · 웹 채팅**에 공개되어
CLI 에이전트(aider·opencode 등), IDE, 브라우저에서 같은 사내 지식으로 쓸 수 있습니다 (P5~ 예정, 기획서 §0.6).

- 기획: [`documents/ARA-generalization-plan.md`](documents/ARA-generalization-plan.md)
- 설계(P0): [`documents/ARA-P0-design.md`](documents/ARA-P0-design.md)

## 현재 단계: P5 완료 (… + Jira·Confluence + 로컬 LLM Q&A·판정 설명 + `ara serve` OpenAI 호환 API·MCP)

| 기능 | 상태 |
| :--- | :--- |
| workspace (`~/.ara/workspaces/<id>`), `ara.yaml` 검증 | ✅ |
| Git 소스 (GitHub/GitLab/로컬 경로, bare mirror, 증분 fetch) | ✅ |
| Markdown 폴더 소스, vault(별도 git 저장소) 색인 | ✅ |
| tree-sitter AST 청킹 (Java, Kotlin, Python, TS/TSX, JS, Go, Rust, PHP, Ruby, C, C++, C#, Scala, Swift) + 줄 단위 폴백 | ✅ |
| 복잡도(CCN), DTO·단순 접근자 판별, 같은 저장소 호출 그래프, 저장소 간 HTTP 연결 | ✅ |
| 한국어 형태소(Kiwi) + 식별자 분리 FTS5 검색 | ✅ |
| 불변 스냅샷 + 무결성 검사 4종 + 원자적 교체 + 보존·압축 | ✅ |
| 시크릿 마스킹·시크릿 파일 제외, PII 마스킹(옵션) | ✅ |
| 외부 송신 차단(strict) + 감사 로그 | ✅ |
| 변경 이력: first-parent 커밋, 변경 직전 커밋, co-change, 담당자(커밋·CODEOWNERS) | ✅ P2 |
| 티켓 소스: GitHub 이슈·PR, 오프라인 티켓 내보내기(JSON/JSONL) + 티켓↔커밋 자동 연결 | ✅ P2 |
| 위치 찾기 평가 (`ara eval locate`, 누수 없는 as-of 색인) + SWE-bench 형식 벤치마크 (`ara bench`) | ✅ P2 |
| 학습 순위 모델: 특징 23종, 저장소 단위 교차검증, 기준선보다 나을 때만 승격 (`ara rank`) | ✅ P3 |
| 요구사항 판정: READY / AMBIGUOUS / NEEDS_INFO + 후보 집합 (규칙 ↔ 순위 모델+컨포멀 자동 전환, `ara triage`) | ✅ P3 |
| 한↔영 용어 사전: 내장 개발 용어 팩 + vault 용어집 + PMI 후보(승인제) (`ara lexicon`) | ✅ P3 |
| 한국어 합성 평가 세트 72건 (`benchmarks/swe-ml-ko`) | ✅ P3 |
| Jira (Cloud·Server/DC), Confluence, Git 위키 소스 + 프로젝트 키 → 커밋 자동 연결 | ✅ P4 |
| 로컬 LLM 클라이언트(llm_hosts 밖 거부), `ara ask`(근거 인용·인용 검증), 판정 언어 계층(분해·TOO_BROAD·질문·선택지) | ✅ P5 |
| `ara serve`: ① OpenAI 호환 API + 사내 맥락 자동 주입 ② MCP(stdio·HTTP) 읽기 도구, `ara client setup`(aider·opencode·MCP) | ✅ P5 |
| Vault·웹 채팅·`ara client check` (P6) → 수정 제안 (P7) → … | 예정 |

## 설치

```bash
brew install uv            # 또는 https://docs.astral.sh/uv/
uv sync
uv run ara setup grammars  # tree-sitter 문법 1회 다운로드 (색인 중에는 절대 다운로드하지 않음)
```

## 사용

```bash
uv run ara init acme --name "ACME"
uv run ara source add git git@github.com:acme/order-api.git
uv run ara source add git https://gitlab.acme.io/shop/order-web.git --auth keychain:ara/gitlab
uv run ara source add docs ~/Documents/acme-notes
uv run ara source test
uv run ara sync                      # 증분 (변경된 저장소만 재색인)
uv run ara search "주문 취소 시 환불"   # 근거(파일·라인·심볼) 검색
uv run ara search "refund" --repo github.com/acme/order-api --no-tests --json
uv run ara status
uv run ara audit egress              # 외부 연결 기록

# 티켓·이력 (P2)
uv run ara source add github-issues acme/order-api --auth env:GITHUB_TOKEN
uv run ara source add tickets ~/exports/jira.jsonl --url-template "https://jira.acme.io/browse/{key}"

# Jira·Confluence·위키 (P4) — Cloud는 이메일 + API 토큰, Server/DC는 --server + PAT
uv run ara source add jira https://acme.atlassian.net -p SHOP -p ORD --auth keychain:ara/jira --auth-user me@acme.io
uv run ara source add jira https://jira.acme.io -p SHOP --server --auth env:JIRA_PAT
uv run ara source add confluence https://acme.atlassian.net/wiki -s ORD --auth keychain:ara/jira --auth-user me@acme.io
uv run ara source add wiki https://github.com/acme/order-api.wiki.git
uv run ara history keys              # 커밋에서 티켓 키 패턴 후보 제안 → ara.yaml linking.ticket_key_patterns
uv run ara history stats
uv run ara eval locate               # 티켓 이력으로 위치 찾기 정확도 측정 (Hit@k, Recall@k, MRR, nDCG)

# 외부 벤치마크 (데이터셋 파일은 직접 받아 둔다)
uv run ara bench import swe-multilingual.json --name swe-ml
uv run ara bench run swe-ml --allow-clone --repo gin-gonic/gin

# 학습 순위 모델·판정·용어 사전 (P3)
uv run ara rank features history                 # 내 티켓 이력으로 학습 데이터 (또는 bench:<dataset>)
uv run ara rank compare history                  # 규칙 점수 vs 순위 모델 (교차검증)
uv run ara rank train history                    # 기준선보다 나으면 승격 + 컨포멀 보정
uv run ara triage "쿠폰 적용 후 주문 취소하면 쿠폰이 복원되지 않음"
uv run ara triage @requirement.md --json
uv run ara lexicon expand "응답 헤더 직렬화 오류"   # 질의 확장 확인
uv run ara lexicon build                         # 한국어 티켓 × 수정 파일 → 용어 후보
uv run ara lexicon list && uv run ara lexicon approve 정산 settlement

# 로컬 LLM·창구 (P5) — 예: uv tool install mlx-lm 후 ~/.ara/config.yaml의 llm.model에 MLX 모델 경로·이름
uv run ara llm check                  # 연결·도구 호출 확인
uv run ara llm stop                   # ARA가 자동 기동한 LLM 서버 종료
uv run ara ask "주문 취소하면 쿠폰은 어떻게 돼?" -v
uv run ara triage "쿠폰 최소 결제금액 조건 추가"      # 판정 + 질문·분할안·선택지 (--no-llm: 규칙만)
uv run ara serve                      # http://127.0.0.1:8740/v1 (OpenAI 호환) + /mcp
uv run ara client setup aider         # ~/.ara/workspaces/<id>/clients/aider/aider.sh 로 실행
uv run ara client setup opencode      # 모델 = ara serve, MCP = ara mcp
uv run ara eval agent swe-ml-ko --limit 12   # 실제 모델로 도구 호출 성공률·인용·정답 파일 인용률 측정
```

LightGBM 순위 모델을 함께 비교하려면 `uv sync --extra lgbm` (macOS는 `brew install libomp` 필요). 없으면 내장 선형 모델만 씁니다.

자격증명은 `ara.yaml`에 평문으로 저장하지 않습니다. `keychain:<service>/<account>` 또는 `env:<VAR>` 참조만 허용됩니다.
키체인 등록 예: `python -c "import keyring; keyring.set_password('ara','gitlab','<token>')"`

## 개발

```bash
uv run pytest
```

`ARA_HOME` 환경변수로 데이터 위치를 바꿀 수 있습니다 (기본 `~/.ara`).
