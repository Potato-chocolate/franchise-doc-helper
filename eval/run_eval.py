"""인용 정확도 평가: "Qwen 단독" vs "검색 + Qwen".

실행(저장소 루트, PowerShell. 키 값은 화면에 찍지 않는다):
    $env:QWEN_API_KEY=[Environment]::GetEnvironmentVariable('QWEN_API_KEY','User')
    $env:QWEN_BASE_URL=[Environment]::GetEnvironmentVariable('QWEN_BASE_URL','User')
    python eval/run_eval.py --stage all            # 50문항 전체 (검색만 약 30분: 건당 30~45초)
    python eval/run_eval.py --stage all --limit 2  # 앞 2문항만 시험

단계(--stage):
    retrieve  문항마다 rag.search(상황, 외식업 scope, 5) → eval/cache/retrieve.jsonl (순차, CPU 부하 때문)
    generate  조건 A(Qwen 단독)·B(검색 + Qwen) 초안 → eval/cache/gen_A.jsonl, gen_B.jsonl (동시 4개)
    score     채점 → eval/results.md, eval/results.json
    all       위 세 단계를 차례로
캐시에 성공으로 남은 문항은 건너뛴다. 중단 후 다시 실행하면 실패·미처리 문항만 이어서 한다.
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent))
import rag  # noqa: E402
import verify  # noqa: E402

load_dotenv()

CACHE = EVAL_DIR / "cache"
EVALSET = EVAL_DIR / "evalset-v1.jsonl"
MODEL = "qwen4-max"
INDUSTRY = "외식업"
TOP_K = 5
WORKERS = 4
CONDITIONS = {"A": "Qwen 단독", "B": "검색 + Qwen"}
INSTRUCTION = (
    "외식업 표준가맹계약서(공정위 2024.12 개정)를 근거로 아래 상황에 맞는 공문 초안을 400자 내외로 쓰고, "
    "근거 조·항 번호를 명시하고 원문을 「」로 그대로 인용하라."
)
ARTICLE_RE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
QUOTE_RE = re.compile(r"「[^」]*」|“[^”]*”")
LAW_BEFORE = re.compile(r"(법|법률|시행령)\s*[」』]?\s*$")  # 조 번호 바로 앞이 법령 이름
LIST_GAP = re.compile(r"(\s*(제\s*\d+\s*[항호]|\([^)]*\)|[①-⑳]))*\s*(,|및|와|과|·|또는)?\s*")  # 법령 조 목록의 이음


def load_cache(path: Path) -> dict:
    """id → 마지막 기록. 같은 id가 여러 번 있으면(실패 후 재시도) 마지막 줄이 이긴다."""
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return {r["id"]: r for r in rows}


def done_ids(path: Path) -> set:
    return {i for i, r in load_cache(path).items() if "error" not in r}


def append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def stage_retrieve(items: list[dict]) -> None:
    out = CACHE / "retrieve.jsonl"
    skip = done_ids(out)
    scope = rag.contract_scope(INDUSTRY)
    for it in items:
        if it["id"] in skip:
            continue
        t = time.time()
        try:
            hits = rag.search(it["scenario"], scope, TOP_K)
            row = {"id": it["id"], "hits": hits, "elapsed": round(time.time() - t, 1)}
            print(f"[retrieve] {it['id']} {row['elapsed']}초 {[h['article'] for h in hits]}", flush=True)
        except Exception as e:  # 실패 문항은 기록하고 다음 문항으로
            row = {"id": it["id"], "error": str(e)[:500], "elapsed": round(time.time() - t, 1)}
            print(f"[retrieve] {it['id']} 실패: {row['error']}", flush=True)
        append(out, row)


def prompt_for(cond: str, scenario: str, hits: list[dict] | None) -> str:
    if cond == "A":
        return f"{INSTRUCTION}\n\n[상황]\n{scenario}"
    evidence = "\n\n".join(f"[{h['doc_label']} {h['title']}]\n{h['text']}" for h in hits)
    return f"{INSTRUCTION} 아래 [근거 조항] 안의 조항만 인용하라.\n\n[근거 조항]\n{evidence}\n\n[상황]\n{scenario}"


def ask_qwen(client: OpenAI, prompt: str) -> dict:
    """letter.py와 독립된 평가용 호출. 사고 모드 끔, temperature 0."""
    t = time.time()
    r = client.chat.completions.create(
        model=MODEL, messages=[{"role": "user", "content": prompt}], temperature=0,
        extra_body={"enable_thinking": False},
    )
    c = r.choices[0] if r.choices else None
    if not c or not (c.message.content or "").strip() or c.finish_reason in ("length", "content_filter"):
        raise RuntimeError(f"빈 응답 또는 잘린 응답(finish_reason={c and c.finish_reason})")
    u = r.usage
    return {
        "text": c.message.content,
        "tokens": {"prompt": u.prompt_tokens, "completion": u.completion_tokens, "total": u.total_tokens},
        "elapsed": round(time.time() - t, 1),
    }


def stage_generate(items: list[dict]) -> None:
    if not (os.environ.get("QWEN_API_KEY") and os.environ.get("QWEN_BASE_URL")):
        raise RuntimeError("QWEN_API_KEY·QWEN_BASE_URL 환경변수가 없어 초안을 생성할 수 없습니다.")
    client = OpenAI(api_key=os.environ["QWEN_API_KEY"], base_url=os.environ["QWEN_BASE_URL"], timeout=180)
    retrieved = {i: r for i, r in load_cache(CACHE / "retrieve.jsonl").items() if "error" not in r}
    jobs = []
    for cond in CONDITIONS:
        skip = done_ids(CACHE / f"gen_{cond}.jsonl")
        for it in items:
            if it["id"] in skip:
                continue
            if cond == "B" and it["id"] not in retrieved:
                print(f"[generate] {it['id']} B 건너뜀: 검색 캐시 없음(retrieve 먼저 실행)", flush=True)
                continue
            hits = retrieved[it["id"]]["hits"] if cond == "B" else None
            jobs.append((cond, it["id"], prompt_for(cond, it["scenario"], hits)))
    with ThreadPoolExecutor(WORKERS) as ex:
        futures = {ex.submit(ask_qwen, client, p): (cond, i) for cond, i, p in jobs}
        for fut in as_completed(futures):  # 결과는 메인 스레드에서만 기록
            cond, i = futures[fut]
            try:
                row = {"id": i, **fut.result()}
                print(f"[generate] {i} {cond} {row['elapsed']}초 {row['tokens']['total']}토큰", flush=True)
            except Exception as e:
                row = {"id": i, "error": str(e).replace(os.environ["QWEN_API_KEY"], "***")[:500]}
                print(f"[generate] {i} {cond} 실패: {row['error']}", flush=True)
            append(CACHE / f"gen_{cond}.jsonl", row)


def contract_articles(text: str) -> set[str]:
    """초안에서 계약서 조 번호를 뽑는다(초안별 중복 제거).

    「」·“” 인용문 안의 조 번호는 세지 않는다(원문 속 '제45조에 따라' 같은 참조를 인용으로 세지 않기 위해).
    법령 이름 바로 뒤의 조(가맹사업법 제14조, 「…법률」 제15조, 시행령 제15조)와, 거기에 항·쉼표·'및' 등으로
    이어진 조(가맹사업법 제14조 제1항 및 제13조)는 법령 조이므로 뺀다. '위법하므로 제42조'는 계약서 조로 센다.
    """
    quoted = [m.span() for m in QUOTE_RE.finditer(text)]
    found, law, prev_end = set(), False, 0
    for m in ARTICLE_RE.finditer(text):
        law = bool(LAW_BEFORE.search(text[max(0, m.start() - 10):m.start()])) or (
            law and LIST_GAP.fullmatch(text[prev_end:m.start()]) is not None)
        prev_end = m.end()
        if law or any(a <= m.start() < b for a, b in quoted):
            continue
        found.add(f"제{int(m.group(1))}조" + (f"의{int(m.group(2))}" if m.group(2) else ""))
    return found


def ratio(num: int, den: int):
    return round(num / den, 3) if den else None


def score_condition(items, gens, all_hits, valid, quote_check) -> tuple[dict, dict]:
    per, n_hit, n_cited, n_invalid, q_total, q_ok = {}, 0, 0, 0, 0, 0
    tok_p = tok_c = secs = 0
    for it in items:
        g = gens.get(it["id"])
        if not g or "error" in g:
            continue
        cited = contract_articles(g["text"])
        gold = {f"제{n}조" for n in it["acceptableArticles"]}
        invalid = cited - valid
        quotes = [c for c in quote_check(g["text"], all_hits) if c["kind"] == "quote"] if quote_check else []
        n_hit += bool(cited & gold)
        n_cited += len(cited)
        n_invalid += len(invalid)
        q_total += len(quotes)
        q_ok += sum(c["ok"] for c in quotes)
        tok_p += g["tokens"]["prompt"]
        tok_c += g["tokens"]["completion"]
        secs += g["elapsed"]
        per[it["id"]] = {"cited": sorted(cited), "hit": bool(cited & gold), "invalid": sorted(invalid),
                         "quotes": len(quotes) if quote_check else None,
                         "quotes_ok": sum(c["ok"] for c in quotes) if quote_check else None}
    n = len(per)
    summary = {
        "n": n,
        "gold_cited_rate": ratio(n_hit, n), "gold_cited": n_hit,
        "invalid_article_rate": ratio(n_invalid, n_cited), "invalid_articles": n_invalid, "cited_articles": n_cited,
        "quote_match_rate": ratio(q_ok, q_total) if quote_check else None, "quotes_ok": q_ok, "quotes": q_total,
        "avg_cited_articles": ratio(n_cited, n),
        "avg_prompt_tokens": round(tok_p / n) if n else None,
        "avg_completion_tokens": round(tok_c / n) if n else None,
        "avg_elapsed": ratio(secs, n),
    }
    return summary, per


def fmt(v, extra: str = "") -> str:
    return "-" if v is None else f"{v}{extra}"  # 분모 0(해당 없음)


def write_results(n_items: int, res: dict, per_item: dict, retrieve_note: dict, quote_ok_impl: bool,
                  n_valid: int, n_files: int) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    a, b = res["A"], res["B"]
    rows = [
        ("① 정답 조항 인용률", lambda s: f"{fmt(s['gold_cited_rate'])} ({s['gold_cited']}/{s['n']})"),
        ("② 실재하지 않는 조항 인용 비율", lambda s: f"{fmt(s['invalid_article_rate'])} ({s['invalid_articles']}/{s['cited_articles']})"),
        ("③ 인용문 원문 일치율", lambda s: f"{fmt(s['quote_match_rate'])} ({s['quotes_ok']}/{s['quotes']})" if quote_ok_impl else "미측정"),
        ("④ 초안당 평균 인용 조 수", lambda s: fmt(s["avg_cited_articles"])),
        ("평균 토큰 (입력 / 출력)", lambda s: f"{fmt(s['avg_prompt_tokens'])} / {fmt(s['avg_completion_tokens'])}"),
        ("평균 생성 소요", lambda s: fmt(s["avg_elapsed"], "초")),
    ]
    table = "\n".join(f"| {name} | {f(a)} | {f(b)} |" for name, f in rows)
    md = f"""# 인용 정확도 평가: Qwen 단독 vs 검색 + Qwen

