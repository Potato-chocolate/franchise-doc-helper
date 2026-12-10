# 본사 가맹관리 문서 도우미 (franchise-doc-helper)

가맹점 상황을 적으면 **AutoRAG Agent**가 표준가맹계약서·가맹사업법 조항을 찾고, **Qwen**이 조·항 번호와 원문을 인용한 공문 초안을 써 주는 프랜차이즈 본사용 문서 도우미입니다. (Build with Qwen: AutoRAG Hackathon 2026 자유 아이디어 트랙)

> AI 초안입니다. 발송 전 담당자·법무 검토가 필요합니다.

## 해결할 문제

- 프랜차이즈 본사의 가맹관리 담당자는 로열티 연체, 지정 외 식자재 사용, 계약 종료 후 간판 미철거 같은 위반이 생길 때마다 시정요구·경고·해지 통보 공문을 씁니다. 매번 가맹계약서를 뒤져 해당 조항을 찾고 손으로 옮겨 적습니다.
- 조 번호를 잘못 적거나 원문과 다르게 옮기면 공문의 근거가 약해지고 분쟁 때 불리합니다. 같은 일을 반복하느라 시간도 많이 듭니다.
- 해지는 절차가 법으로 정해져 있습니다. 가맹사업법 제14조 ①은 2개월 이상의 유예기간을 두고 위반 사실을 구체적으로 밝혀 **서면으로 2회 이상 통지**하도록 하고, ②는 이 절차를 거치지 않은 해지는 **효력이 없다**고 정합니다. 독촉 한 번 뒤 바로 해지 통보를 보내면 해지가 무효가 될 수 있습니다.
- 점주 문의 답변, 전 가맹점 정책 안내문도 같은 계약서 근거가 필요한 일입니다.

## 데모 시나리오

가상의 본사 "○○푸드 주식회사"와 가맹점 "△△점"으로 시연합니다. (평가 세트 E39 문항을 바탕으로 함)

1. **입력**: 업종 "외식업", 문서 종류 "해지 통보". 상황 "△△점이 로열티를 8월·9월·10월 석 달 연속 연체했다. 11월 5일 2주 안에 납부하라는 독촉 공문을 한 번 보냈지만 아직 미납이다. 이번 주에 바로 해지하려 한다." 이전 서면 시정요구 1회, 최초 통지일 11월 5일.
2. **해지 절차 점검**: 가맹사업법 제14조 ①의 요건(서면 2회 이상 통지, 2개월 이상 유예기간)을 채우지 못했다는 경고와 함께 "지금은 2차 시정요구를 보내야 한다"는 안내가 뜹니다.
3. **2차 시정요구 초안**: 해지 통보 대신, 계약서 제42조(계약의 해지)와 가맹사업법 제14조를 근거로 인용한 2차 시정요구를 씁니다.
4. **인용 검증**: 초안의 조 번호와 「」 안 인용문이 검색된 원문에 실제로 있는지 표시합니다.
5. **내용증명**: 같은 초안을 내용증명 틀(발신인·수신인·작성일·서명란)에 넣어 .txt로 내려받습니다.

## 주요 기능

| 기능 | 내용 |
|---|---|
| 문서 5종 | 시정요구 / 경고 / 해지 통보 / 점주 문의 답변 / 정책 안내문. 종류마다 바뀌는 것은 Qwen 지시문과 검색 범위(`scope`)뿐이고 엔진은 같습니다 |
| 업종 선택 | 외식업 / 도소매업 / 교육서비스업 / 편의점. 고른 업종의 표준가맹계약서를 검색하고(`scope`), 문서 종류에 따라 가맹사업법·시행령도 함께 검색합니다 |
| 두 단계 작성 | ① **빠른 초안**: AutoRAG Lite 검색 → Qwen 초안. ② **에이전트 검토**: AutoRAG 에이전트 루프가 근거 조항을 다시 검토합니다(약 2분, 사전 실측 132초) |
| 인용 검증 | LLM 없이 코드로 검사합니다(`verify.check_citations`). 초안의 "제N조"가 근거 조항에 있는지, 인용문이 원문에 글자 그대로 있는지 |
| 해지 절차 점검 | 해지 통보를 고르면 이전 서면 시정요구 횟수·최초 통지일을 받아 가맹사업법 제14조 ① 요건을 점검합니다(`verify.check_termination`) |
| 내용증명 .txt | 초안을 내용증명 텍스트 틀로 감싸 내려받습니다(`letter.as_certified`) |
| 로그 영역 2개 | AutoRAG Agent 로그(실제 실행 명령·진행 단계·찾은 조항)와 Qwen 로그(모델명·토큰·소요 시간). 키는 표시하지 않습니다 |

표준계약서의 빈칸 `( )`은 숫자를 지어내지 않고 "[귀사 계약서 기준 기재]"로 남깁니다.

