"""대화 기록(메신저 txt·캡처·통화 녹음) → 사실관계·쟁점 정리.

누가 잘못했는지 판정하지 않는다. 본사 쪽 책임 소지는 경고로만 보여 주고 문서 작성은 막지 않는다.
Qwen이 근거로 든 대화 문장은 코드가 원문에서 찾아 확인한다(지어낸 인용 표시).
"""
import base64
import json
import os
import re
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from openai import APIError, OpenAI

import letter

load_dotenv()

OCR_MODEL = "qwen-vl-ocr-2025-11-20"  # 12-10 시험: qwen3-vl-plus는 문장을 바꿔 써서 원문 인용 검증에 못 씀
ASR_MODEL = "qwen3-asr-flash"
IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
AUDIO_EXT = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ponytail: 짧은 통화(수 분)만. 긴 녹음은 파일 업로드형 비동기 ASR로 바꿀 것
MAX_CHARS = 12000

_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[이메일]"),
    (re.compile(r"(?<!\d)\d{6}[ \t.\-–—]*[1-4]\d{6}(?!\d)"), "[주민번호]"),
    (re.compile(r"(?<!\d)\d{6}[ \t.\-–—]*[5-8]\d{6}(?!\d)"), "[외국인등록번호]"),
    (re.compile(r"(?<!\d)(?:(?:\+82[ \t.-]*|82[ \t.-]+)(?:\(0\)[ \t.-]*|0)?(?:2|[1-9]\d)"
                r"|\(0(?:2|[1-9]\d)\)|0(?:2|[1-9]\d)\)?)[ \t.\-–—]*\d{3,4}[ \t.\-–—]*\d{4}(?!\d)"),
     "[전화번호]"),
]
_MESSAGE_PREFIX = re.compile(r"(?m)^[ \t]*(?:\[[^\]\r\n]+\][ \t]*(?:[^:\r\n]{1,30}:[ \t]*)?|[^:\r\n]{1,30}:[ \t]*)")
_SENTENCE_END = re.compile(r"(?<!\d)\.|\.(?!\d)|[!?…]+|\r?\n[ \t]*\r?\n")

PROMPT = """너는 프랜차이즈 본사 가맹관리 담당자를 돕는다. 아래 [대화]는 본사 직원과 가맹점주가 나눈 메신저·통화 기록이다.
누가 잘못했는지 판정하지 말고, 대화에 나온 사실만 정리하라. 대화에 없는 사실을 지어내지 마라.
JSON 객체 하나로만 답하라. 키:
- "summary": 문서 작성용 상황 요약 3~5문장. 날짜·금액·횟수·통지 방법(등기 공문, 문자 등)을 대화 그대로 넣는다. 가맹점은 "△△점"으로 쓴다.
- "timeline": [{"date": "YYYY-MM-DD 또는 대화에 적힌 그대로", "event": "한 줄"}] 시간순.
- "hq_risks": 본사가 계약·법상 의무를 지키지 않았을 수 있는 정황(예: 예고 없는 공급 중단, 구두로만 한 통지, 부당한 요구). [{"issue": "한 줄", "quote": "근거 대화 문장"}]
- "franchisee_issues": 점주의 의무 위반 정황(예: 로열티 연체, 영업 기준 위반). [{"issue": "한 줄", "quote": "근거 대화 문장"}]
- "doc_type": 다음 중 가장 알맞은 문서 하나: 시정요구, 경고, 해지 통보, 점주 문의 답변, 정책 안내문
- "notice_count": 본사가 '시정하지 않으면 해지'를 예고하며 서면(등기·공문)으로 보낸 시정요구 횟수. 문자·구두 독촉은 세지 않는다. 없으면 0.
- "first_notice_date": 그 첫 서면 시정요구를 보낸 날짜 "YYYY-MM-DD". 없거나 모르면 "".
quote는 [대화]의 근거 문장을 끝까지 그대로 복사한다(시각·이름 빼고 내용 부분만). 부정 표현을 포함해 뜻이 바뀌지 않게 복사한다. 정황이 없으면 빈 목록.
대화에 날짜가 없으면 date는 "날짜 미상"으로 쓰고 날짜를 지어내지 마라. 화자 표시가 없는 통화 받아쓰기는 말 내용으로 화자를 짐작하되 확실하지 않으면 그렇게 적어라.
반드시 이 틀의 JSON 객체로 답하라(배열 금지): {"summary": "", "timeline": [], "hq_risks": [], "franchisee_issues": [], "doc_type": "", "notice_count": 0, "first_notice_date": ""}"""