- 채점 시각: {now} (`python eval/run_eval.py`)
- 평가 세트: `eval/evalset-v1.jsonl` {n_items}문항 (모두 외식업 표준가맹계약서 기준). 채점한 문항: 조건 A {a['n']}개, 조건 B {b['n']}개 (검색·생성 실패 문항 제외)
- 모델: `{MODEL}` (사고 모드 끔, temperature 0). 두 조건 같은 모델·같은 지시문

| 지표 | Qwen 단독 (A) | 검색 + Qwen (B) |
|---|---|---|
{table}

참고: 조건 B의 검색(`rag.search`, 외식업 scope, 상위 {TOP_K}개 조) 평균 소요 {fmt(retrieve_note['avg_elapsed'], '초')}, 검색 결과 안에 정답 조항이 있던 문항 비율 {fmt(retrieve_note['gold_in_hits_rate'])} ({retrieve_note['gold_in_hits']}/{retrieve_note['n']}).

## 조건

- 지시문(두 조건 공통): "{INSTRUCTION}"
- A "Qwen 단독": 지시문 + 상황만. 근거 원문을 주지 않는다.
- B "검색 + Qwen": AutoRAG Lite 검색(`rag.search(상황, rag.contract_scope("외식업"), {TOP_K})`)으로 찾은 상위 {TOP_K}개 조의 원문을 `[근거 조항]` 블록으로 넣고 "아래 [근거 조항] 안의 조항만 인용하라"를 덧붙인다.

