"""LLM 없이 코드로 하는 검사: 인용 검증, 해지 절차 점검. 네트워크 없음."""
import calendar
import re
from datetime import date, timedelta

# 조 번호 바로 앞(20자 안) 문맥 단서: (hit doc id에 들어가는 조각, 화면 표시, 정규식)
_CUES = [
    # 업종 계약서 단서가 일반 "계약서" 단서보다 먼저(끝 위치가 같으면 앞의 것이 이긴다).
    ("-food-", "외식업 표준가맹계약서", re.compile(r"외식업[^제]{0,15}계약서")),
    ("-retail-", "도소매업 표준가맹계약서", re.compile(r"도소매업[^제]{0,15}계약서")),
    ("-education-", "교육서비스업 표준가맹계약서", re.compile(r"교육서비스업[^제]{0,15}계약서")),
    ("-cvs-", "편의점 표준가맹계약서", re.compile(r"편의점[^제]{0,15}계약서")),
    ("-decree-", "가맹사업법 시행령", re.compile(r"시행령")),
    ("-act-", "가맹사업법", re.compile(r"가맹(?:사업)?(?:거래)?법|공정화에\s*관한\s*법률|(?:^|[^가-힣])(?:같은\s*|동)?법\s*$")),
    ("ftc-std-", "계약서", re.compile(r"계약서|본\s*계약")),
    # 민법·상법처럼 가맹사업법(약칭 가맹법·가맹거래법 포함)이 아닌 법. 근거에 없는 문서라 늘 불일치로 본다.
    ("\0다른 법", "다른 법령", re.compile(r"(?<![가-힣])(?!가맹(?:사업)?(?:거래)?법)[가-힣]+법\s*$")),
]
# 단서 뒤에 조를 나열한 경우("가맹사업법 제14조 제1항 및 제13조")는 단서가 다음 조에도 이어진다.
_LIST_GAP = re.compile(r"(?:\s*제\d+조(?:의\d+)?(?:\s*(?:제\d+[항호]|[①-⑳]))*\s*(?:,|및|와|과|또는|[·ㆍ])\s*)+")
_ARTICLE = re.compile(r"제(\d+)조(의\d+)?")
# 인용문은 「」와 “”만. 곧은 큰따옴표는 점주 질문·자리표시("[이전 통지일 기재]")에도 쓰여 인용으로 보지 않는다.
_QUOTE = re.compile(r"「([^」]*)」|“([^”]*)”")
# 인용 조각 구분자: 생략부호, 그리고 표준계약서 빈칸 "( )" 자리에 쓰기로 한 기재 문구
_GAP = re.compile(r"…+|\.{3,}|\[\s*귀사\s*계약서\s*기준\s*기재\s*\]")
_ELLIPSIS = re.compile(r"…+|\.{3,}")
# 「가맹사업거래의 공정화에 관한 법률」처럼 이름만 감싼 낫표는 인용문이 아니다.
_NAME = re.compile(r"^.{0,40}(법률|시행령|계약서|법)$")
_PAIR_WINDOW = 80  # 인용문 바로 앞 이 글자 수 안에 적힌 조를 그 인용문의 출처로 본다
# 인용문 바로 뒤 괄호 출처: 「…」(외식업 표준가맹계약서 제32조 제3항). 괄호가 조 번호(항·호)로 끝날 때만 출처로 본다.
_SOURCE_AFTER = re.compile(r"\s*[（(]([^()（）\n「」]{0,60}?제\d+조(?:의\d+)?(?:\s*제\d+[항호])*)\s*[)）]")
# 조를 적은 문장이 인용문 바로 앞에서 끝나는 소개문: "…제42조 제1항은 다음과 같이 규정하고 있습니다.\n「…」"
_INTRO = re.compile(r"(다음과\s*같|규정|정하|정한|명시)[^」”\n.]*[.:：]\s*$")
# 조가 그 문장의 주제인 형태: "제42조 제1항은", "제42조(계약의 해지)는", "제32조 제1항 제2호는"
_TOPIC = re.compile(r"제\d+조(?:의\d+)?(?:\s*(?:제\d+[항호]|[①-⑳]))*\s*(?:\([^()]*\))?\s*(?:은|는|에서는|에서|에는|도)(?=\s|$)")