## 구성도

```mermaid
flowchart TD
    U["담당자 입력<br/>상황 · 업종 · 문서 종류"] --> APP["Streamlit 화면<br/>app.py"]
    APP -->|"① 빠른 초안"| S["rag.search()"]
    S --> L["AutoRAG lite retrieve<br/>하이브리드 색인"]
    APP -->|"② 에이전트 검토"| AR["rag.agent_review()"]
    AR --> AG["autorag search 에이전트 루프<br/>qwen4-max + qwen3.8-flash"]
    L --> W["letter.write()"]
    AG --> W
    W --> Q["Qwen API<br/>qwen4-max (사고 모드 끔)"]
    Q --> V["verify.check_citations()<br/>verify.check_termination()"]
    V --> OUT["화면<br/>초안 · 근거 조항 원문 · 출처 · 인용 검증 · 로그"]
```

| 파일 | 역할 |
|---|---|
| `app.py` | Streamlit 화면 |
| `rag.py` | AutoRAG Agent 연결(Lite 검색, 에이전트 루프, 조항 파일 읽기) |
| `letter.py` | Qwen으로 문서 초안 작성, 내용증명 틀 |
| `verify.py` | 인용 검증, 해지 절차 점검(LLM 없음) |
| `eval/run_eval.py` | 인용 정확도 평가(Qwen 단독 vs 검색 + Qwen) |

## 사용 모델과 용도

| 모델 | 쓰는 곳 | 용도 |
|---|---|---|
| `qwen4-max` | `letter.py` (openai SDK, Qwen API) | 문서 초안 작성(사고 모드 끔). `eval/run_eval.py`의 평가 초안도 같은 모델 |
| `qwen4-max` | AutoRAG 에이전트 루프 (`config.qwen.json`의 `model.id`) | 에이전트 루프의 채팅 모델 |
| `qwen3.8-flash` | AutoRAG 에이전트 루프 (`config.qwen.json`의 `jev`, `sllm` 백엔드) | 에이전트 루프 보조 모델(Jev) |
| Qwen3-Embedding-0.6B + KURE-Sparse-nano (로컬) | AutoRAG 하이브리드 색인 | 색인·검색 임베딩(밀집 + 희소). 로컬에서 돌아 검색에는 API 호출이 없습니다 |

## AutoRAG Agent 사용 위치

| 위치 | 호출 | 쓰임 |
|---|---|---|
| `rag.py` `search()` | `autorag lite retrieve "<상황>" --scope "<업종 계약서 또는 법령>" --top-k N --json` (런처 `autorag.cmd`를 subprocess로 실행) | ① 빠른 초안의 근거 조항 검색. 청크 결과를 조 단위로 중복 제거 |
| `rag.py` `agent_review()` | `autorag search "<상황>" --scope "<업종 계약서>" --top-k 5 --fast-thinking off --final-thinking off --json` (`config.qwen.json`) | ② 에이전트 검토. 진행 문구를 실시간으로 받아 화면에 표시하고 최종 답·근거 조항을 돌려줌 |
| `app.py` | 버튼 ①(빠른 초안)·②(에이전트 검토) | 위 두 함수를 부르고, 화면 로그 영역에 실제 실행 명령(`rag.lite_command()`, `agent_review()`의 `command`)을 키 없이 표시 |
| `eval/run_eval.py` | `rag.search()` | 평가 조건 B("검색 + Qwen")의 근거 검색 |

업종·법령 구분은 `scope` 문자열(`/corpus-full/split/<문서 id>/**`)로 합니다.

## 실행 방법

필요한 것: Windows, Python 3.14, `streamlit`, `openai`, `python-dotenv` (`pip install streamlit openai python-dotenv`), 색인을 마친 AutoRAG Agent 자산 폴더(`autorag.cmd`, `autorag-home`, `autorag-ws-full`, `corpus-full`이 있는 곳).

```powershell
# 1) 환경변수 3개 (또는 .env.example을 .env로 복사해 채운다. 키 값은 커밋하지 않는다)
$env:QWEN_API_KEY = "<운영팀 지급 키>"
$env:QWEN_BASE_URL = "<OpenAI 호환 Base URL>"
$env:AUTORAG_TOOLS_DIR = "<AutoRAG 자산 폴더>"

# 2) 화면 실행
streamlit run app.py

# 3) 자체 점검 (네트워크·LLM 없이)
python verify.py
python rag.py      # fixtures/ 로 검색 결과 변환 점검

# 4) 인용 정확도 평가 (검색 결과를 eval/cache/에 캐시하고, 중단 후 다시 실행하면 이어서 한다)
python eval/run_eval.py --stage all            # retrieve → generate → score
python eval/run_eval.py --stage all --limit 2  # 앞 2문항만 시험
python eval/run_eval.py --stage score          # 캐시로 채점만 다시 (키 불필요)
```

