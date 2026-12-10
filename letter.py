"""Qwen으로 문서 초안을 쓴다.

문서 종류마다 바뀌는 것은 지시문(아래 PROMPTS)뿐이다.
"""
DOC_TYPES = ["시정요구", "경고", "해지 통보", "점주 문의 답변", "정책 안내문"]
MODEL = "qwen4-max"


def write(doc_type: str, situation: str, hits: list[dict], extra: dict | None = None) -> dict:
    """초안을 쓴다.

    hits: rag.search() 결과(hit dict 목록). extra: 화면 추가 입력
          (예: {"franchisor": "가상본부(주)", "franchisee": "OO점", "notice_round": 2, "termination_blocked": True}).
    반환: {"text": str, "model": str, "tokens": {"prompt": int, "completion": int, "total": int},
           "elapsed": float}
    실패하면 RuntimeError.
    """
    raise NotImplementedError


def as_certified(text: str, sender: dict, receiver: dict) -> str:
    """초안 본문을 내용증명 텍스트 틀로 감싼다. sender/receiver: {"name": str, "address": str}."""
    raise NotImplementedError
