"""LLM 없이 코드로 하는 검사: 인용 검증, 해지 절차 점검. 네트워크 없음."""
import calendar
import re
from datetime import date

# 조 번호 바로 앞(20자 안) 문맥 단서: (hit doc id에 들어가는 조각, 화면 표시, 정규식)
_CUES = [
    ("-decree-", "가맹사업법 시행령", re.compile(r"시행령")),
    ("-act-", "가맹사업법", re.compile(r"가맹사업법|법\s*$")),
    ("ftc-std-", "계약서", re.compile(r"계약서|본\s*계약")),
]
_ARTICLE = re.compile(r"제(\d+)조(의\d+)?")
_QUOTE = re.compile(r"「([^」]*)」|“([^”]*)”|\"([^\"\n]*)\"")
# 인용 조각 구분자: 생략부호, 그리고 표준계약서 빈칸 "( )" 자리에 쓰기로 한 기재 문구
_GAP = re.compile(r"…+|\.{3,}|\[\s*귀사\s*계약서\s*기준\s*기재\s*\]")


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)  # 유니코드 공백·줄바꿈 모두 제거


def _where(h: dict) -> str:
    return f"{h['doc_label']} {h['article']}".strip()


def _cue(window: str):
    """창 안에서 가장 오른쪽(조 번호에 가장 가까운) 단서. 없으면 None."""
    best, best_end = None, -1
    for cue in _CUES:
        for m in cue[2].finditer(window):
            if m.end() > best_end:
                best, best_end = cue, m.end()
    return best


def _in_order(frags: list[str], hay: str) -> bool:
    pos = 0
    for f in frags:
        i = hay.find(f, pos)
        if i < 0:
            return False
        pos = i + len(f)
    return True


def check_citations(text: str, hits: list[dict]) -> list[dict]:
    """초안의 조 번호·인용문이 검색된 원문(hits)에 있는지 검사한다.

    - 조 번호 "제N조"/"제N조의M": hit["article"]과 정확히 같아야 ok(제4조≠제42조, 제6조≠제6조의2).
      바로 앞 20자 안에 "시행령"/"가맹사업법"·"법"/"계약서"·"본 계약"이 있으면(가장 가까운 단서)
      그 문서 hit 중에서만 찾는다. 같은 (문서 종류, 조)는 한 번만 보고하고, 단서 없는 반복도 건너뛴다.
    - 인용문: 「…」, “…”, "…" 안 문자열 중 공백 제거 후 6자 이상. 공백을 모두 지우고 한 hit의
      title+text에 부분 문자열로 있으면 ok. "…"/"..." 생략이나 빈칸 자리 "[귀사 계약서 기준 기재]"가 있으면
      그 앞뒤 조각이 모두 같은 hit에 순서대로 있어야 ok.
    반환: [{"kind": "article"|"quote", "value": str, "ok": bool, "where": "문서명 조"(없으면 "")}]
    """
    text = text or ""
    out, seen_art, seen_num, seen_quote = [], set(), set(), set()
    for m in _ARTICLE.finditer(text):
        art = f"제{int(m.group(1))}조{m.group(2) or ''}"
        cue = _cue(text[max(0, m.start() - 20):m.start()])
        key = (cue and cue[0], art)
        if key in seen_art or (cue is None and art in seen_num):
            continue
        seen_art.add(key)
        seen_num.add(art)
        found = next((h for h in hits if h["article"] == art and (cue is None or cue[0] in h["doc"])), None)
        out.append({"kind": "article", "value": f"{cue[1]} {art}" if cue else art,
                    "ok": found is not None, "where": _where(found) if found else ""})
    for m in _QUOTE.finditer(text):
        quote = next(g for g in m.groups() if g is not None).strip()
        frags = [f for f in (_squash(p) for p in _GAP.split(quote)) if f]
        key = tuple(frags)
        if len("".join(frags)) < 6 or key in seen_quote:
            continue
        seen_quote.add(key)
        found = next((h for h in hits if _in_order(frags, _squash(h["title"] + h["text"]))), None)
        out.append({"kind": "quote", "value": quote, "ok": found is not None,
                    "where": _where(found) if found else ""})
    return out


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))  # 말일 보정: 12-31 + 2개월 = 2월 말일


