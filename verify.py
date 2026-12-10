"""LLM 없이 코드로 하는 검사: 인용 검증, 해지 절차 점검."""
from datetime import date


def check_citations(text: str, hits: list[dict]) -> list[dict]:
    """초안의 조 번호·인용문이 검색된 원문에 있는지 검사한다.

    - "제N조"(제N조의M 포함)가 hits의 article 중에 있는가
    - 따옴표(" " ‘ ’ 「 」 『 』 등) 안 인용문이 hits의 text에 글자 그대로 있는가(공백 무시)
    반환: [{"kind": "article"|"quote", "value": str, "ok": bool, "where": str (찾은 문서·조, 없으면 "")}]
    """
    raise NotImplementedError


def check_termination(notice_count: int, first_notice_date: date | None, today: date) -> dict:
    """가맹사업법 제14조 ① 해지 절차(2개월 이상 유예, 서면 2회 이상 통지)를 점검한다.

    notice_count: 해지 예고를 담아 보낸 서면 시정요구 횟수. first_notice_date: 그 첫 통지일.
    반환: {"ok": bool, "issues": list[str], "next_round": int (지금 보내야 할 시정요구 차수, ok면 0),
           "earliest_date": date | None (해지 가능 최초일)}
    """
    raise NotImplementedError


if __name__ == "__main__":
    print("자체 점검 없음(아직)")
