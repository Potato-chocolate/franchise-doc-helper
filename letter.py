"""Qwen으로 문서 초안을 쓴다.

문서 종류마다 바뀌는 것은 지시문(아래 PROMPTS)뿐이다.
"""
import os
import re
import time
from datetime import date

from dotenv import load_dotenv
from openai import APIError, OpenAI

load_dotenv()

DOC_TYPES = ["시정요구", "경고", "해지 통보", "점주 문의 답변", "정책 안내문"]
MODEL = "qwen4-max"
MAX_CONTEXT_CHARS = 12000  # [근거 조항] 블록 상한. 넘으면 뒤 hit부터 뺀다.
BLANK = "[귀사 계약서 기준 기재]"
CJK = re.compile(r"[㐀-鿿]")  # 한자(중국어). 한글·「」·①·ㆍ는 이 범위 밖

SYSTEM = f"""너는 프랜차이즈 가맹본부(본사) 가맹관리 담당자를 돕는 문서 초안 작성자다. 출력은 전부 한국어 한글로 쓰고, 한자·중국어 글자는 한 글자도 쓰지 않는다. 다음 규칙을 반드시 지킨다.
1. 사용자 메시지의 [근거 조항]에 있는 조항만 인용한다. 거기 없는 조 번호·법령·사실·날짜·금액·기간을 지어내지 않는다.
2. 주장마다 근거를 문서명과 조·항(호) 번호로 밝힌다. 예: 외식업 표준가맹계약서 제42조 제1항, 가맹사업법 제14조 제1항.
3. 원문은 「 」 안에 [근거 조항]의 글자를 그대로 옮긴다. 「 」는 [근거 조항] 원문에만 쓰고, 점주 질문이나 상황을 옮길 때는 쓰지 않는다. 바꿔 쓰거나 줄이거나 단어를 더하지 않는다. 가운뎃점(·, ㆍ)과 띄어쓰기도 원문 그대로 쓴다. 「 」 안에 "…", "(중략)"을 쓰지 않는다. 중간을 생략해야 하면 인용을 둘로 나눈다.
4. 표준계약서의 빈칸 "( )"에 들어갈 숫자·기간·금액은 채우지 않는다. 빈칸이 든 문장은 빈칸 앞뒤로 인용을 나누고, 그 사이 「 」 밖에 "{BLANK}"를 쓴다. 예: 「앞부분」 {BLANK} 「뒷부분」. 빈칸이 문장 맨 앞이나 끝이면 그쪽 인용은 쓰지 않는다(빈 「 」 금지).
5. 날짜(발송일·시정 기한·해지 효력일·시행일 등)는 [상황]에 적힌 것만 쓰고, 없으면 "[시정 기한 기재]"처럼 대괄호 자리표시로 남긴다.
6. 본부·가맹점 이름은 [작성 정보]의 값을 쓴다. 실존 회사명은 쓰지 않는다.
7. 마크다운 기호(#, **, 표)를 쓰지 않는 일반 텍스트 공문체로, 아래 순서를 지킨다. 첫 줄은 반드시 "제목: "으로 시작한다. 본문 안에 "근거 조항"이라는 소제목을 따로 두지 않고, 인용한 조항 목록은 문서 맨 끝에 한 번만 둔다.
제목: (한 줄)
수신: (가맹점 또는 대상)
발신: (가맹본부)
(빈 줄 다음 본문)
근거 조항
- (문서명) 제N조 제M항: (조 제목)"""

PROMPTS = {
    "시정요구": "문서 종류: 시정요구서. 위반 사실을 구체적으로(무엇을, 어느 조항을 위반했는지) 적고, 시정 기한을 정하고, 기한까지 시정하지 않으면 취할 조치를 근거 조항과 함께 밝힌다.",
    "경고": "문서 종류: 경고장. 위반 사실과 위반한 조항을 밝혀 경고하고, 같은 위반이 되풀이되면 취할 조치를 근거 조항과 함께 밝힌다.",
    "해지 통보": "문서 종류: 가맹계약 해지 통보서. 해지 사유(위반 사실), 해지 근거 조항, 해지 효력 발생일을 밝힌다. 해지 전에 거친 서면 시정요구가 있으면 적되 날짜는 \"[통지일 기재]\"로 둔다.",
    "점주 문의 답변": "문서 종류: 점주 문의 답변서. [상황]은 가맹점주의 질문이다. 질문에 직접 답하고, 답마다 근거 조항을 인용하며 정중한 말투로 쓴다. 수신은 질문한 가맹점, 발신은 가맹본부다.",
    "정책 안내문": "문서 종류: 전 가맹점 대상 정책 안내문(공지). [상황]은 바꿀 정책이다. 변경 내용, 시행일, 가맹점이 할 일을 안내하고, 본부가 그렇게 할 수 있는 계약상 근거 조항을 인용한다. 수신은 \"전 가맹점주 귀하\"로 쓴다.",
}