def mask_pii(text: str) -> str:
    for pat, rep in _PII:
        text = pat.sub(rep, text)
    return text


def _client() -> tuple[OpenAI, str]:
    key, base_url = os.environ.get("QWEN_API_KEY"), os.environ.get("QWEN_BASE_URL")
    if not key or not base_url:
        raise RuntimeError("QWEN_API_KEY·QWEN_BASE_URL 환경변수가 없습니다.")
    return OpenAI(api_key=key, base_url=base_url, timeout=120, max_retries=1), key


def _call(**kw) -> str:
    client, key = _client()
    try:
        resp = client.chat.completions.create(**kw)
    except APIError as e:
        raise RuntimeError(f"Qwen 호출 실패({kw['model']}, {type(e).__name__}): {str(e).replace(key, '***')}") from e
    text = (resp.choices[0].message.content or "").strip() if resp.choices else ""
    if not text:
        raise RuntimeError(f"Qwen 응답이 비어 있습니다({kw['model']}).")
    return text


def to_text(name: str, data: bytes) -> tuple[str, str]:
    """업로드 파일 → (대화 원문, 쓴 방법). txt는 그대로, 캡처는 OCR, 녹음은 ASR."""
    ext = Path(name).suffix.lower()
    if ext == ".txt":
        encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp949")
        for encoding in encodings:
            try:
                return data.decode(encoding), "txt"
            except UnicodeDecodeError:
                continue
        raise RuntimeError("텍스트 파일을 읽을 수 없습니다. UTF-8, CP949 또는 BOM이 있는 UTF-16으로 저장해 주세요.")
    url = lambda mime: f"data:{mime};base64,{base64.b64encode(data).decode()}"
    if ext in IMAGE_EXT:
        return _call(model=OCR_MODEL, messages=[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url(IMAGE_EXT[ext])}},
            {"type": "text", "text": "이 메신저 캡처의 대화를 한 줄에 한 메시지씩 '[시각] 발신자: 내용' 형식으로 "
                                     "보이는 글자 그대로 옮겨 적어라. 다른 말은 쓰지 마라."}]}]), f"캡처 OCR({OCR_MODEL})"
    if ext in AUDIO_EXT:
        if len(data) > MAX_AUDIO_BYTES:
            raise RuntimeError("녹음 파일이 10MB를 넘습니다. 짧게 잘라서 올리세요.")
        return _call(model=ASR_MODEL, messages=[{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": url(AUDIO_EXT[ext])}}]}],
            extra_body={"asr_options": {"language": "ko", "enable_itn": False}}), f"통화 받아쓰기({ASR_MODEL})"
    raise RuntimeError(f"지원하지 않는 파일 형식입니다: {ext}")


def _norm(s: str) -> str:
    compact = re.sub(r"\s+", "", s)
    # 숫자 사이의 소수점과 쉼표는 원문 수치의 일부다.
    return re.sub(r"(?<!\d)[.,]|[.,](?!\d)|[\"'“”‘’!?…~]", "", compact)


def _check_quotes(items, transcript: str) -> list[dict]:
    """메시지 안의 줄바꿈을 허용하고 문장 끝까지 이어지는 인용을 확인한다."""
    sentences = [_norm(sentence) for message in _MESSAGE_PREFIX.split(transcript)
                 for sentence in _SENTENCE_END.split(message)]
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and str(it.get("issue", "")).strip():
            q = str(it.get("quote", "")).strip()
            normalized = _norm(q)
            out.append({"issue": str(it["issue"]).strip(), "quote": q,
                        "found": len(normalized) >= 4 and any(s.endswith(normalized) for s in sentences)})
    return out


def analyze(transcript: str, today: date) -> dict:
    """대화 원문 → 요약·타임라인·쟁점(인용 확인)·추천 문서·해지 점검 입력값."""
    transcript = mask_pii(transcript).strip()
    if not transcript:
        raise RuntimeError("대화 내용이 비어 있습니다.")
    truncated = len(transcript) > MAX_CHARS
    transcript = transcript[-MAX_CHARS:]
    for _ in range(2):
        raw = _call(model=letter.MODEL, temperature=0, response_format={"type": "json_object"},
                    extra_body={"enable_thinking": False},
                    messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": f"[대화]\n{transcript}"}])
        try:
            j = json.loads(raw)
        except ValueError:
            j = None
        if isinstance(j, list) and len(j) == 1:
            j = j[0]  # Qwen이 분석 객체 하나를 배열로 감싸 반환하는 경우도 읽는다.
        if isinstance(j, dict) and "summary" in j:
            break
    else:
        raise RuntimeError("Qwen 분석 결과를 읽지 못했습니다. 다시 시도하세요.")
    count = j.get("notice_count")
    count = max(0, min(10, count)) if type(count) is int else 0
    first = None
    date_text = str(j.get("first_notice_date", "")).strip()
    if count and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date_text):
        try:
            candidate = date.fromisoformat(date_text)
            if candidate <= today:
                first = candidate
        except ValueError:
            pass
    summary = j["summary"]
    return {
        "transcript": transcript,
        "truncated": truncated,
        "summary": summary.strip()[:2000] if isinstance(summary, str) else "",
        "timeline": [t for t in j.get("timeline") or [] if isinstance(t, dict)],
        "hq_risks": _check_quotes(j.get("hq_risks"), transcript),
        "franchisee_issues": _check_quotes(j.get("franchisee_issues"), transcript),
        "doc_type": j.get("doc_type") if j.get("doc_type") in letter.DOC_TYPES else None,
        "notice_count": count,
        "first_date": first,
    }


if __name__ == "__main__":
    from unittest.mock import patch

    assert mask_pii("연락처 010-1234-5678, a.b@x.co.kr, 900101-1234567") == "연락처 [전화번호], [이메일], [주민번호]"
    assert mask_pii("+82 10-1234-5678, (02) 123-4567, 01012345678@example.test") == "[전화번호], [전화번호], [이메일]"
    assert mask_pii("010)1234-5678, 82 10 1234 5678, 900101-5234567") == "[전화번호], [전화번호], [외국인등록번호]"
    for encoding in ("utf-8-sig", "cp949", "utf-16"):
        assert to_text("sample.txt", "가상 대화".encode(encoding)) == ("가상 대화", "txt")
    t = "[11-03] 본사: 10월분 로열티가 아직 입금되지 않았습니다.\n[12-01] 점주: 소스 공급을 끊었잖아요!"
    r = _check_quotes([{"issue": "연체", "quote": "10월분 로열티가 아직  입금되지 않았습니다"},
                       {"issue": "지어냄", "quote": "로열티를 면제해 주겠다"},
                       {"issue": "빈 인용", "quote": ""},
                       {"issue": "짧은 인용", "quote": "아직"},
                       {"issue": "줄을 합친 인용", "quote": "입금되지 않았습니다 [12-01] 점주: 소스 공급을"},
                       "잘못된 항목"], t)
    assert [x["found"] for x in r] == [True, False, False, False, False], r
    t = "[11-03] 본사: 소스 공급을\n끊은 적은 없습니다. 1.5일 뒤 1,500원을 받았습니다."
    quotes = ["소스 공급을 끊은 적은 없습니다", "소스 공급을 끊은", "1.5일 뒤 1,500원을 받았습니다",
              "15일 뒤 1,500원을 받았습니다", "1.5일 뒤 1500원을 받았습니다"]
    r = _check_quotes([{"issue": "인용 점검", "quote": q} for q in quotes], t)
    assert [x["found"] for x in r] == [True, False, True, False, False], r
    latest = "[12-01] 점주: 등기 공문을 오늘 받았습니다."
    with patch("__main__._call", return_value='[{"summary": null}]') as call:
        result = analyze("이전 내용\n" + "가" * MAX_CHARS + "\n" + latest, date(2026, 12, 10))
    assert result["truncated"] and result["summary"] == "" and len(result["transcript"]) == MAX_CHARS
    assert result["transcript"].endswith(latest) and "이전 내용" not in call.call_args.kwargs["messages"][-1]["content"]
    print("자체 점검 통과")