def check_termination(notice_count: int, first_notice_date: date | None, today: date) -> dict:
    """가맹사업법 제14조 ① 해지 절차(2개월 이상 유예, 서면 2회 이상 통지)를 점검한다. ② 이 절차 없는 해지는 무효.

    notice_count: 해지 예고를 담아 보낸 서면 시정요구 횟수. first_notice_date: 그 첫 통지일.
    해석: 서면 통지 2회 이상 + 첫 통지일로부터 달력상 2개월이 된 날(earliest_date) 이후(today >= earliest_date).
    단순화: 발송일=도달일로 보고 초일 불산입은 반영하지 않는다(보수적으로는 하루 뒤부터).
    대통령령(시행령 제15조)이 정하는 즉시 해지 사유는 판단하지 않는다 — 시행령 검색 결과로 화면에 보여 줄 뿐이다.
    반환: {"ok": bool, "issues": list[str], "next_round": int (ok면 0, 아니면 notice_count + 1),
           "earliest_date": date | None (해지 가능 최초일, 통지 0회·첫 통지일 없음이면 None)}
    """
    if notice_count < 0:
        raise ValueError(f"서면 통지 횟수는 0 이상이어야 합니다: {notice_count}")
    issues, earliest = [], None
    if notice_count < 2:
        issues.append(f"서면 통지 {notice_count}회(2회 이상 필요)")
    if notice_count >= 1:
        if first_notice_date is None:
            issues.append("첫 서면 통지일이 없어 유예기간(2개월)을 계산할 수 없음")
        else:
            if first_notice_date > today:
                issues.append(f"첫 통지일이 오늘보다 뒤임: {first_notice_date.isoformat()} (오늘 {today.isoformat()})")
            earliest = _add_months(first_notice_date, 2)
            if today < earliest:
                issues.append(f"유예기간 미경과: {earliest.isoformat()}부터 해지 가능")
    ok = not issues
    return {"ok": ok, "issues": issues, "next_round": 0 if ok else notice_count + 1, "earliest_date": earliest}