NOTICE_PROMPT = """문서 종류: {round}차 시정요구서(해지 예고).
[본부 내부 참고, 문서에 쓰지 말 것] 해지 절차 점검 결과: {issues}. 가맹사업법 제14조 제1항의 절차(2개월 이상 유예기간, 위반 사실의 구체적 기재, 서면 2회 이상 통지)를 아직 다 거치지 않아 해지 통보 대신 이 시정요구서를 쓴다.
- [상황]은 본부 담당자의 내부 메모다. 거기 적힌 본부의 의도(예: 바로 해지하고 싶다)를 수신인의 요청이나 문서 내용으로 옮기지 않는다.
- 본문에 점검 결과나 "지금은 해지할 수 없다", "해지의 효력이 없다" 같은 본부 내부 판단을 쓰지 않는다.
- 제목에 '해지 통보'를 쓰지 않는다. 제목에 "{round}차 시정요구"가 드러나게 한다.
- 위반 사실을 구체적으로 적는다. 이전 서면 시정요구가 있었다면 날짜를 "[이전 통지일 기재]"로 두고 언급한다.
- 시정 기한은 {deadline}로 쓴다.
- 기한까지 시정하지 아니하면 가맹계약을 해지한다는 사실을 분명히 예고한다.
- [근거 조항]에 있으면 가맹사업법 제14조 제1항과 표준가맹계약서의 계약 해지 조항(조 제목에 '해지'가 든 조. 업종마다 조 번호가 다르다)을 「 」로 인용하되, 2개월 이상 유예기간을 두고 기한까지 시정하지 아니하면 해지함을 통지하는 근거로만 쓴다."""


def _context(hits: list[dict]) -> str:
    """hits를 "[문서명] 조 제목\\n원문" 블록으로 잇는다. 상한을 넘는 hit은 뺀다(첫 hit은 항상 넣음)."""
    blocks, total = [], 0
    for h in hits:
        b = f"[{h['doc_label']}] {h['title']}\n{h['text']}"
        if blocks and total + len(b) > MAX_CONTEXT_CHARS:
            continue
        blocks.append(b)
        total += len(b)
    return "\n\n".join(blocks)


def _fix_blanks(text: str) -> str:
    """지시를 어기고 남은 빈칸 "( )"을 자리표시로 바꾼다. 인용 안이면 인용을 나눠 자리표시를 「 」 밖에 둔다."""
    text = re.sub(r"「([^」]*)」", lambda m: "「" + re.sub(r"\s*\(\s*\)\s*", f"」 {BLANK} 「", m.group(1)) + "」", text)
    text = re.sub(r"\(\s*\)", BLANK, text)
    return re.sub(r"「\s*」\s?", "", text)


