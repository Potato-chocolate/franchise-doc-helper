"""AutoRAG Agent 연결부.

- search(): Lite 검색(빠른 초안용). AutoRAG Agent의 `lite retrieve`를 부른다.
- agent_review(): 에이전트 루프(`autorag search`, config.qwen.json). 약 130초.

검색 결과 1건(hit)의 모양 — 다른 모듈은 이 키만 쓴다:
    {
        "doc": "ftc-std-franchise-food-2024-12",   # 문서 id (파일명 앞부분)
        "doc_label": "외식업 표준가맹계약서",        # 화면 표시용
        "article": "제42조",                         # 파일명에서 얻은 조 번호 ("제6조의2" 가능, 머리말·부록은 "")
        "title": "제42조(계약의 해지)",               # 조 제목
        "text": "① 가맹본부는 ...",                  # 조 원문 전체(파일 첫 줄 '문서: ...' 제외)
        "source": "C:\\...\\제042조.md",             # 원문 파일 절대 경로
        "score": 0.83,                               # 검색 점수 (에이전트 결과는 None)
    }
"""
import os
from pathlib import Path

TOOLS_DIR = Path(os.environ.get("AUTORAG_TOOLS_DIR", r"C:\Users\PC\Desktop\오토레그\tools"))

INDUSTRIES = {
    "외식업": "food",
    "도소매업": "retail",
    "교육서비스업": "education",
    "편의점": "cvs",
}
LAW_SCOPE = "/corpus-full/split/law-franchise-act-20261002/**"
DECREE_SCOPE = "/corpus-full/split/law-franchise-decree-20261201/**"


def contract_scope(industry: str) -> str:
    """업종 이름 → 그 업종 표준계약서 scope 문자열."""
    return f"/corpus-full/split/ftc-std-franchise-{INDUSTRIES[industry]}-2024-12/**"


def search(query: str, scope: str, top_k: int = 5) -> list[dict]:
    """Lite 검색 top_k건을 hit dict 목록으로 돌려준다(위 모양). 실패하면 RuntimeError."""
    raise NotImplementedError


def agent_review(query: str, scope: str, on_progress) -> dict:
    """에이전트 루프로 검토한다. on_progress(text)는 진행 문구가 바뀔 때마다 불린다.

    반환: {"answer": str, "results": list[hit dict], "elapsed": float,
           "command": str (키 없음), "progress": list[str]}
    실패하면 RuntimeError.
    """
    raise NotImplementedError