if __name__ == "__main__":
    import json
    from pathlib import Path

    import rag  # 조항 파일만 읽는다(AutoRAG·네트워크 호출 없음)

    fx = Path(__file__).parent / "fixtures"

    def load(name):
        return rag.hits_from_retrieve(json.loads((fx / name).read_text(encoding="utf-8")))

    contract, law = load("retrieve_sample.json"), load("retrieve_law_sample.json")
    # 색인 폴더가 없으면 hits_from_retrieve가 조용히 비므로 먼저 확인한다.
    assert [h["article"] for h in contract] == ["제42조", "제32조", "제41조"], contract
    assert [h["article"] for h in law] == ["제14조", "제13조"], law  # 부칙(99-부록)은 rag가 뺀다
    hits = contract + law
    F42, L14, L13 = "외식업 표준가맹계약서 제42조", "가맹사업법 제14조", "가맹사업법 제13조"

    def rows(text, hs=hits):
        return [(r["kind"], r["value"], r["ok"], r["where"]) for r in check_citations(text, hs)]

    # 빈 입력·인용 없음
    assert rows("") == [] and rows(None) == [] and rows("인용도 조 번호도 없는 문장입니다.") == []

    # fixture 실제 원문 인용(「」, “”, "" 각각) → 모두 ok
    good = ("가맹사업법 제14조 ①은 「가맹본부는 가맹계약을 해지하려는 경우에는 가맹점사업자에게 2개월 이상의 유예기간을 두고」"
            "라고 정하고, ②는 “제1항의 규정에 의한 절차를 거치지 아니한 가맹계약의 해지는 그 효력이 없다”고 정합니다. "
            '계약서 제42조 ①도 "이를 시정하지 아니하면 그 계약을 해지한다는 사실을 서면으로 2회 이상 통지하여야 하고"라고 정하며, '
            "공급 중단은 계약서 제32조 ①에 따라 「해당사유 및 재공급 요건을 적시한 서면으로 예고하고」 할 수 있습니다. "
            "갱신 거절은 가맹사업법 제13조 ③에 따라 「거절 사유를 적어 서면으로 통지하여야 한다」. 다시 말해 계약서 제42조가 핵심입니다.")
    assert rows(good) == [
        ("article", "가맹사업법 제14조", True, L14),
        ("article", "계약서 제42조", True, F42),  # 두 번 나오지만 한 번만
        ("article", "계약서 제32조", True, "외식업 표준가맹계약서 제32조"),
        ("article", "가맹사업법 제13조", True, L13),
        ("quote", "가맹본부는 가맹계약을 해지하려는 경우에는 가맹점사업자에게 2개월 이상의 유예기간을 두고", True, L14),
        ("quote", "제1항의 규정에 의한 절차를 거치지 아니한 가맹계약의 해지는 그 효력이 없다", True, L14),
        ("quote", "이를 시정하지 아니하면 그 계약을 해지한다는 사실을 서면으로 2회 이상 통지하여야 하고", True, F42),
        ("quote", "해당사유 및 재공급 요건을 적시한 서면으로 예고하고", True, "외식업 표준가맹계약서 제32조"),
        ("quote", "거절 사유를 적어 서면으로 통지하여야 한다", True, L13),
    ], rows(good)

    # 일부러 틀린 조 번호
    assert rows("계약서 제99조에 따라 해지합니다.") == [("article", "계약서 제99조", False, "")]
    assert rows("계약서 제4조에 따라") == [("article", "계약서 제4조", False, "")]  # 제42조와 앞부분만 같음
    assert rows("가맹사업법 제42조") == [("article", "가맹사업법 제42조", False, "")]  # 계약서에만 있는 조
    assert rows("갱신 거절 요건은 제41조를 따른다.") == [("article", "제41조", True, "외식업 표준가맹계약서 제41조")]  # 단서 없음
    assert rows("계약서 제42조 ①에 따라 해지 절차를 반드시 거쳐야 하며, 제42조 ②의 즉시 해지 사유는 없습니다.") == [
        ("article", "계약서 제42조", True, F42)]  # 단서 없는 반복은 한 번만
    # 법/계약서 혼동: 같은 제14조라도 문서 종류가 다르면 따로 보고
    assert rows("가맹사업법 제14조와 계약서 제14조") == [
        ("article", "가맹사업법 제14조", True, L14), ("article", "계약서 제14조", False, "")]
    # 가장 가까운 단서가 이긴다
    assert rows("계약서 제42조와 가맹사업법 제14조") == [
        ("article", "계약서 제42조", True, F42), ("article", "가맹사업법 제14조", True, L14)]
    c14 = rag.article_hit(rag.contract_doc("외식업"), "제14조")
    assert rows("같은 법 제14조", contract + [c14]) == [("article", "가맹사업법 제14조", False, "")]
    d15 = rag.article_hit(rag.DECREE_DOC, "제15조")
    assert rows("가맹사업법 시행령 제14조, 시행령 제15조", law + [d15]) == [
        ("article", "가맹사업법 시행령 제14조", False, ""),
        ("article", "가맹사업법 시행령 제15조", True, "가맹사업법 시행령 제15조")]
    # 제6조 ≠ 제6조의2
    l6, l6_2 = rag.article_hit(rag.LAW_DOC, "제6조"), rag.article_hit(rag.LAW_DOC, "제6조의2")
    assert rows("가맹사업법 제6조", [l6_2]) == [("article", "가맹사업법 제6조", False, "")]
    assert rows("가맹사업법 제6조의2", [l6]) == [("article", "가맹사업법 제6조의2", False, "")]
    assert rows("가맹사업법 제6조의2", [l6_2]) == [("article", "가맹사업법 제6조의2", True, "가맹사업법 제6조의2")]

    # 인용문
    def q(quote, hs=hits):
        r = [x for x in check_citations(quote, hs) if x["kind"] == "quote"]
        assert len(r) == 1, r
        return r[0]["ok"], r[0]["where"]

    assert q("「가맹본부는 언제든지 즉시 가맹계약을 해지할 수 있다」") == (False, "")  # 지어낸 인용
    assert q("「서면으로 3회 이상 통지하여야 한다」") == (False, "")  # 한 글자 바꿈(원문 2회)
    assert q("「서면으로 2회 이상 통지하여야 한다」") == (True, L14)
    assert q("「계약의　위반\n사실을  구체적으로밝히고」") == (True, F42)  # 공백만 다름 → ok
    assert q("「가맹본부는 가맹계약을 해지하려는 경우에는 … 대통령령이 정하는 경우에는 그러하지 아니하다」") == (True, L14)
    assert q('"가맹본부는 가맹계약을 해지하려는 경우에는 ... 서면으로 2회 이상 통지하여야 한다"') == (True, L14)
    assert q("「가맹본부는 가맹계약을 해지하려는 경우에는 … 즉시 해지할 수 있다」") == (False, "")  # 뒤 조각 없음
    assert q("「2개월 이상의 유예기간을 두고 … 재공급 요건을 적시한 서면으로 예고하고」") == (False, "")  # 서로 다른 조를 이어 붙임
    # 표준계약서 빈칸 "( )" 자리를 표기 규칙대로 "[귀사 계약서 기준 기재]"로 쓴 인용 → ok, 숫자를 지어내면 불ok
    assert q("「다음 각 호의 어느 하나에 해당하는 경우에는 [귀사 계약서 기준 기재]일 전에 해당사유 및 재공급 요건을 "
             "적시한 서면으로 예고하고」") == (True, "외식업 표준가맹계약서 제32조")
    assert q("「다음 각 호의 어느 하나에 해당하는 경우에는 30일 전에 해당사유 및 재공급 요건을 적시한 서면으로 예고하고」") == (False, "")
    assert rows("「시정요구」를 보냅니다.") == []  # 6자 미만 인용은 검사하지 않음
    assert len(rows("「서면으로 2회 이상 통지하여야 한다」 그리고 「서면으로 2회 이상 통지하여야 한다」")) == 1

    # 해지 절차
    T = check_termination
    r = T(1, date(2026, 11, 5), date(2026, 12, 10))  # E39: 첫 통지 1회 후 "이번 주에 바로 해지"
    assert r == {"ok": False, "next_round": 2, "earliest_date": date(2027, 1, 5),
                 "issues": ["서면 통지 1회(2회 이상 필요)", "유예기간 미경과: 2027-01-05부터 해지 가능"]}, r
    r = T(1, date(2026, 9, 1), date(2026, 12, 10))  # 기간은 지났지만 1회
    assert r["ok"] is False and r["issues"] == ["서면 통지 1회(2회 이상 필요)"] and r["next_round"] == 2
    r = T(2, date(2026, 10, 10), date(2026, 12, 9))  # 2개월 하루 전
    assert r == {"ok": False, "next_round": 3, "earliest_date": date(2026, 12, 10),
                 "issues": ["유예기간 미경과: 2026-12-10부터 해지 가능"]}, r
    r = T(2, date(2026, 10, 10), date(2026, 12, 10))  # 2개월 당일
    assert r == {"ok": True, "issues": [], "next_round": 0, "earliest_date": date(2026, 12, 10)}, r
    assert T(2, date(2026, 12, 31), date(2027, 2, 28))["earliest_date"] == date(2027, 2, 28)  # 말일 보정
    assert T(2, date(2026, 12, 31), date(2027, 2, 28))["ok"] and not T(2, date(2026, 12, 31), date(2027, 2, 27))["ok"]
    assert T(2, date(2027, 12, 31), date(2028, 2, 29))["earliest_date"] == date(2028, 2, 29)  # 윤년
    assert T(2, date(2027, 12, 31), date(2028, 2, 29))["ok"] and not T(2, date(2027, 12, 31), date(2028, 2, 28))["ok"]
    r = T(2, None, date(2026, 12, 10))  # 첫 통지일 없음
    assert r["ok"] is False and r["earliest_date"] is None and len(r["issues"]) == 1 and r["next_round"] == 3, r
    r = T(2, date(2026, 12, 20), date(2026, 12, 10))  # 미래 날짜
    assert r["ok"] is False and r["issues"][0].startswith("첫 통지일이 오늘보다 뒤임") and len(r["issues"]) == 2, r
    r = T(0, None, date(2026, 12, 10))
    assert r == {"ok": False, "issues": ["서면 통지 0회(2회 이상 필요)"], "next_round": 1, "earliest_date": None}, r
    assert T(0, date(2026, 1, 1), date(2026, 12, 10))["earliest_date"] is None
    try:
        T(-1, None, date(2026, 12, 10))
        raise AssertionError("음수 통지 횟수가 통과됨")
    except ValueError:
        pass

    print("자체 점검 통과")
