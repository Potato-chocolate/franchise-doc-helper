"""본사 가맹관리 문서 도우미 — Streamlit 화면.

실행: streamlit run app.py
흐름: 입력 → AutoRAG Agent Lite 검색(rag) → Qwen 초안(letter) → 인용 검증(verify)
      → (선택) AutoRAG Agent 루프 검토 → 에이전트 근거까지 넣어 다시 쓰기.
화면 상태는 전부 st.session_state에 두고, 버튼 처리는 계산·저장 뒤 st.rerun()으로 다시 그린다.
"""
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import streamlit as st

import chat
import letter
import rag
import verify

st.set_page_config(page_title="본사 가맹관리 문서 도우미", layout="wide")

NOTICE_TYPES = ("시정요구", "경고", "해지 통보")  # 가맹사업법도 함께 검색하는 문서 종류

ss = st.session_state
ss.setdefault("draft", None)
ss.setdefault("agent", None)
ss.setdefault("rag_log", [])
ss.setdefault("qwen_log", [])
ss.setdefault("chat", None)


def esc(s: str) -> str:
    """st.markdown에 원문을 넣을 때 마크다운 기호를 글자 그대로 보이게 한다."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|>~<$])", r"\\\1", str(s))


def mask(s: str) -> str:
    """오류 문구에 섞일 수 있는 API 키·Base URL을 가린다."""
    for name in ("QWEN_API_KEY", "QWEN_BASE_URL"):
        v = os.environ.get(name)
        if v:
            s = s.replace(v, "***")
    return s


def now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def merge(*lists) -> list[dict]:
    """hit 목록들을 합치고 source 기준으로 중복을 지운다(앞쪽 우선)."""
    out, seen = [], set()
    for h in (h for lst in lists for h in lst):
        if h and h["source"] not in seen:
            seen.add(h["source"])
            out.append(h)
    return out


def search_plan(industry: str, doc_type: str) -> list[tuple[str, int]]:
    plan = [(rag.contract_scope(industry), 5)]
    if doc_type in NOTICE_TYPES:
        plan.append((rag.LAW_SCOPE, 3))
    # 시행령의 즉시 해지 단서는 검색 대신 제15조를 고정으로 넣는다(make_draft). 검색하면 무관한 조만 나왔다.
    return plan


def cited_keys(checks: list[dict], hits: list[dict]) -> set[tuple[str, str]]:
    """초안이 인용한 근거 조항의 (문서, 조) 집합. 인용 검증이 맞춘 문서·조만 센다(법 제14조 ≠ 계약서 제14조)."""
    wheres = {c["where"] for c in checks if c["kind"] == "article" and c["ok"]}
    return {(h["doc"], h["article"]) for h in hits if f"{h['doc_label']} {h['article']}".strip() in wheres}


def log_rag(kind, scope, command="", elapsed=None, titles=(), cache=False, error=None):
    ss.rag_log.append({"time": now(), "kind": kind, "command": command, "scope": scope,
                       "elapsed": elapsed, "titles": list(titles), "cache": cache, "error": error})


def log_qwen(doc_type, out=None, error=None):
    ss.qwen_log.append({"time": now(), "doc_type": (out or {}).get("doc_type_used", doc_type),
                        "model": letter.MODEL if out is None else out["model"],
                        "tokens": out and out["tokens"], "elapsed": out and out["elapsed"], "error": error})


@st.cache_data(show_spinner=False)
def cached_search(situation: str, scopes: tuple, top_ks: tuple) -> dict:
    """(상황, scope들, top_k들) → {scope: {"hits", "elapsed", "ran_at"}}. scope별 검색을 동시에 돌린다.
    스레드 안에서는 st를 부르지 않는다. ran_at으로 화면이 캐시 적중을 알아낸다."""
    def one(scope, k):
        t = time.time()
        hits = rag.search(situation, scope, k)
        return {"hits": hits, "elapsed": time.time() - t, "ran_at": t}

    with ThreadPoolExecutor(len(scopes)) as ex:
        futures = [ex.submit(one, s, k) for s, k in zip(scopes, top_ks)]
        return {s: f.result() for s, f in zip(scopes, futures)}


@st.cache_data(show_spinner=False)
def cached_agent(query: str, scope: str) -> dict:
    """에이전트 검토를 (질의, scope)로 캐시한다.
    진행 표시 칸은 반드시 이 함수 안에서 만든다. 캐시 적중 때 Streamlit이 함수 안의 화면 호출을 재생하는데,
    바깥에서 만든 칸을 갱신했으면 CacheReplayClosureError가 난다(12-10 실험으로 확인)."""
    started = time.time()
    line, done_box = st.empty(), st.empty()
    steps = []

    def on_progress(text):
        # text는 누적형: 앞 문구로 시작하면 같은 단계 갱신(같은 줄 교체), 아니면 새 단계.
        if steps and text.startswith(steps[-1]):
            steps[-1] = text
        elif text:
            steps.append(text)
            done_box.markdown("\n".join(f"{i}. {esc(s)}" for i, s in enumerate(steps[:-1], 1)))
        line.info(f"에이전트 진행: {text}")

    res = rag.agent_review(query, scope, on_progress)
    return {**res, "ran_at": started}


def run_chat(up, pasted: str):
    """대화 기록 분석: 파일이면 글로 옮기고(txt 그대로·캡처 OCR·녹음 ASR) Qwen이 사실·쟁점을 정리한다."""
    started, how = time.time(), "붙여넣기"
    try:
        with st.spinner("대화를 읽고 사실관계·쟁점을 정리하는 중…"):
            text, how = chat.to_text(up.name, up.getvalue()) if up else (pasted, how)
            ss.chat = {**chat.analyze(text, date.today()), "how": how}
    except Exception as e:  # noqa: BLE001 — 화면에 원인을 보이고 멈추지 않는다
        ss.qwen_log.append({"time": now(), "doc_type": f"대화 분석({how})", "model": letter.MODEL,
                            "tokens": None, "elapsed": None, "error": mask(str(e))})
        st.error(f"대화 분석 실패: {mask(str(e))}")
        return
    ss.qwen_log.append({"time": now(), "doc_type": f"대화 분석({how})", "model": letter.MODEL,
                        "tokens": None, "elapsed": time.time() - started, "error": None})
    st.rerun()


def apply_chat():
    """분석 결과를 입력 칸에 채운다(버튼 콜백 — 위젯이 그려지기 전에 실행돼야 값이 들어간다)."""
    c = ss.chat
    ss.situation = c["summary"][:2000]
    if c["doc_type"]:
        ss.doc_type = c["doc_type"]
    ss.termination_notice = c["notice_count"], c["first_date"]
    ss.notice_count, ss.first_date = ss.termination_notice
    ss.chat_dispatch_date = c["first_date"]
    ss.chat_applied_risk_count = len(c["hq_risks"])


def issue_lines(items) -> str:
    return "\n".join(f"- {esc(r['issue'])}  \n  └ “{esc(r['quote'])}” "
                     + ("✅ 대화 원문 확인" if r["found"] else "❓ 대화 원문 확인 필요 — 문장 끝까지 대조하세요") for r in items)


def make_draft(inp: dict):
    """① 빠른 초안: Lite 검색(동시) → (해지 통보면 고정 조항·절차 점검) → Qwen 초안 → 인용 검증."""
    industry, doc_type, situation = inp["industry"], inp["doc_type"], inp["situation"].strip()
    if not situation:
        st.error("상황을 입력하세요.")
        return
    termination = None
    if doc_type == "해지 통보":
        termination = verify.check_termination(inp["notice_count"], inp["first_date"], date.today())
        if inp["first_date"] and inp["first_date"] > date.today():
            st.error("**첫 통지일이 오늘보다 뒤입니다. 날짜를 확인하세요.**")
            return
        if not termination["ok"] and termination["next_round"] == 0 and inp["first_date"] is None:
            st.error("**첫 통지일을 입력하세요** — 통지가 2회 이상이면 첫 통지일로 2개월 유예기간을 계산합니다.")
            return
        if not termination["ok"] and termination["next_round"] == 0:
            # 서면 통지는 이미 2회 이상이라 시정요구를 더 쓸 일이 없다. 해지 통보도 아직 무효 위험.
            st.error("**가맹사업법 제14조 해지 절차 미충족 — 지금 해지하면 무효 위험. 시정요구는 이미 2회 이상이므로 "
                     "추가 문서 없이 기다리세요.**\n" + "\n".join(f"- {esc(i)}" for i in termination["issues"]))
            return
    plan = search_plan(industry, doc_type)
    scopes, top_ks = tuple(s for s, _ in plan), tuple(k for _, k in plan)
    t0 = time.time()
    with st.spinner(f"AutoRAG Agent Lite 검색 중 — scope {len(scopes)}개 동시 실행(약 1분)"):
        try:
            res = cached_search(situation, scopes, top_ks)
        except Exception as e:
            msg = mask(f"{e}")
            log_rag("Lite 검색", ", ".join(scopes), error=msg)
            st.error(f"AutoRAG 검색 실패: {msg}")
            return
    found = []
    for s, k in plan:
        r = res[s]
        log_rag("Lite 검색", s, rag.lite_command(situation, s, k), r["elapsed"],
                [h["title"] for h in r["hits"]], cache=r["ran_at"] < t0)
        found += r["hits"]

    want = []
    if doc_type in ("시정요구", "해지 통보"):  # 해지·시정이면 법 제14조·계약서 해지 조항을 항상 근거에
        want = [rag.article_hit(rag.LAW_DOC, "제14조"),
                rag.article_hit(rag.contract_doc(industry), rag.TERMINATION_ARTICLES[industry])]
    if doc_type == "해지 통보":
        # 법 제14조 ① 단서의 "대통령령이 정하는 경우"(즉시 해지 사유) = 시행령 제15조
        want.append(rag.article_hit(rag.DECREE_DOC, "제15조"))
    fixed = [h for h in want if h]
    pre_warn = []  # 초안 warnings에 넣어 다시 그린 화면에도 남긴다
    if len(fixed) < len(want):
        pre_warn.append("항상 넣는 근거 조항 파일 일부를 찾지 못해 근거에서 빠졌습니다(AUTORAG_TOOLS_DIR 확인).")
        st.warning(pre_warn[0])
    if not found and not fixed:
        st.warning("검색 결과 없음 — 상황을 더 구체적으로 적어 주세요. Qwen은 호출하지 않았습니다.")
        return
    hits = merge(fixed, found)  # 고정 조항을 앞에: 근거 블록 길이 상한에 걸려도 빠지지 않게
    extra = {"franchisor": inp["franchisor"], "franchisee": inp["franchisee"],
             "industry": industry, "termination": termination}
    with st.spinner(f"Qwen({letter.MODEL})이 초안을 쓰는 중…"):
        try:
            out = letter.write(doc_type, situation, hits, extra)
        except Exception as e:
            msg = mask(f"{e}")
            log_qwen(doc_type, error=msg)
            st.error(f"Qwen 초안 작성 실패: {msg}")
            return
    log_qwen(doc_type, out)
    ss.draft = {**inp, "situation": situation, "inputs": dict(inp), "extra": extra, "termination": termination,
                "hits": hits, "fixed_sources": {h["source"] for h in fixed}, "agent_sources": set(),
                "doc_type_used": out.get("doc_type_used", doc_type), "warnings": pre_warn + out.get("warnings", []), "text": out["text"], "model": out["model"], "tokens": out["tokens"], "elapsed": out["elapsed"],
                "checks": verify.check_citations(out["text"], hits), "with_agent": False}
    ss.agent = None
    st.rerun()


def run_agent(d: dict):
    """② 에이전트 검토: 초안이 인용한 조 번호를 질의에 넣어 AutoRAG Agent 루프로 재확인."""
    # 조 번호만 넘기면 법 제14조를 계약서 제14조로 오해한다(12-10 실측). 문서명을 붙여 넘긴다.
    cited = list(dict.fromkeys(c["where"] or c["value"] for c in d["checks"] if c["kind"] == "article"))
    scope = rag.contract_scope(d["industry"])
    query = (f"{d['situation']} 초안이 인용한 조항: {', '.join(cited) or '없음'}. "
             f"검색 범위는 {rag.DOC_LABELS[rag.contract_doc(d['industry'])]}이다(법령 조항은 범위 밖이니 판단하지 마라). "
             "계약서 조항 인용이 맞는지 확인하고 빠진 계약서 근거 조항이 있으면 찾아라.")
    st.caption("AutoRAG Agent 루프 실행 중 — 2~3분 걸립니다. 끝날 때까지 다른 입력·버튼을 건드리지 마세요(검토가 중단됩니다).")
    t0 = time.time()
    try:
        res = cached_agent(query, scope)
    except Exception as e:
        msg = mask(f"{e}")
        log_rag("에이전트 루프", scope, error=msg)
        st.error(f"에이전트 검토 실패: {msg}")
        return
    cache = res["ran_at"] < t0
    failed = res["answer"].startswith("(에이전트가 오류로")
    if failed:
        cached_agent.clear()  # 오류로 끝난 실행은 캐시에 남기지 않는다
    log_rag("에이전트 루프" + (" (오류 종료)" if failed else ""), scope, mask(res["command"]), res["elapsed"],
            [h["title"] for h in res["results"]], cache=cache)
    ss.agent = {**res, "query": query, "scope": scope, "cache": cache}
    st.rerun()


def rewrite_with_agent(d: dict, a: dict):
    """에이전트가 찾은 조항을 근거에 합쳐 같은 입력으로 초안을 다시 쓴다."""
    hits = merge(d["hits"], a["results"])
    with st.spinner(f"Qwen({letter.MODEL})이 에이전트 근거까지 넣어 다시 쓰는 중…"):
        try:
            out = letter.write(d["doc_type"], d["situation"], hits, d["extra"])
        except Exception as e:
            msg = mask(f"{e}")
            log_qwen(d["doc_type"], error=msg)
            st.error(f"Qwen 초안 작성 실패: {msg}")
            return
    log_qwen(d["doc_type"], out)
    ss.draft = {**d, "hits": hits, "agent_sources": {h["source"] for h in a["results"]},
                "doc_type_used": out.get("doc_type_used", d["doc_type"]), "warnings": out.get("warnings", []), "text": out["text"], "model": out["model"], "tokens": out["tokens"], "elapsed": out["elapsed"],
                "checks": verify.check_citations(out["text"], hits), "with_agent": True}
    st.rerun()


# ── 입력 ─────────────────────────────────────────────
st.title("본사 가맹관리 문서 도우미")
st.caption("상황을 적으면 AutoRAG Agent가 표준가맹계약서·가맹사업법에서 근거 조항을 찾고, "
           "Qwen이 조 번호와 원문을 인용한 문서 초안을 씁니다.")

with st.expander("대화 기록으로 상황 채우기 — 메신저 txt·캡처, 통화 녹음 (선택)", expanded=ss.chat is not None):
    st.caption("Qwen이 대화에서 사실관계와 쟁점을 정리해 아래 입력 칸을 채웁니다. 누가 잘못했는지 판정하지 않으며, "
               "본사 쪽 책임 소지가 보이면 경고만 하고 작성은 막지 않습니다. 전화번호·이메일·주민번호·외국인등록번호는 분석 전에 가립니다 "
               "(캡처·녹음은 글로 옮기는 단계에서 원본이 Qwen에 전송됨). 통화 녹음은 상대방 동의를 확인하고 쓰세요.")
    up = st.file_uploader("대화 파일", type=["txt", "png", "jpg", "jpeg", "wav", "mp3", "m4a"], key="chat_file")
    pasted = st.text_area("또는 대화 붙여넣기", key="chat_paste", height=90)
    if st.button("대화 분석", key="btn_chat"):
        ss.chat = None
        if up and pasted.strip():
            st.error("파일 업로드와 붙여넣기 중 하나만 남겨 주세요.")
        elif not (up or pasted.strip()):
            st.error("대화 파일을 올리거나 대화 내용을 붙여넣어 주세요.")
        else:
            run_chat(up, pasted)
    cr = ss.chat
    if cr:
        st.markdown(f"**분석 결과** · {esc(cr['how'])}")
        if cr["truncated"]:
            st.warning(f"대화 앞부분을 잘라냈습니다. 마지막 {chat.MAX_CHARS:,}자만 분석했습니다.")
        if cr["hq_risks"]:
            st.error(f"**⚠ 본사 쪽 책임 소지 {len(cr['hq_risks'])}건 — 점주가 이 점을 들어 다툴 수 있습니다. "
                     f"문서를 보내기 전에 사실부터 확인하세요.**\n\n{issue_lines(cr['hq_risks'])}\n\n"
                     "먼저 검토할 문서: **점주 문의 답변**(사실 확인·해명) 또는 내부 보고. 자동 분석이며 법률 판단이 아닙니다.")
        if cr["franchisee_issues"]:
            st.info(f"**점주 쪽 의무 위반 정황 {len(cr['franchisee_issues'])}건**\n\n{issue_lines(cr['franchisee_issues'])}")
        if not (cr["hq_risks"] or cr["franchisee_issues"]):
            st.info("대화에서 뚜렷한 쟁점을 찾지 못했습니다.")
        st.markdown("**채울 내용** — 상황: " + esc(cr["summary"] or "(요약 없음)"))
        st.caption(f"추천 문서: {cr['doc_type'] or '판단 못 함(현재 선택 유지)'} · 해지 예고 서면 시정요구 "
                   f"{cr['notice_count']}회" + (f" · 첫 통지 발송일 {cr['first_date']}" if cr["first_date"] else ""))
        with st.expander(f"타임라인 {len(cr['timeline'])}건 · 대화 원문(개인정보 가림)"):
            st.markdown("\n".join(f"- {esc(t.get('date', ''))} — {esc(t.get('event', ''))}" for t in cr["timeline"])
                        or "(타임라인 없음)")
            st.code(cr["transcript"], language=None, wrap_lines=True)
        st.button("위 경고를 확인했습니다 — 입력 칸에 채우기" if cr["hq_risks"] else "입력 칸에 채우기",
                  type="secondary" if cr["hq_risks"] else "primary", on_click=apply_chat, key="btn_apply_chat",
                  disabled=not cr["summary"])

c1, c2 = st.columns(2)
industry = c1.selectbox("업종", list(rag.INDUSTRIES), index=0, key="industry")
doc_type = c2.selectbox("문서 종류", letter.DOC_TYPES, key="doc_type")
situation = st.text_area("상황", key="situation", height=120, max_chars=2000,
                         placeholder="예: △△점이 로열티를 3개월 연체했고 독촉 공문을 1회 보냈습니다. 이번 주에 바로 계약을 해지하고 싶습니다.")
c3, c4 = st.columns(2)
franchisor = c3.text_input("본부명", "○○푸드 주식회사", key="franchisor")
franchisee = c4.text_input("가맹점명", "△△점", key="franchisee")
notice_count, first_date = 0, None
if doc_type == "해지 통보":
    c5, c6 = st.columns(2)
    saved_count, saved_date = ss.get("termination_notice", (0, None))
    ss.setdefault("notice_count", saved_count)
    ss.setdefault("first_date", saved_date)
    notice_count = c5.number_input("해지 예고를 담아 보낸 서면 시정요구 횟수", 0, 10, key="notice_count")
    first_date = c6.date_input("첫 통지일(점포 도달일)", value=None, disabled=notice_count == 0, key="first_date")
    ss.termination_notice = notice_count, first_date
    if notice_count == 0:
        first_date = None
    if first_date and first_date == ss.get("chat_dispatch_date"):
        c6.warning("대화 분석에서 채운 날짜는 발송일입니다. 실제 점포 도달일을 확인해 이 칸을 고쳐 주세요.")
inp = {"industry": industry, "doc_type": doc_type, "situation": situation, "franchisor": franchisor,
       "franchisee": franchisee, "notice_count": int(notice_count), "first_date": first_date}

b1, b2 = st.columns(2)
quick = b1.button("빠른 초안 (Lite 검색 + Qwen)", type="primary", width="stretch", key="btn_quick")
agent_btn = b2.button("에이전트 검토 (AutoRAG Agent 루프, 2~3분)", disabled=ss.draft is None,
                      width="stretch", key="btn_agent")
if quick:
    make_draft(inp)
if agent_btn and ss.draft:
    run_agent(ss.draft)

# ── 초안·인용 검증·근거 ──────────────────────────────
d = ss.draft
if d:
    st.divider()
    if d["inputs"] != inp:
        st.warning("이전 입력 기준 초안입니다. 입력이 바뀌었으니 새로 만들려면 '빠른 초안'을 누르세요.")
    t = d["termination"]
    if t and not t["ok"]:
        lines = [f"**가맹사업법 제14조 해지 절차 미충족 — 지금 해지하면 무효 위험. "
                 f"대신 {t['next_round']}차 시정요구를 작성했습니다**"]
        lines += [f"- {esc(i)}" for i in t["issues"]]
        if d["notice_count"] >= 2 and t["earliest_date"]:
            lines.append(f"- 해지 가능 최초일: {t['earliest_date']}")
        elif t["earliest_date"] and t["earliest_date"] > date.today():
            lines.append(f"- 이번 시정요구까지 보내 서면 통지가 2회가 되고, {t['earliest_date']} 이후 시정 기한이 지나야 해지 가능")
        elif t["earliest_date"]:
            lines.append("- 이번 시정요구까지 보내 서면 통지가 2회가 되고, 이 시정요구에 적은 시정 기한이 지나야 해지 가능")
        else:
            lines.append("- 해지 가능 최초일: 서면 시정요구를 보낸 뒤 계산됩니다")
        st.error("\n".join(lines))
    elif t:
        st.success("가맹사업법 제14조 ① 해지 절차(2개월 이상 유예, 서면 2회 이상 통지) 점검 통과 — "
                   "마지막 시정요구에 적은 시정 기한이 지났는지도 확인하세요")

    if ss.get("chat_applied_risk_count"):
        st.warning(f"입력에 반영한 대화 분석에서 본사 쪽 책임 소지 {ss.chat_applied_risk_count}건이 나왔습니다 — "
                   "발송 전에 사실을 확인하세요.")

    left, right = st.columns([3, 2])
    with left:
        st.subheader(f"초안 — {d['doc_type_used']}" + (" (에이전트 근거 반영)" if d["with_agent"] else ""))
        tk = d["tokens"]
        st.caption(f"{d['model']} · 토큰 {tk['prompt']}+{tk['completion']}={tk['total']} · {d['elapsed']:.1f}초")
        for w in d.get("warnings", []):
            st.warning(w)
        st.code(d["text"], language=None, wrap_lines=True)

    with right:
        st.subheader("인용 검증")
        checks = d["checks"]
        arts = [c for c in checks if c["kind"] == "article"]
        quotes = [c for c in checks if c["kind"] == "quote"]
        if not checks:
            st.info("초안에서 조 번호·인용문을 찾지 못했습니다.")
        else:
            st.markdown(f"**조 번호 {sum(c['ok'] for c in arts)}/{len(arts)}, "
                        f"인용문 {sum(c['ok'] for c in quotes)}/{len(quotes)} 원문 일치**")
        for c in checks:
            value = f"**{esc(c['value'])}**" if c["kind"] == "article" else f"「{esc(c['value'])}」"
            where = (esc(c["where"]) if c["ok"] else f"**{esc(c['where'])} — 발송 전 확인**" if c["where"]
                     else "**검색된 원문에 없음 — 발송 전 확인**")
            label = "조 번호" if c["kind"] == "article" else "인용문"
            st.markdown(f"{'✅' if c['ok'] else '❌'} {label} {value} — {where}")

        st.subheader(f"근거 조항 ({len(d['hits'])})")
        for h in d["hits"]:
            if h["score"] is not None:
                tag = f"점수 {h['score']:.3f}"
            elif h["source"] in d["fixed_sources"]:
                tag = "항상 포함"
            elif h["source"] in d["agent_sources"]:
                tag = "에이전트"
            else:
                tag = "점수 없음"
            with st.expander(f"[{h['doc_label']}] {h['title']} ({tag})"):
                st.markdown(esc(h["text"]).replace("\n", "  \n"))
                st.caption(f"출처: {h['doc_label']} · {Path(h['source']).name}")

# ── 에이전트 검토 결과 ───────────────────────────────
a = ss.agent
if d and a:
    st.divider()
    st.subheader("에이전트 검토 결과 (AutoRAG Agent 루프)")
    st.caption(f"소요 {a['elapsed']:.0f}초" + (" (캐시)" if a["cache"] else "") + f" · scope {a['scope']}")
    with st.container(border=True):
        st.markdown(a["answer"] or "(답 없음)")
    st.markdown("**에이전트가 찾은 조항 — 초안 인용과 비교**")
    cited = cited_keys(d["checks"], d["hits"])
    if not a["results"]:
        st.caption("에이전트가 돌려준 조항 없음")
    for h in a["results"]:
        mark = "✅ 초안에도 있음" if (h["doc"], h["article"]) in cited else "⚠️ 초안에 없음 — 검토 필요"
        st.markdown(f"{mark} · {esc(h['doc_label'])} {esc(h['title'])}")
    with st.expander(f"에이전트 단계 {len(a['progress'])}개"):
        st.markdown("\n".join(f"{i}. {esc(s)}" for i, s in enumerate(a["progress"], 1)) or "(단계 기록 없음)")
    if st.button("에이전트 근거까지 넣어 초안 다시 쓰기", key="btn_rewrite", disabled=d["with_agent"]):
        rewrite_with_agent(d, a)

# ── 내려받기 ─────────────────────────────────────────
if d:
    st.divider()
    st.subheader("내려받기")
    c7, c8 = st.columns(2)
    sender_addr = c7.text_input(f"발신인 주소 ({d['franchisor']})", key="sender_addr")
    receiver = "전 가맹점주" if d["doc_type"] == "정책 안내문" else d["franchisee"]
    receiver_addr = c8.text_input(f"수신인 주소 ({receiver})", key="receiver_addr")
    certified = letter.as_certified(d["text"], {"name": d["franchisor"], "address": sender_addr},
                                    {"name": receiver, "address": receiver_addr})
    c9, c10 = st.columns(2)
    c9.download_button("내용증명 형식 (.txt)", certified, file_name=f"{d['doc_type_used']}_내용증명.txt",
                       mime="text/plain", width="stretch", key="dl_certified")
    c10.download_button("초안 원문 (.txt)", d["text"], file_name=f"{d['doc_type_used']}_초안.txt",
                        mime="text/plain", width="stretch", key="dl_draft")

# ── 로그 두 영역(사이드바, 맨 끝에서 그려 방금 쌓인 오류까지 보이게) ──
with st.sidebar:
    st.header("호출 로그")
    st.subheader("AutoRAG Agent 호출")
    if not ss.rag_log:
        st.caption("아직 호출 없음")
    for e in reversed(ss.rag_log):
        with st.container(border=True):
            head = f"**{e['time']} · {e['kind']}**"
            if e["error"]:
                st.markdown(f"{head} — 실패")
                st.error(e["error"])
                st.caption(f"scope {e['scope']}")
                continue
            st.markdown(f"{head} · {e['elapsed']:.1f}초" + (" **(캐시)**" if e["cache"] else ""))
            st.code(e["command"], language="bash", wrap_lines=True)
            st.caption(f"scope {e['scope']}")
            st.caption("찾은 조항: " + (", ".join(e["titles"]) or "없음"))

    st.subheader("Qwen API 호출")
    if not ss.qwen_log:
        st.caption("아직 호출 없음")
    for e in reversed(ss.qwen_log):
        with st.container(border=True):
            head = f"**{e['time']} · {e['model']}** · {e['doc_type']}"
            if e["error"]:
                st.markdown(f"{head} — 실패")
                st.error(e["error"])
                continue
            tk = e["tokens"]
            st.markdown(f"{head} · {e['elapsed']:.1f}초")
            if tk:
                st.caption(f"토큰 prompt {tk['prompt']} / completion {tk['completion']} / total {tk['total']}")

# ── 하단 고정 문구 ───────────────────────────────────
st.markdown(
    """<div style="height:3rem"></div>
<div style="position:fixed;left:0;right:0;bottom:0;z-index:1000;padding:.5rem;text-align:center;
background:#fff3cd;color:#664d03;border-top:1px solid #ffe69c;font-weight:600;">
AI 초안입니다. 발송 전 담당자·법무 검토가 필요합니다.</div>""",
    unsafe_allow_html=True,
)