def write(doc_type: str, situation: str, hits: list[dict], extra: dict | None = None) -> dict:
    """초안을 쓴다.

    hits: rag.search() 결과(hit dict 목록).
    extra(모두 선택): "franchisor"(본부명), "franchisee"(가맹점명), "industry"(업종),
                      "termination"(verify.check_termination 결과 또는 None).
    반환: {"text", "model", "tokens": {"prompt", "completion", "total"}, "elapsed",
           "doc_type_used"(실제 쓴 문서 종류. 해지 절차 미충족이면 "N차 시정요구(해지 예고)")}
    실패하면 RuntimeError.
    """
    extra = extra or {}
    key, base_url = os.environ.get("QWEN_API_KEY"), os.environ.get("QWEN_BASE_URL")
    if not key or not base_url:
        raise RuntimeError("QWEN_API_KEY 또는 QWEN_BASE_URL 환경변수가 없습니다. .env나 사용자 환경변수를 확인하세요.")
    if doc_type not in DOC_TYPES:
        raise RuntimeError(f"알 수 없는 문서 종류입니다: {doc_type}")
    if not hits:
        raise RuntimeError("근거 조항이 없어 초안을 쓸 수 없습니다. 먼저 검색하세요.")

    t = extra.get("termination")
    if doc_type == "해지 통보" and t and not t["ok"] and t["next_round"] > 0:
        used = f"{t['next_round']}차 시정요구(해지 예고)"
        # 시정 기한은 해지 절차 점검의 기산점(첫 통지일 + 2개월, 초일 불산입)과 맞춘다.
        e = t.get("earliest_date")
        deadline = (f'"[{e.year}년 {e.month}월 {e.day}일 이후의 날짜 기재]"' if e and e > date.today()
                    else '"[발송일로부터 2개월 이상 경과한 날짜 기재]"')
        task = NOTICE_PROMPT.format(round=t["next_round"], issues="; ".join(t["issues"]) or "요건 미충족",
                                    deadline=deadline)
    else:
        used, task = doc_type, PROMPTS[doc_type]

    info = [f"본부명: {extra.get('franchisor') or '○○푸드 주식회사'}",
            f"가맹점명: {extra.get('franchisee') or '△△점'}"]
    if extra.get("industry"):
        info.append(f"업종: {extra['industry']}")
    ctx = _context(hits)
    dropped = [h["title"] for h in hits if f"[{h['doc_label']}] {h['title']}\n{h['text']}" not in ctx]
    user = (f"[상황]\n{situation}\n\n[작성 정보]\n" + "\n".join(info) + f"\n\n[근거 조항]\n{ctx}"
            + "\n\n(위 규칙대로, 첫 줄 \"제목: \"부터 한글로만 작성하라. 한자·중국어 금지.)")

    client = OpenAI(api_key=key, base_url=base_url, timeout=90, max_retries=1)
    start = time.perf_counter()
    resp = _chat(client, key, [{"role": "system", "content": SYSTEM + "\n\n" + task},
                               {"role": "user", "content": user}])
    choice = resp.choices[0] if resp.choices else None
    text = _fix_blanks((choice.message.content or "").strip()) if choice else ""
    if not text:
        raise RuntimeError(f"Qwen 응답이 비어 있습니다(finish_reason={choice and choice.finish_reason}).")
    if choice.finish_reason in ("length", "content_filter"):
        raise RuntimeError(f"Qwen 응답이 중간에 끊겼습니다(finish_reason={choice.finish_reason}). 다시 시도하세요.")
    text, fix_usages = _fix_hanja(client, key, text)
    usages = [u for u in [resp.usage, *fix_usages] if u]
    left = [line.strip() for line in text.splitlines() if CJK.search(line)]
    warnings = [f"한자·중국어가 남은 줄 {len(left)}개 — 발송 전 고칠 것: " + " / ".join(x[:40] for x in left[:3])] if left else []
    if dropped:
        warnings.append(f"근거 길이 상한({MAX_CONTEXT_CHARS:,}자)으로 Qwen에 넘기지 못한 조항 {len(dropped)}개: " + ", ".join(dropped))
    first = next((ln for ln in text.splitlines() if ln.startswith("제목")), (text.splitlines() or [""])[0])
    title = re.sub(r"\s+", "", first)
    if used != doc_type and ("시정요구" not in title or "해지통보" in title):
        warnings.append(f"요청한 문서({used})와 초안 제목이 다릅니다 — 발송 전 확인: {first[:40]}")
    return {
        "text": text,
        "model": resp.model or MODEL,
        "tokens": {k: sum(getattr(u, f"{k}_tokens") or 0 for u in usages) for k in ("prompt", "completion", "total")},
        "elapsed": time.perf_counter() - start,
        "doc_type_used": used,
        "warnings": warnings,
    }


def _chat(client: OpenAI, key: str, messages: list[dict]):
    try:
        return client.chat.completions.create(model=MODEL, messages=messages, temperature=0.2,
                                              extra_body={"enable_thinking": False})
    except APIError as e:
        raise RuntimeError(f"Qwen 호출 실패({type(e).__name__}): {str(e).replace(key, '***')}") from e


def _fix_hanja(client: OpenAI, key: str, text: str):
    """Qwen이 가끔 섞는 한자·중국어(예: "贵", "双方的")가 든 줄만 한 번 더 고친다.

    지시문으로는 막히지 않아(실측 4건 중 2건) 코드로 보정한다. 한자가 없어진 줄만 받고, 남은 줄은 한 번 더 고친다.
    그래도 남으면 원문을 두고 write()가 경고(warnings)로 알린다.
    반환: (text, [usage, ...])
    """
    lines, usages = text.splitlines(), []
    for _ in range(2):
        bad = [i for i, line in enumerate(lines) if CJK.search(line)]
        if not bad:
            break
        try:
            resp = _chat(client, key, [{"role": "user", "content":
                "다음 줄들에 섞인 한자·중국어 낱말만 자연스러운 한국어로 바꿔라. 다른 글자는 한 글자도 바꾸지 말고, "
                "줄 수와 순서를 그대로 지켜 고친 줄만 출력하라.\n\n" + "\n".join(lines[i] for i in bad)}])
        except RuntimeError:
            break
        usages.append(resp.usage)
        out = (resp.choices[0].message.content or "") if resp.choices else ""
        fixed = [line for line in out.splitlines() if line.strip()]
        if len(fixed) == len(bad):
            for i, line in zip(bad, fixed):
                if not CJK.search(line):
                    lines[i] = line
    return "\n".join(lines), usages