## 데이터 준비·색인 재현

1. **데이터 폴더**: `<AUTORAG_TOOLS_DIR>\corpus-full\split\<문서 id>\` 아래에 조 1개를 파일 1개로 둡니다(예: `ftc-std-franchise-food-2024-12__제042조.md`, 첫 줄 `문서: <제목> | <장>`, 다음 제목 줄 `## 제42조(계약의 해지)`). 표준가맹계약서 4종, 가맹사업법, 시행령이 들어 있습니다. 조항별 분할본은 사전 준비 단계에서 공개 원문을 변환해 만들었고 저장소에는 넣지 않았습니다.
2. **색인**: 로컬 하이브리드 임베딩으로 색인합니다(모델 API 호출 없음).
   ```powershell
   & "$env:AUTORAG_TOOLS_DIR\autorag.cmd" refresh --method parsed,minsync --json --config "$env:AUTORAG_TOOLS_DIR\autorag-home\config.full.json"
   ```
3. 색인 폴더에는 시행령 별표 등 통문서 7개도 함께 있어 모두 374파일이지만, 서비스는 `scope`로 계약서·법령 폴더만 검색합니다.

**자사 계약서로 바꾸려면** `corpus-full\split\`의 계약서 폴더를 자사 계약서(조별 분할)로 교체한 뒤 `autorag refresh`를 다시 실행하면 됩니다.

## 평가

### 검색 정확도 (AutoRAG Lite 검색)

| 조건 | R@1 | R@5 | R@10 | MRR@10 |
|---|---|---|---|---|
| 전체 색인 374파일 + 외식업 `scope` (`autorag lite retrieve`) | 0.66 | 0.90 | 0.94 | 0.762 |

- 평가 세트: `eval/evalset-v1.jsonl` 50문항(모두 외식업 표준가맹계약서 기준. 상황 설명, 정답 조, 허용 조 `acceptableArticles`, 근거 원문).
- 채점: 검색 결과를 조 단위로 중복 제거한 뒤, `acceptableArticles` 중 하나가 상위 k개 안에 있으면 정답. 상위 10개까지 봅니다.
- 사전 준비 단계(12-10 오전)에서 측정했습니다(이 저장소 밖의 일회성 스크립트).

### 인용 정확도 (Qwen 단독 vs 검색 + Qwen)

같은 모델(`qwen4-max`, 사고 모드 끔, temperature 0)과 같은 지시문으로 50문항의 공문 초안을 쓰게 하고, 조건 A는 근거 없이, 조건 B는 AutoRAG Lite 검색 상위 5개 조의 원문을 주고 비교합니다. 실행: `python eval/run_eval.py`. 채점 방식과 결과는 `eval/results.md`.

| 지표 | Qwen 단독 (A) | 검색 + Qwen (B) |
|---|---|---|
| ① 정답 조항 인용률 | 측정 후 기입(`eval/results.md`) | 측정 후 기입 |
| ② 실재하지 않는 조항 인용 비율 | 측정 후 기입 | 측정 후 기입 |
| ③ 인용문 원문 일치율 | 측정 후 기입 | 측정 후 기입 |
| ④ 평균 인용 조 수·토큰·소요 | 측정 후 기입 | 측정 후 기입 |

## 다음 계획

오늘 범위에서 뺀 기능입니다.

- 본사 측 불공정거래 사전 점검(시행령 별표 2 기준)
- 정보공개서 기재사항 점검
- 가맹점별 위반 이력 대장
- 계약 만료·갱신 알림(가맹사업법 제13조)
- 내용증명 Word(.docx) 출력
- 법 개정 알림

## 데이터 출처

| 자료 | 개정·기준일 | 출처 |
|---|---|---|
| 프랜차이즈 표준계약서 4종(기타 외식업, 기타 도소매업, 교육서비스업, 편의점업) | 2024.12. 개정 | 공정거래위원회(www.ftc.go.kr) 표준가맹계약서 게시판 |
| 가맹사업거래의 공정화에 관한 법률 | 시행 2026-10-02, 법률 제21857호 | 국가법령정보센터(www.law.go.kr) |
| 가맹사업거래의 공정화에 관한 법률 시행령 | 시행 2026-12-01, 대통령령 제36900호 | 국가법령정보센터(www.law.go.kr) |

- 표준가맹계약서의 저작권은 공정거래위원회에 있습니다. 저장소에는 원문 파일이 아니라 시험·평가용 발췌(`fixtures/`, `eval/evalset-v1.jsonl`)만 있습니다.
- 정보공개서는 저장소에 포함하지 않습니다.

## 면책

AI 초안입니다. 발송 전 담당자·법무 검토가 필요합니다. 표준가맹계약서 기준이므로 실제 계약서와 조 번호·내용이 다를 수 있습니다.
