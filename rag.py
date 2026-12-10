"""AutoRAG Agent 연결부.

- search(): Lite 검색(빠른 초안용). AutoRAG Agent의 `lite retrieve`를 부른다.
- agent_review(): 에이전트 루프(`autorag search`, config.qwen.json). 약 130초.
- article_hit(): 색인된 조항 파일을 직접 읽는다(해지 통보 때 법 제14조·계약서 제42조 고정 포함용).

검색 결과 1건(hit)의 모양 — 다른 모듈은 이 키만 쓴다:
    {
        "doc": "ftc-std-franchise-food-2024-12",   # 문서 id (파일명 앞부분)
        "doc_label": "외식업 표준가맹계약서",        # 화면 표시용
        "article": "제42조",                         # 파일명에서 얻은 조 번호 ("제6조의2" 가능, 머리말·부록은 "")
        "title": "제42조(계약의 해지)",               # 조 제목
        "text": "① 가맹본부는 ...",                  # 조 원문 전체(파일 첫 줄 '문서: ...'와 제목 줄 제외)
        "source": "C:\\...\\제042조.md",             # 원문 파일 절대 경로
        "score": 0.83,                               # 검색 점수 (고정 포함·에이전트 결과는 None)
    }
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

TOOLS_DIR = Path(os.environ.get("AUTORAG_TOOLS_DIR", r"C:\Users\PC\Desktop\오토레그\tools"))
LAUNCHER = TOOLS_DIR / "autorag.cmd"
WORKSPACE = TOOLS_DIR / "autorag-ws-full"
CORPUS = TOOLS_DIR / "corpus-full" / "split"
LITE_CONFIG = TOOLS_DIR / "autorag-home" / "config.full.json"
AGENT_CONFIG = TOOLS_DIR / "autorag-home" / "config.qwen.json"

INDUSTRIES = {
    "외식업": "food",
    "도소매업": "retail",
    "교육서비스업": "education",
    "편의점": "cvs",
}
# 업종별 표준계약서의 "계약 해지" 조 (조 번호가 업종마다 다르다: 편의점 제42조는 영업양도, 교육 제42조는 보험)
TERMINATION_ARTICLES = {"외식업": "제42조", "도소매업": "제42조", "교육서비스업": "제46조", "편의점": "제45조"}
LAW_DOC = "law-franchise-act-20261002"
DECREE_DOC = "law-franchise-decree-20261201"
LAW_SCOPE = f"/corpus-full/split/{LAW_DOC}/**"
DECREE_SCOPE = f"/corpus-full/split/{DECREE_DOC}/**"
DOC_LABELS = {
    "ftc-std-franchise-food-2024-12": "외식업 표준가맹계약서",
    "ftc-std-franchise-retail-2024-12": "도소매업 표준가맹계약서",
    "ftc-std-franchise-education-2024-12": "교육서비스업 표준가맹계약서",
    "ftc-std-franchise-cvs-2024-12": "편의점 표준가맹계약서",
    LAW_DOC: "가맹사업법",
    DECREE_DOC: "가맹사업법 시행령",
}

AGENT_TIMEOUT = 420  # 초. 실측 약 130초
LITE_TIMEOUT = 300   # 초. 첫 호출은 모델 적재로 오래 걸릴 수 있음


def contract_doc(industry: str) -> str:
    """업종 이름 → 표준계약서 문서 id."""
    return f"ftc-std-franchise-{INDUSTRIES[industry]}-2024-12"


def contract_scope(industry: str) -> str:
    """업종 이름 → 그 업종 표준계약서 scope 문자열."""
    return f"/corpus-full/split/{contract_doc(industry)}/**"


def _article_from_name(name: str) -> str:
    m = re.search(r"__제0*(\d+)조(의\d+)?\.md$", name)
    return f"제{m.group(1)}조{m.group(2) or ''}" if m else ""


def _hit_from_path(path: Path, score) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    if lines and lines[0].startswith("문서:"):
        lines = lines[1:]
    title = ""
    for i, line in enumerate(lines):
        if line.startswith("## "):
            title = line[3:].strip()
            lines = lines[:i] + lines[i + 1:]
            break
    doc = path.name.split("__")[0]
    article = _article_from_name(path.name)
    return {
        "doc": doc,
        "doc_label": DOC_LABELS.get(doc, doc),
        "article": article,
        "title": title or article or path.stem,
        "text": "\n".join(lines).strip(),
        "source": str(path),
        "score": score,
    }


def _in_corpus(path: Path) -> bool:
    """검색·에이전트 출력의 경로는 색인 폴더 안 .md 파일일 때만 읽는다."""
    try:
        p = path.resolve()
    except OSError:
        return False
    return p.suffix == ".md" and p.is_relative_to(CORPUS.resolve()) and p.is_file()


def _resolve(result: dict) -> Path:
    vp = (result.get("metadata") or {}).get("virtualPath")
    if vp:
        return TOOLS_DIR / vp.lstrip("/")
    return Path(result["source"].replace("%AUTORAG_TOOLS_DIR%", str(TOOLS_DIR)))


def hits_from_retrieve(data: dict, top_k: int = 5) -> list[dict]:
    """`lite retrieve --json` 결과(청크 단위)를 조 단위로 중복 제거해 hit 목록으로 바꾼다."""
    hits, seen = [], set()
    for r in data.get("results") or []:
        path = _resolve(r)
        # 부칙(99-부록)은 시행일·경과규정이라 근거로 쓸 일이 없고 길어서(1만 자) 뺀다.
        if path in seen or not _in_corpus(path) or path.name.endswith("__99-부록.md"):
            continue
        seen.add(path)
        hits.append(_hit_from_path(path, r.get("score")))
        if len(hits) >= top_k:
            break
    return hits


def article_hit(doc: str, article: str) -> dict | None:
    """문서 id와 "제42조"/"제6조의2" 형식 조 번호로 조항 파일을 직접 읽는다. 없으면 None."""
    m = re.fullmatch(r"제(\d+)조(의\d+)?", article)
    if not m:
        return None
    path = CORPUS / doc / f"{doc}__제{int(m.group(1)):03d}조{m.group(2) or ''}.md"
    return _hit_from_path(path, None) if _in_corpus(path) else None


def _clean_query(query: str) -> str:
    # autorag.cmd(배치 파일) 인자로 넘기므로 cmd.exe가 특수하게 다루는 문자를 지운다.
    # 맨 앞 "-"는 검색 엔진(minsync)이 옵션으로 읽어 결과가 0건이 되므로 뗀다(12-10 검수에서 재현).
    return re.sub(r'["%^&|<>!\r\n]+', " ", query).strip().lstrip("-–— ").strip()


def lite_command(query: str, scope: str, top_k: int) -> str:
    """화면 로그에 보여 줄 명령 문자열(키 없음)."""
    return (f'autorag lite retrieve "{_clean_query(query)}" --top-k {top_k * 3} --json '
            f'--config autorag-home/config.full.json --scope "{scope}"')


def _kill_tree(proc: subprocess.Popen):
    """런처가 .cmd라 proc.kill()은 cmd.exe만 죽인다. 자식(node)까지 죽여야 파이프가 닫힌다."""
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)


def _run(args: list[str], timeout: int) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        [str(LAUNCHER), *args], cwd=WORKSPACE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate(timeout=30)
        raise
    return proc.returncode, out, err


def search(query: str, scope: str, top_k: int = 5) -> list[dict]:
    """Lite 검색 top_k건(조 단위)을 hit dict 목록으로 돌려준다. 실패하면 RuntimeError.

    ponytail: 요청마다 CLI를 띄운다(건당 약 28초). 상주 MCP는 첫 호출 130초·이후 21~26초로 이득이 작아 뺐다.
    """
    q = _clean_query(query)
    if not q:
        raise RuntimeError("검색할 내용이 비어 있습니다.")
    try:
        # 청크 단위로 같은 조가 여러 번 나오므로 넉넉히 받아 조 단위로 줄인다.
        code, out, err = _run(["lite", "retrieve", q, "--top-k", str(top_k * 3), "--json",
                               "--config", str(LITE_CONFIG), "--scope", scope], LITE_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"AutoRAG 검색 시간 초과({LITE_TIMEOUT}초)") from e
    try:
        data = json.loads(out)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"AutoRAG 검색 실패(exit {code}): {(err or out)[-500:]}") from e
    if code != 0 or not isinstance(data, dict) or not data.get("ok", True):
        raise RuntimeError(f"AutoRAG 검색 실패(exit {code}): {json.dumps(data, ensure_ascii=False)[:500]}")
    hits = hits_from_retrieve(data, top_k)
    # 검색 방식이 실패하고도 ok:true + 빈 결과로 끝나는 경우가 있다 → 빈 결과로 넘기지 않는다.
    if not hits and data.get("unsearched"):
        reason = "; ".join(str(u.get("reason", u))[:200] for u in data["unsearched"])
        raise RuntimeError(f"AutoRAG 검색 실패(검색 방식 건너뜀): {reason}")
    return hits


def _parse_agent_stdout(out: str) -> list[dict]:
    """에이전트 출력(한 줄 progress + 여러 줄 들여쓴 JSON 객체들)을 객체 목록으로 읽는다."""
    dec, objs, i = json.JSONDecoder(), [], 0
    while True:
        j = out.find("{", i)
        if j < 0:
            return objs
        try:
            obj, i = dec.raw_decode(out, j)
            objs.append(obj)
        except json.JSONDecodeError:
            i = j + 1


def agent_review(query: str, scope: str, on_progress) -> dict:
    """에이전트 루프로 검토한다. on_progress(text)는 진행 문구가 바뀔 때마다 불린다.

    반환: {"answer": str, "results": list[hit dict], "elapsed": float,
           "command": str (키 없음), "progress": list[str]}
    실패하면 RuntimeError.
    """
    q = _clean_query(query) + " 한국어로 답하라."
    args = ["search", q, "--json", "--config", str(AGENT_CONFIG), "--scope", scope, "--top-k", "5",
            "--fast-thinking", "off", "--final-thinking", "off"]
    command = (f'autorag search "{q}" --json --config autorag-home/config.qwen.json --scope "{scope}" '
               '--top-k 5 --fast-thinking off --final-thinking off')
    if not os.environ.get("QWEN_API_KEY"):
        raise RuntimeError("QWEN_API_KEY 환경변수가 없어 에이전트 검토를 할 수 없습니다.")
    start = time.time()
    # stderr는 파일로 받는다(파이프를 안 읽으면 버퍼가 차서 자식이 멈춘다).
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [str(LAUNCHER), *args], cwd=WORKSPACE, stdout=subprocess.PIPE, stderr=err_file,
        text=True, encoding="utf-8", errors="replace",
    )
    # 출력 없이 멈춰도 시간 초과가 걸리도록 타이머로 죽인다.
    timer = threading.Timer(AGENT_TIMEOUT, _kill_tree, args=(proc,))
    timer.start()
    steps, buf = [], []
    try:
        for line in proc.stdout:
            buf.append(line)
            s = line.strip()
            if s.startswith("{") and s.endswith("}") and '"progress"' in s:
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict) or obj.get("type") != "progress":
                    continue
                text = str(obj.get("text") or "")
                # text는 누적형: 앞 문구로 시작하면 같은 단계의 갱신, 아니면 새 단계.
                if steps and text.startswith(steps[-1]):
                    steps[-1] = text
                elif text:
                    steps.append(text)
                on_progress(text)
        proc.wait(timeout=30)
    finally:
        timer.cancel()
        if proc.poll() is None:
            _kill_tree(proc)
    elapsed = time.time() - start
    err_file.seek(0)
    err = err_file.read().decode("utf-8", "replace")[-500:]
    err_file.close()
    if elapsed >= AGENT_TIMEOUT:
        raise RuntimeError(f"에이전트 검토 시간 초과({AGENT_TIMEOUT}초)")
    objs = [o for o in _parse_agent_stdout("".join(buf)) if o.get("type") != "progress"]
    final = next((o for o in reversed(objs) if "type" not in o and "answer" in o), None)
    prelim = next((o["response"] for o in objs if o.get("type") == "preliminary" and "response" in o), None)
    # 최종 검증 답이 영어 한 줄로 끝나는 경우가 있어 한글이 없으면 예비 답을 쓴다. 답과 근거는 같은 객체에서.
    best = final
    if prelim and (not final or not re.search(r"[가-힣]", str(final.get("answer") or ""))):
        best = prelim
    if not best:
        raise RuntimeError(f"에이전트 검토 결과를 읽지 못했습니다(exit {proc.returncode}): {err}")
    answer = str(best.get("answer") or "")
    if best is not final:
        answer = "(예비 답) " + answer
    if proc.returncode:
        answer = f"(에이전트가 오류로 끝남, exit {proc.returncode} — 답이 불완전할 수 있음) " + answer
    results, seen = [], set()
    for r in best.get("results") or []:
        path = Path((r or {}).get("source") or "")
        if path not in seen and _in_corpus(path):
            seen.add(path)
            results.append(_hit_from_path(path, None))
    return {"answer": answer, "results": results, "elapsed": elapsed, "command": command, "progress": steps}


if __name__ == "__main__":
    import sys

    fx = Path(__file__).parent / "fixtures" / "retrieve_sample.json"
    hits = hits_from_retrieve(json.loads(fx.read_text(encoding="utf-8")))
    assert hits and hits[0]["article"] == "제42조", hits
    assert len({h["source"] for h in hits}) == len(hits)
    assert article_hit(LAW_DOC, "제14조")["title"].startswith("제14조")
    assert article_hit(LAW_DOC, "제6조의2") is not None
    assert article_hit(LAW_DOC, "제999조") is None
    for ind, art in TERMINATION_ARTICLES.items():
        assert "해지" in article_hit(contract_doc(ind), art)["title"], ind
    assert _clean_query("- △△점 연체\n- 독촉 1회").startswith("△△점")
    assert not _in_corpus(Path(__file__)) and not _in_corpus(CORPUS / ".." / ".." / "autorag.cmd")
    assert _parse_agent_stdout('{"type":"progress","text":"a"}\n{\n "answer": "x",\n "results": []\n}\n')[1]["answer"] == "x"
    print("fixture 점검 통과:", [h["article"] for h in hits])
    if len(sys.argv) > 1:
        t = time.time()
        live = search(sys.argv[1], contract_scope("외식업"))
        print(f"실검색 {time.time() - t:.1f}초:", [(h["article"], h["title"], h["score"]) for h in live])