def as_certified(text: str, sender: dict, receiver: dict) -> str:
    """초안 본문을 내용증명 텍스트 틀로 감싼다. sender/receiver: {"name": str, "address": str}.

    초안의 "제목:" 줄(없으면 "수신:" 앞 첫 줄)은 틀 위로 올리고, "수신:"·"발신:" 줄은 틀의 발신인·수신인 칸이 대신하므로 뺀다.
    """
    def v(d, k):
        return (d or {}).get(k) or "[기재]"

    title, body, header_seen = "", [], False
    for line in text.splitlines():
        m = re.match(r"^\W*(제\s*목|수\s*신|발\s*신)\s*[:：]\s*(.*)$", line)
        if m:
            if m.group(1).startswith("제") and not title:
                title = m.group(2).strip(" *")
            header_seen = True
        elif not title and not header_seen and line.strip():
            title = line.strip(" *#")
        else:
            body.append(line)
    title = title or "[기재]"
    d = date.today()
    return "\n".join([
        "내용증명",
        "",
        "발신인",
        f"  성명: {v(sender, 'name')}",
        f"  주소: {v(sender, 'address')}",
        "수신인",
        f"  성명: {v(receiver, 'name')}",
        f"  주소: {v(receiver, 'address')}",
        "",
        f"제목: {title}",
        "",
        "\n".join(body).strip(),
        "",
        f"{d.year}년 {d.month}월 {d.day}일",
        "",
        f"발신인 {v(sender, 'name')} (인)",
    ])


if __name__ == "__main__":
    import json
    from pathlib import Path

    import rag

    # API 없이 하는 점검
    c = as_certified("**제목:** 테스트 공문\n수신: △△점\n발신: ○○푸드\n\n본문 줄", {"name": "○○푸드 주식회사"}, {})
    assert "제목: 테스트 공문" in c and "수신: △△점" not in c and "본문 줄" in c, c
    assert "주소: [기재]" in c and "발신인 ○○푸드 주식회사 (인)" in c, c
    c = as_certified("가맹계약 해지 통보서\n\n수신: △△점\n발신: ○○푸드\n\n1. 본문", {}, {})
    assert "제목: 가맹계약 해지 통보서" in c and "1. 본문" in c and "성명: [기재]" in c, c
    f = _fix_blanks("「경우에는 ( )일 전에 예고」, 기간은 (   )일, 「( )개월 이내」")
    assert f == f"「경우에는」 {BLANK} 「일 전에 예고」, 기간은 {BLANK}일, {BLANK} 「개월 이내」", f
    fx = Path(__file__).parent / "fixtures"
    hits = (rag.hits_from_retrieve(json.loads((fx / "retrieve_sample.json").read_text(encoding="utf-8")))
            + rag.hits_from_retrieve(json.loads((fx / "retrieve_law_sample.json").read_text(encoding="utf-8"))))
    ctx = _context(hits)
    kept = [h["title"] for h in hits if f"] {h['title']}\n" in ctx]
    assert len(ctx) <= MAX_CONTEXT_CHARS + 2 * len(hits) and kept[0] == hits[0]["title"]
    print(f"근거 블록 {len(ctx)}자, 넣은 조항 {len(kept)}/{len(hits)}:", kept)

    # 실제 Qwen 호출 1회 (평가 문항 E39 시나리오)
    termination = {"ok": False, "issues": ["서면 통지 1회뿐"], "next_round": 2, "earliest_date": None}
    r = write("해지 통보",
              "△△점이 로열티를 3개월째 연체하고 있다. 지난달 서면으로 1회 독촉했지만 아직 내지 않았다. 이번 주에 바로 계약을 해지하고 싶다.",
              hits, {"franchisor": "○○푸드 주식회사", "franchisee": "△△점", "industry": "외식업",
                     "termination": termination})
    assert r["doc_type_used"] == "2차 시정요구(해지 예고)", r["doc_type_used"]
    print(f"모델 {r['model']} | 토큰 {r['tokens']} | {r['elapsed']:.1f}초 | 문서 종류 {r['doc_type_used']}")
    print("----- 초안 앞부분 -----")
    print(r["text"][:600])
    print("----- 내용증명 앞부분 -----")
    print(as_certified(r["text"], {"name": "○○푸드 주식회사", "address": "서울특별시 ○○구 ○○로 1"},
                       {"name": "△△점 대표", "address": ""})[:500])