def _pair(seg: str) -> int:
    """조 번호(seg 맨 앞)와 인용문 사이 seg로 짝을 판단한다. 0: 짝 아님, 1: 같은 구절(약한 짝), 2: 강한 짝.
    강한 짝은 조가 주제인 같은 구절("제42조는 「…」")과 조가 주제인 소개문이 인용문 바로 앞에서 끝나는 경우."""
    seg = seg.replace("）", ")").replace("（", "(")
    if seg.count(")") > seg.count("("):
        return 0
    topic = bool(_TOPIC.match(seg))
    if not re.search(r"[」”\".\n]", seg):
        return 2 if topic else 1
    m = _INTRO.search(seg)
    return 2 if topic and m and not re.search(r"[」”\".\n]", seg[:m.start()]) else 0


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)  # 유니코드 공백·줄바꿈 모두 제거


def _where(h: dict) -> str:
    return f"{h['doc_label']} {h['article']}".strip()


def _cue(window: str):
    """창 안에서 가장 오른쪽(조 번호에 가장 가까운) 단서. 없으면 None.
    단서와 조 사이에 다른 조가 있으면 그 단서는 앞 조의 것이다("가맹사업법 제14조에 따라 제42조")."""
    best, best_end = None, -1
    for cue in _CUES:
        for m in cue[2].finditer(window):
            rest = window[m.end():]
            if m.end() > best_end and (not _ARTICLE.search(rest) or _LIST_GAP.fullmatch(rest)):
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
    spans = [(m.start(), m.end()) for m in _QUOTE.finditer(text)]
    arts = []  # 인용문 밖에 적힌 조: (위치, 조, 단서). 인용문 안의 "제45조에 따라" 같은 원문 속 참조는 세지 않는다.
    for m in _ARTICLE.finditer(text):
        if any(a < m.start() < b for a, b in spans):
            continue
        art = f"제{int(m.group(1))}조{m.group(2) or ''}"
        cue = _cue(text[max(0, m.start() - 20):m.start()])
        arts.append((m.start(), art, cue))
    for _, art, cue in arts:
        key = (cue and cue[0], art)
        if key in seen_art or (cue is None and art in seen_num):
            continue
        seen_art.add(key)
        seen_num.add(art)
        found = next((h for h in hits if _match(h, art, cue)), None)
        out.append({"kind": "article", "value": f"{cue[1]} {art}" if cue else art,
                    "ok": found is not None, "where": _where(found) if found else ""})
    for m in _QUOTE.finditer(text):
        quote = next(g for g in m.groups() if g is not None).strip()
        frags = [f for f in (_squash(p) for p in _GAP.split(quote)) if f]
        # 인용문의 출처로 적힌 조: 바로 앞 같은 구절·소개문, 또는 바로 뒤 괄호(강한 짝).
        near, strong = [], False
        for pos, a, c in arts:
            if m.start() - _PAIR_WINDOW <= pos < m.start() and (k := _pair(text[pos:m.start()])):
                near.append((a, c))
                strong = strong or k == 2
        after = _SOURCE_AFTER.match(text, m.end())
        if after:
            src = [(a, c) for pos, a, c in arts if after.start(1) <= pos < after.end(1)]
            near += src
            strong = strong or bool(src)
        key = (tuple(frags), tuple((a, c and c[0]) for a, c in near))
        if len("".join(frags)) < 6 or key in seen_quote or _NAME.match(quote):
            continue
        seen_quote.add(key)
        found = next((h for h in hits if _in_order(frags, _squash(h["title"] + h["text"]))), None)
        if found and _ELLIPSIS.search(quote) and min(map(len, frags)) < 6:
            out.append({"kind": "quote", "value": quote, "ok": False,
                        "where": "생략부호로 짧은 낱말을 이은 인용 — 원문과 뜻이 다를 수 있음"})
            continue
        # 출처로 적은 조가 있으면 그 조의 원문이어야 한다(다른 조 문장을 붙인 인용을 잡는다).
        # 근거에 없는 조를 댄 경우는 강한 짝일 때만 불일치("제99조는 「…」"). 약한 짝("제15조를 위반하였고, 이는 「…」")은 넘긴다.
        cand = [h for h in hits if any(_match(h, a, c) for a, c in near)]
        if (found and near and (strong or cand)
                and not any(_in_order(frags, _squash(h["title"] + h["text"])) for h in cand)):
            out.append({"kind": "quote", "value": quote, "ok": False,
                        "where": f"적어 둔 출처 조와 다른 원문 — 실제 {_where(found)}"})
            continue
        out.append({"kind": "quote", "value": quote, "ok": found is not None,
                    "where": _where(found) if found else ""})
    return out