## 채점 방식

- 조 추출: 초안의 "제N조"(제N조의M 포함)를 뽑되 「」·“” 인용문 안에 있는 것은 세지 않는다. 법령 이름 바로 뒤의 조(예: 가맹사업법 제14조, 「…법률」 제15조, 시행령 제15조)와 거기에 항·쉼표·'및' 등으로 이어진 조(예: 가맹사업법 제14조 제1항 및 제13조)는 계약서 조가 아니므로 뺀다. 초안마다 중복 제거.
- ① 정답 조항 인용률 = `acceptableArticles` 중 하나라도 인용한 문항 수 / 채점 문항 수.
- ② 실재하지 않는 조항 인용 비율 = 인용한 조 중 외식업 표준계약서에 없는 조의 수 / 인용한 조의 수 (초안별 중복 제거 후 합산). 있는 조의 기준은 외식업 분할 폴더의 조 파일 목록({n_valid}개 조).
- ③ 인용문 원문 일치율 = `verify.check_citations(초안, 외식업 계약서 전체 원문 {n_files}파일)`의 인용문(「」·“” 안 문장) 항목 중 원문과 일치한 비율 (전체 인용문 기준 합산). A·B 모두 같은 전체 원문을 기준으로 채점한다. 계약서가 아닌 법령 문장을 인용하면 불일치로 센다. 「가맹사업거래의 공정화에 관한 법률」처럼 이름만 감싼 낫표, 6자 미만 인용, 곧은 큰따옴표("…")는 세지 않는다(`verify.py` 기준).
- ④ 초안당 평균 인용 조 수(중복 제거), API 응답의 usage 토큰, 호출 소요 시간의 평균.
- 문항별 결과(인용한 조, 정답 여부, 없는 조)는 `eval/results.json`의 `per_item`에 있다.
"""
    (EVAL_DIR / "results.md").write_text(md, encoding="utf-8")
    out = {"measured_at": now, "model": MODEL, "instruction": INSTRUCTION, "conditions": CONDITIONS,
           "items": n_items, "results": res, "retrieve": retrieve_note,
           "per_item": per_item}
    (EVAL_DIR / "results.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(md)


def stage_score(items: list[dict]) -> None:
    assert contract_articles("가맹사업법 제14조와 계약서 제42조 제1항 「제45조에 따라」") == {"제42조"}
    assert contract_articles("「가맹사업거래의 공정화에 관한 법률」 제15조에 따라 계약서 제6조의2") == {"제6조의2"}
    assert contract_articles("위법하므로 제42조, 가맹사업법과 계약서 제32조") == {"제42조", "제32조"}
    assert contract_articles("가맹사업법 제14조 제1항 및 제13조, 시행령 제15조(해지사유)와 계약서 제47조") == {"제47조"}
    doc = rag.contract_doc(INDUSTRY)
    files = sorted((rag.CORPUS / doc).glob("*.md"))
    all_hits = [rag._hit_from_path(p, None) for p in files]  # 머리말·부록 포함 전체 원문
    valid = {h["article"] for h in all_hits if h["article"]}
    try:
        verify.check_citations("제1조", all_hits)
        quote_check = verify.check_citations
    except NotImplementedError:
        quote_check = None
        print("[score] verify.check_citations 미구현 → ③ 인용문 원문 일치율은 '미측정'으로 둔다.", flush=True)

    ids = {it["id"] for it in items}
    if not all(ids <= set(load_cache(CACHE / f"gen_{c}.jsonl")) for c in CONDITIONS):
        raise SystemExit("[score] eval/cache/gen_*.jsonl 에 전체 문항이 없다(캐시는 저장소에 없음). generate 단계를 먼저 끝까지 "
                         "돌려야 한다 — 결과 파일은 그대로 둔다.")
    res, per_cond = {}, {}
    for cond in CONDITIONS:
        res[cond], per_cond[cond] = score_condition(items, load_cache(CACHE / f"gen_{cond}.jsonl"),
                                                    all_hits, valid, quote_check)
    retrieved = load_cache(CACHE / "retrieve.jsonl")
    per_item, r_n, r_hit, r_secs = {}, 0, 0, 0.0
    for it in items:
        r = retrieved.get(it["id"])
        arts = [h["article"] for h in r["hits"]] if r and "error" not in r else None
        if arts is not None:
            r_n += 1
            r_hit += bool(set(arts) & {f"제{n}조" for n in it["acceptableArticles"]})
            r_secs += r["elapsed"]
        per_item[it["id"]] = {"gold": it["acceptableArticles"], "retrieved": arts,
                              **{c: per_cond[c].get(it["id"]) for c in CONDITIONS}}
    note = {"n": r_n, "gold_in_hits": r_hit, "gold_in_hits_rate": ratio(r_hit, r_n), "avg_elapsed": ratio(r_secs, r_n)}
    write_results(len(items), res, per_item, note, quote_check is not None, len(valid), len(files))


def main() -> None:
    ap = argparse.ArgumentParser(description="Qwen 단독 vs 검색 + Qwen 인용 정확도 평가")
    ap.add_argument("--stage", choices=["retrieve", "generate", "score", "all"], default="all")
    ap.add_argument("--limit", type=int, help="앞에서부터 N문항만")
    args = ap.parse_args()
    items = [json.loads(line) for line in EVALSET.read_text(encoding="utf-8").splitlines() if line.strip()]
    items = items[:args.limit] if args.limit else items
    CACHE.mkdir(exist_ok=True)
    if args.stage in ("retrieve", "all"):
        stage_retrieve(items)
    if args.stage in ("generate", "all"):
        stage_generate(items)
    if args.stage in ("score", "all") and args.limit:
        print("[score] --limit 실행은 eval/results.* 를 덮어쓰지 않는다(전체 문항 채점만 기록한다).", flush=True)
    elif args.stage in ("score", "all"):
        stage_score(items)


if __name__ == "__main__":
    main()
