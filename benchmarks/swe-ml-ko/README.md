# swe-ml-ko — 한국어 합성 요구사항 72건

SWE-bench Multilingual의 8개 저장소 72건(gin, axios, gson, bat, jq, preact, carbon, jekyll)의 문제 설명을
**한국 개발 조직의 Jira 티켓 문체로 옮긴 합성 세트**다. 한↔영 용어 사전과 학습 순위 모델이 한국어 요구사항에서
어떻게 동작하는지 측정하는 데 쓴다.

| 항목 | 내용 |
| :--- | :--- |
| 원본 | SWE-bench Multilingual (MIT). 문제 설명의 원문은 각 GitHub 저장소의 이슈 |
| 작성 | 2026-12-05, Claude(Anthropic)가 번역·재작성. 사람 검수 없음 |
| 형식 | `overlay.md` — `### <instance_id>` 섹션마다 한국어 본문. `[[CODE:n]]`은 원문의 n번째 코드 블록 자리 |
| 원칙 | 산문만 번역하고 코드·로그·스택 트레이스는 원문 그대로(`[[CODE:n]]`로 재삽입, 본문에서 참조하지 않은 블록은 끝에 덧붙임). 식별자는 원문처럼 영어 유지. 이슈 템플릿 문구(환경 표, 체크박스 등)는 생략. **정답 패치는 보지 않고** 작성 |

## 사용
```bash
ara bench import <SWE-bench_Multilingual rows> --name swe-ml
ara bench overlay swe-ml benchmarks/swe-ml-ko/overlay.md --name swe-ml-ko
ara rank features bench:swe-ml-ko --name ko --lexicon packs
ara rank compare <영어 학습 데이터셋> --test ko
```

## 한계 (결과 해석 시 주의)
- **번역이 원문보다 깔끔하다.** 이슈 템플릿 잡음을 뺐기 때문에 규칙 점수 기준선이 영어 원문보다 높게 나온다.
  영어 대비 절대 수치 비교가 아니라 **같은 한국어 본문에서 설정(용어 사전 유무 등)끼리 비교**하는 데 쓴다.
- **작성자 편향.** 내장 용어 사전(`ko-dev`)은 이 세트를 읽기 전에 일반 개발 용어로 작성했지만, 번역도 같은 작성자(모델)가 했다.
  번역에 쓰인 용어 선택이 사전과 겹칠 가능성이 있다. 실제 조직 티켓으로 재측정이 필요하다.
- **식별자가 남아 있다.** 실제 기획·QA 티켓은 코드 식별자 없이 한국어만 쓰는 경우가 많다. 이 경우를 보려고 평가에서는
  코드 블록 제거(`n`)와 한글만 남긴(`p`) 변형도 함께 측정했다(기획서 §10.3).