def _match(h: dict, art: str, cue) -> bool:
    return h["article"] == art and (cue is None or cue[0] in h["doc"])


def _earliest(first: date) -> date:
    """첫 통지 다음 날(기산일)부터 2개월이 끝난 다음 날. 민법 제160조: 2개월 뒤 기산일 대응일의 전날에 만료하고,
    대응일이 없으면 그달 말일에 만료한다. 그래서 해지 가능일 = 대응일, 없으면 그달 말일 다음 날."""
    s = first + timedelta(days=1)
    y, m = divmod(s.month + 1, 12)
    y, m = s.year + y, m + 1
    last = calendar.monthrange(y, m)[1]
    return date(y, m, s.day) if s.day <= last else date(y, m, last) + timedelta(days=1)


def check_termination(notice_count: int, first_notice_date: date | None, today: date) -> dict:
    """가맹사업법 제14조 ① 해지 절차(2개월 이상 유예, 서면 2회 이상 통지)를 점검한다. ② 이 절차 없는 해지는 무효.

    notice_count: 해지 예고를 담아 보낸 서면 시정요구 횟수. first_notice_date: 그 첫 통지일.
    해석: 서면 통지 2회 이상 + 첫 통지일 다음 날부터 2개월(초일 불산입)이 끝난 다음 날(earliest_date) 이후.
    예: 11-05 첫 통지 → 11-06부터 2개월 → 01-05 만료 → 01-06부터 해지 가능.
    단순화: 발송일=도달일로 본다(도달이 늦으면 그만큼 뒤로 미뤄야 한다).
    통지가 2회 이상인데 기간만 남았으면 시정요구를 더 보낼 필요가 없으므로 next_round는 0(대기).
    대통령령(시행령 제15조)이 정하는 즉시 해지 사유는 판단하지 않는다 — 시행령 검색 결과로 화면에 보여 줄 뿐이다.
    반환: {"ok": bool, "issues": list[str], "next_round": int (통지가 2회 미만이면 notice_count + 1, 아니면 0),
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
            earliest = _earliest(first_notice_date)
            if today < earliest:
                issues.append(f"유예기간 미경과: {earliest.isoformat()}부터 해지 가능")
    ok = not issues
    return {"ok": ok, "issues": issues, "next_round": notice_count + 1 if notice_count < 2 else 0,
            "earliest_date": earliest}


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

    # fixture 실제 원문 인용(「」, “”) → 모두 ok. 곧은 큰따옴표는 인용문으로 보지 않는다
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
    assert q('“가맹본부는 가맹계약을 해지하려는 경우에는 ... 서면으로 2회 이상 통지하여야 한다”') == (True, L14)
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
    assert r == {"ok": False, "next_round": 2, "earliest_date": date(2027, 1, 6),
                 "issues": ["서면 통지 1회(2회 이상 필요)", "유예기간 미경과: 2027-01-06부터 해지 가능"]}, r
    r = T(1, date(2026, 9, 1), date(2026, 12, 10))  # 기간은 지났지만 1회
    assert r["ok"] is False and r["issues"] == ["서면 통지 1회(2회 이상 필요)"] and r["next_round"] == 2
    r = T(2, date(2026, 10, 10), date(2026, 12, 10))  # 2개월 당일: 초일 불산입이면 12-10 끝에 만료 → 아직 불가
    assert r == {"ok": False, "next_round": 0, "earliest_date": date(2026, 12, 11),
                 "issues": ["유예기간 미경과: 2026-12-11부터 해지 가능"]}, r  # 통지 2회면 시정요구 대신 대기
    r = T(2, date(2026, 10, 10), date(2026, 12, 11))  # 만료 다음 날
    assert r == {"ok": True, "issues": [], "next_round": 0, "earliest_date": date(2026, 12, 11)}, r
    assert T(2, date(2026, 12, 31), date(2027, 3, 1))["earliest_date"] == date(2027, 3, 1)  # 말일 보정
    assert T(2, date(2026, 12, 31), date(2027, 3, 1))["ok"] and not T(2, date(2026, 12, 31), date(2027, 2, 28))["ok"]
    assert T(2, date(2027, 12, 31), date(2028, 3, 1))["ok"] and not T(2, date(2027, 12, 31), date(2028, 2, 29))["ok"]  # 윤년
    r = T(2, None, date(2026, 12, 10))  # 첫 통지일 없음
    assert r["ok"] is False and r["earliest_date"] is None and len(r["issues"]) == 1 and r["next_round"] == 0, r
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

    # 12-10 교차 검수 반영
    assert [r for r in rows("계약서 제42조 ①은 「제32조에 따라 해지할 수 있다」") if r[0] == "article"] == [
        ("article", "계약서 제42조", True, F42)]  # 인용문 속 조 참조는 안 셈
    assert rows("「가맹사업거래의 공정화에 관한 법률」 제14조 제1항") == [("article", "가맹사업법 제14조", True, L14)]  # 법령명 낫표는 인용문 아님
    c42 = rag.article_hit(rag.contract_doc("편의점"), "제42조")
    assert rows("편의점 표준가맹계약서 제42조", contract) == [("article", "편의점 표준가맹계약서 제42조", False, "")]  # 업종 혼동
    assert rows("편의점 표준가맹계약서 제42조", contract + [c42])[0][2] is True
    mis = rows("계약서 제32조 제1항은 「서면으로 2회 이상 통지하여야 한다」")  # 법 제14조 문장을 계약서 제32조로 소개
    assert mis[1] == ("quote", "서면으로 2회 이상 통지하여야 한다", False, f"적어 둔 출처 조와 다른 원문 — 실제 {L14}"), mis
    assert rows("가맹사업법 제14조 제1항 및 계약서 제42조 제1항은 「서면으로 2회 이상 통지하여야 한다」")[2][2] is True  # 둘 중 하나면 ok
    # 재검수 N1: 괄호·마침표·앞 인용 뒤에 적힌 조는 다음 인용문의 출처로 짝짓지 않는다
    n1 = ("계약서 제41조 제2항은 「전체 가맹계약기간이 10년을 초과하지 아니하는 범위 내에서만 행사할 수 있다.」고 정하고 "
          "있습니다(가맹사업법 제13조 제2항도 같은 취지입니다). 다만 같은 항은 이어서 「다만 10년의 경과한 이후에도 "
          "가맹점사업자에게 계약위반 등의 특별한 사유가 없는 경우에는」")
    assert [r[2] for r in rows(n1) if r[0] == "quote"] == [True, True], rows(n1)
    n1b = ("「가맹점사업자가 2회 이상 정기납입경비의 지급을 연체하는 경우」 (외식업 표준가맹계약서 제32조 제1항 제2호)\n\n"
           "「제1항의 규정에 의한 절차를 거치지 아니한 가맹계약의 해지는 그 효력이 없다.」 (가맹사업법 제14조 제2항)")
    assert all(r[2] for r in rows(n1b)), rows(n1b)
    assert rows("계약서 제42조(계약의 해지)는 「서면으로 2회 이상 통지하여야 한다」")[1][2] is False  # 조 제목 괄호 뒤도 짝 검사
    # 재검수 N2: 월말 첫 통지(초일 불산입, 대응일 없으면 말일 다음 날)
    for first, want in [((2027, 2, 28), (2027, 5, 1)), ((2026, 6, 30), (2026, 9, 1)), ((2026, 11, 30), (2027, 2, 1)),
                        ((2026, 10, 10), (2026, 12, 11)), ((2026, 12, 31), (2027, 3, 1)), ((2026, 4, 30), (2026, 7, 1)),
                        ((2026, 11, 5), (2027, 1, 6)), ((2026, 12, 30), (2027, 3, 1))]:
        assert T(1, date(*first), date(2028, 1, 1))["earliest_date"] == date(*want), (first, want)
    # 2차 교차 검수: 다른 법·정식 법률명·앞 조의 단서, 출처 짝(뒤 괄호·소개문·근거에 없는 조), 생략부호, 곧은따옴표
    assert rows("민법 제14조에 따라 해지합니다.", law) == [("article", "다른 법령 제14조", False, "")]
    assert rows("가맹사업법 제14조에 따라 제42조 제1항의 절차를 거칩니다.") == [
        ("article", "가맹사업법 제14조", True, L14), ("article", "제42조", True, F42)]
    assert rows("가맹사업거래의 공정화에 관한 법률 제42조 제1항에 따라") == [("article", "가맹사업법 제42조", False, "")]
    ok, where = q("계약서 제42조는 「가맹본부는 … 통지 … 없이 … 계약을 해지할 수 있다」고 정합니다.")
    assert ok is False and where.startswith("생략부호"), where
    W14 = f"적어 둔 출처 조와 다른 원문 — 실제 {L14}"
    assert q("「서면으로 2회 이상 통지하여야 한다」(외식업 표준가맹계약서 제32조 제1항)") == (False, W14)
    assert q("「서면으로 2회 이상 통지하여야 한다」 (가맹사업법 제14조 제1항)") == (True, L14)
    assert q("외식업 표준가맹계약서 제32조 제1항은 다음과 같이 규정하고 있습니다.\n「서면으로 2회 이상 통지하여야 한다」") == (False, W14)
    assert q("가맹사업법 제14조 제1항은 다음과 같이 규정하고 있습니다.\n\n「서면으로 2회 이상 통지하여야 한다」") == (True, L14)
    assert q("계약서 제42조에 따라 해지합니다. 원문은 다음과 같습니다.\n「서면으로 2회 이상 통지하여야 한다」") == (True, L14)  # 앞 문장의 조는 짝 아님
    assert q("계약서 제99조는 「서면으로 2회 이상 통지하여야 한다」", law) == (False, W14)  # 근거에 없는 조를 출처로 댐
    twice = rows("가맹사업법 제14조는 「서면으로 2회 이상 통지하여야 한다」. 계약서 제32조 제1항은 「서면으로 2회 이상 통지하여야 한다」")
    assert [r[2] for r in twice if r[0] == "quote"] == [True, False], twice
    assert rows('귀하께서 "본사가 일방적으로 공급을 끊을 수 있느냐"고 문의하신 건, "[이전 통지일 기재]"') == []
    # 재검수 R1: 단서 뒤 나열("가맹사업법 제14조 제1항 및 제13조")은 단서가 이어진다
    c13 = rag.article_hit(rag.contract_doc("외식업"), "제13조")
    assert rows("가맹사업법 제14조 제1항 및 제13조 제2항에 따라", [L14h := law[0], c13]) == [
        ("article", "가맹사업법 제14조", True, L14), ("article", "가맹사업법 제13조", False, "")]
    assert rows("외식업 표준가맹계약서 제32조 및 제14조에 따라", contract + [L14h]) == [
        ("article", "외식업 표준가맹계약서 제32조", True, "외식업 표준가맹계약서 제32조"),
        ("article", "외식업 표준가맹계약서 제14조", False, "")]
    # 재검수 R2: 참고로 적은 다른 조(주제 아닌 소개문, 출처 형태가 아닌 뒤 괄호)는 출처로 보지 않는다
    q42 = "「이 경우 가맹계약을 해지하기 위해서는 가맹점사업자에게 2개월 이상의 유예기간을 두고」"
    assert q("이는 가맹사업법 제14조 제1항에 따른 절차이며, 계약서도 다음과 같이 정하고 있습니다.\n" + q42) == (True, F42)
    assert q(q42 + "(가맹사업법 제14조 제1항과 같은 취지입니다)") == (True, F42)
    # 재검수 R3: 약한 짝(위반한 조를 적은 같은 구절)의 조가 근거에 없으면 인용문은 그대로 원문 대조
    r3 = rows("귀 가맹점은 계약서 제15조의 지급 의무를 위반하였고, 이는 「가맹점사업자가 2회 이상 정기납입경비의 지급을 연체하는 경우」에 해당합니다.")
    assert r3[1] == ("quote", "가맹점사업자가 2회 이상 정기납입경비의 지급을 연체하는 경우", True, "외식업 표준가맹계약서 제32조"), r3
    # 재검수 R6: 가맹사업법 약칭
    assert rows("가맹거래법 제14조, 가맹법 제14조 제1항", law) == [("article", "가맹사업법 제14조", True, L14)]
    print("자체 점검 통과")
