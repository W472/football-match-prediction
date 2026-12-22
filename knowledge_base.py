# -*- coding: utf-8 -*-
"""
=====================================================================
本地知识库 + RAG 检索层（纯标准库，无第三方依赖）
---------------------------------------------------------------------
- 文档来源：知识库/ 下的 Markdown / TXT（可增删改），以及项目 README.md（只读）
- 文档切分：按 Markdown 标题层级分节，再按段落聚合 / 长段重叠滑窗
- 检索：BM25F（倒排索引 + 标题/小节字段加权 + 问句停用词切分 + 短语命中 + 领域同义词扩展）
- 持久化：数据/RAG索引.json（原子写入，文档签名变化时自动重建）
- 对外：search / build_context / list_docs / get_doc / upsert_doc / delete_doc / rebuild

用法：
  python knowledge_base.py rebuild
  python knowledge_base.py status
  python knowledge_base.py search "胜平负概率怎么算"
=====================================================================
"""

import hashlib
import json
import math
import os
import re
import shutil
import threading
from collections import Counter
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "数据")
KB_DIR = os.environ.get("FOOTDAD_KB_DIR") or os.path.join(BASE_DIR, "知识库")
INDEX_FILE = os.environ.get("FOOTDAD_RAG_INDEX") or os.path.join(DATA_DIR, "RAG索引.json")
README_FILE = os.path.join(BASE_DIR, "README.md")
RECYCLE_DIR = os.path.join(DATA_DIR, "回收站")

INDEX_VERSION = 2
CHUNK_TARGET = 680
CHUNK_MAX = 1100
CHUNK_OVERLAP = 90

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*```")
_ASCII_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_SPACE_RE = re.compile(r"[ \t]+")

# 常见说法 → 知识库用词（只做温和召回扩展，权重低于原始查询词）
_SYNONYMS = {
    "胜平负": ("1x2", "主胜", "平局", "客胜", "欧赔"),
    "欧赔": ("胜平负", "公平赔率", "返还率"),
    "大小球": ("总进球", "进球数", "大球", "小球"),
    "亚盘": ("让球", "让球盘", "让球线"),
    "盘口": ("让球", "赔率", "抽水"),
    "抽水": ("返还率", "去水概率", "公平赔率"),
    "返还率": ("抽水", "公平赔率"),
    "预期进球": ("λ", "lambda", "xg"),
    "xg": ("预期进球", "λ"),
    "伤停": ("伤病", "停赛", "阵容"),
    "伤病": ("伤停", "停赛", "缺阵"),
    "首发": ("阵容", "预计首发", "官方首发"),
    "首发名单": ("阵容", "预计首发", "官方首发"),
    "模型原理": ("dixon-coles", "双泊松", "时间衰减", "半衰期"),
    "双泊松": ("dixon-coles", "泊松", "比分矩阵"),
    "联赛强度": ("跨联赛", "强度比", "虚拟强度"),
    "专家": ("市场专家", "校准", "验证门槛"),
    "ai层": ("ai融合", "神经网络", "融合权重"),
    "知识库": ("rag", "检索", "引用"),
    "智能体": ("agent", "工作流", "langgraph"),
    "工作流": ("编排", "节点", "langgraph"),
    "半全场": ("半场", "全场", "htft"),
    "双方进球": ("btts", "双方均进球"),
    "btts": ("双方进球", "双方均进球"),
    "命中率": ("回测", "准确率", "对数损失"),
    "回测": ("时间前向", "对数损失", "命中率"),
    "epl": ("英超",),
    "ucl": ("欧冠",),
    "xgboost": ("预期进球",),
}

# 问句停用词：切分查询片段（用空白替换而不是直接删除，避免跨词拼出伪双字词）
_QUERY_STOP_WORDS = (
    "请问一下", "请问", "帮我", "帮忙", "告诉我", "能不能", "能否", "怎么样",
    "怎么算", "怎么", "怎样", "如何", "为什么", "为何", "什么", "是否",
    "有哪些", "哪些", "哪个", "哪里", "多少", "介绍一下", "介绍", "解释",
    "说明", "一下", "可不可以", "可以", "关于", "以及", "或者", "还是",
    "但是", "然后", "我想", "想知道", "的", "了", "吗", "呢", "吧", "啊",
)
_QUERY_STOP_RE = re.compile(
    "|".join(re.escape(w) for w in sorted(_QUERY_STOP_WORDS, key=len, reverse=True))
    + r"|[？?。！!，,；;：:、\n\r\t\s]+")


# ---------------------------------------------------------------------
# 文本切分 / 分词
# ---------------------------------------------------------------------
def tokenize(text):
    """中英文混合分词：英文/数字按词，中文按连续汉字的双字切分。"""
    s = str(text or "").lower()
    tokens = []
    for m in _ASCII_RE.findall(s):
        tokens.append(m)
    for run in _CJK_RE.findall(s):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def _extract_title(text, fallback):
    for line in str(text or "").splitlines():
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            return m.group(2).strip()[:80]
        if line.strip() and not line.lstrip().startswith("```"):
            break
    return str(fallback or "").strip()[:80] or "未命名文档"


def _split_long(text, limit=CHUNK_MAX, overlap=CHUNK_OVERLAP):
    """超长段落按句子/换行/字符滑窗切开，保留少量重叠。"""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts = re.split(r"(?<=[。！？；.!?\n])", text)
    out = []
    buf = ""
    for part in parts:
        if not part:
            continue
        if len(buf) + len(part) <= limit:
            buf += part
            continue
        if buf.strip():
            out.append(buf.strip())
        if len(part) > limit:
            start = 0
            step = max(200, limit - overlap)
            while start < len(part):
                seg = part[start:start + limit].strip()
                if seg:
                    out.append(seg)
                start += step
            buf = part[-overlap:] if len(part) > overlap else ""
        else:
            buf = (buf[-overlap:] if len(buf) > overlap else "") + part
    if buf.strip():
        out.append(buf.strip())
    return out


def chunk_document(text, doc_id, title):
    """把一篇 Markdown/TXT 文档切成带标题路径的块。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    doc_title = str(title or "").strip()[:80] or _extract_title(raw, doc_id)
    lines = raw.split("\n")
    sections = []
    stack = []
    heading_path = doc_title
    body_lines = []
    in_code = False

    def flush():
        body = "\n".join(body_lines).strip()
        if body:
            sections.append((heading_path, body))

    for line in lines:
        if _FENCE_RE.match(line):
            in_code = not in_code
            body_lines.append(line)
            continue
        m = None if in_code else _HEADING_RE.match(line)
        if m:
            flush()
            body_lines = []
            level = len(m.group(1))
            h = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, h))
            heading_path = " / ".join(x[1] for x in stack)
        else:
            body_lines.append(line)
    flush()

    chunks = []
    seq = 0
    for heading, body in sections:
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        buf = ""
        pieces = []
        for p in paras:
            if len(p) > CHUNK_MAX:
                if buf.strip():
                    pieces.append(buf.strip())
                    buf = ""
                pieces.extend(_split_long(p))
                continue
            if buf and len(buf) + len(p) + 2 > CHUNK_TARGET:
                pieces.append(buf.strip())
                buf = p
            else:
                buf = (buf + "\n\n" + p) if buf else p
        if buf.strip():
            pieces.append(buf.strip())
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            chunks.append({
                "id": "%s#%d" % (doc_id, seq),
                "doc": doc_id,
                "title": doc_title,
                "heading": heading[:160],
                "order": seq,
                "text": piece,
            })
            seq += 1
    if not chunks:
        chunks.append({
            "id": "%s#0" % doc_id,
            "doc": doc_id,
            "title": doc_title,
            "heading": doc_title,
            "order": 0,
            "text": raw.strip()[:CHUNK_MAX] or "（空文档）",
        })
    return chunks


def _query_segments(query):
    """按问句停用词/标点切分查询，保留内容片段，避免“怎么/如何”等噪声词参与匹配。"""
    ql = str(query or "").strip().lower()
    parts = [p.strip() for p in _QUERY_STOP_RE.split(ql) if p and p.strip()]
    return parts or ([ql] if ql else [])


def _query_phrases(query, limit=18):
    """从查询片段提取 2~4 字短语（长短语优先），用于短语命中加分。"""
    out, seen = [], set()
    for seg in _query_segments(query):
        for word in _ASCII_RE.findall(seg):
            if len(word) >= 2 and word not in seen:
                seen.add(word)
                out.append(word)
        for run in _CJK_RE.findall(seg):
            n = len(run)
            for size in range(min(4, n), 1, -1):
                for i in range(0, n - size + 1):
                    ph = run[i:i + size]
                    if ph not in seen:
                        seen.add(ph)
                        out.append(ph)
    out.sort(key=lambda x: (-len(x), x))
    return out[:limit]


def _expand_query(query):
    """返回 {token: weight}：内容片段词元权重 1，领域同义词 0.45。"""
    q = str(query or "").strip()
    ql = q.lower()
    weights = {}
    for seg in _query_segments(ql):
        for tok in tokenize(seg):
            weights[tok] = min(1.5, weights.get(tok, 0.0) + 0.75)
    if not weights:
        for tok in tokenize(ql):
            weights[tok] = min(1.5, weights.get(tok, 0.0) + 0.75)
    for key, syns in _SYNONYMS.items():
        if key in ql:
            for syn in syns:
                for tok in tokenize(syn):
                    weights[tok] = max(weights.get(tok, 0.0), 0.45)
    return weights


def _snippet(text, query, limit=190):
    plain = _SPACE_RE.sub(" ", str(text or "")).strip()
    if len(plain) <= limit:
        return plain
    ql = plain.lower()
    positions = []
    for tok in tokenize(query):
        p = ql.find(tok)
        if p >= 0:
            positions.append(p)
    pos = min(positions) if positions else 0
    start = max(0, pos - 55)
    end = min(len(plain), start + limit)
    if end - start < limit:
        start = max(0, end - limit)
    return ("…" if start > 0 else "") + plain[start:end] + ("…" if end < len(plain) else "")


# ---------------------------------------------------------------------
# 知识库
# ---------------------------------------------------------------------
class KnowledgeBase:
    def __init__(self, kb_dir=None, index_file=None, extra_docs=None, recycle_dir=None):
        self.kb_dir = kb_dir or KB_DIR
        self.index_file = index_file or INDEX_FILE
        self.recycle_dir = recycle_dir or RECYCLE_DIR
        if extra_docs is None:
            extra_docs = [README_FILE]
        self.extra_docs = [p for p in (extra_docs or []) if p]
        self._lock = threading.RLock()
        self._runtime = None
        self._sig = None

    # -------------------- 来源扫描 --------------------
    def _iter_sources(self):
        sources = []
        if os.path.isdir(self.kb_dir):
            for root, dirs, names in os.walk(self.kb_dir):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(names):
                    if not name.lower().endswith((".md", ".txt")):
                        continue
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, self.kb_dir).replace(os.sep, "/")
                    sources.append({"id": rel, "path": full, "readonly": False})
        taken = {s["id"] for s in sources}
        for full in self.extra_docs:
            if not os.path.isfile(full):
                continue
            doc_id = os.path.basename(full)
            if doc_id in taken:
                continue
            sources.append({"id": doc_id, "path": full, "readonly": True})
            taken.add(doc_id)
        return sources

    def _source_signature(self):
        parts = ["v%d" % INDEX_VERSION]
        for s in self._iter_sources():
            try:
                st = os.stat(s["path"])
                parts.append("%s|%s|%d|%d" % (s["id"], "r" if s["readonly"] else "w",
                                              st.st_size, st.st_mtime_ns))
            except OSError:
                parts.append("%s|missing" % s["id"])
        return hashlib.sha1("||".join(parts).encode("utf-8")).hexdigest()

    # -------------------- 索引构建 / 加载 --------------------
    def _build_data(self):
        docs = []
        chunks = []
        for s in self._iter_sources():
            try:
                with open(s["path"], "r", encoding="utf-8-sig", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            title = _extract_title(text, os.path.splitext(os.path.basename(s["path"]))[0])
            doc_chunks = chunk_document(text, s["id"], title)
            docs.append({
                "id": s["id"],
                "title": title,
                "path": s["path"],
                "editable": not s["readonly"],
                "readonly": bool(s["readonly"]),
                "chars": len(text),
                "chunks": len(doc_chunks),
                "sha1": hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:16],
            })
            chunks.extend(doc_chunks)
        return {
            "version": INDEX_VERSION,
            "builtAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "signature": self._source_signature(),
            "docs": docs,
            "chunks": chunks,
        }

    def _save_index(self, data):
        os.makedirs(os.path.dirname(self.index_file) or ".", exist_ok=True)
        tmp = self.index_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.index_file)

    def _make_runtime(self, data):
        chunks = list(data.get("chunks") or [])
        docs = list(data.get("docs") or [])
        postings = {}
        lengths = []
        title_terms = []
        heading_terms = []
        for idx, ch in enumerate(chunks):
            text_toks = tokenize(ch.get("text") or "")
            heading_toks = tokenize(ch.get("heading") or "")
            title_toks = tokenize(ch.get("title") or "")
            # 标题 / 小节重复计入，让检索更偏向主题相关的块
            weighted = text_toks + heading_toks * 2 + title_toks
            lengths.append(len(weighted))
            title_terms.append(frozenset(title_toks))
            heading_terms.append(frozenset(heading_toks))
            for tok, n in Counter(weighted).items():
                postings.setdefault(tok, {})[idx] = n
        return {
            "data": data,
            "chunks": chunks,
            "docs": docs,
            "postings": postings,
            "lengths": lengths,
            "title_terms": title_terms,
            "heading_terms": heading_terms,
            "avgdl": (sum(lengths) / len(lengths)) if lengths else 1.0,
        }

    def _ensure(self):
        with self._lock:
            sig = self._source_signature()
            if self._runtime is not None and self._sig == sig:
                return self._runtime
            data = None
            try:
                with open(self.index_file, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if (isinstance(cached, dict) and cached.get("version") == INDEX_VERSION
                        and cached.get("signature") == sig
                        and isinstance(cached.get("chunks"), list)):
                    data = cached
            except (OSError, ValueError):
                data = None
            if data is None:
                data = self._build_data()
                try:
                    self._save_index(data)
                except OSError:
                    pass
            self._runtime = self._make_runtime(data)
            self._sig = sig
            return self._runtime

    # -------------------- 查询 --------------------
    def search(self, query, top_k=5, doc_id=None, min_score=0.35):
        q = str(query or "").strip()
        if not q:
            return []
        try:
            k = max(1, min(12, int(top_k)))
        except (TypeError, ValueError):
            k = 5
        rt = self._ensure()
        chunks = rt["chunks"]
        if not chunks:
            return []
        weights = _expand_query(q)
        if not weights:
            return []
        n_chunks = len(chunks)
        avgdl = rt["avgdl"] or 1.0
        k1, b = 1.5, 0.75
        ql = q.lower()
        # 倒排索引候选：只对真正包含查询词元的块打分，避免全文逐块扫描
        cand = set()
        for tok in weights:
            plist = rt["postings"].get(tok)
            if plist:
                cand.update(plist.keys())
        if not cand:
            return []
        phrases = _query_phrases(q)
        title_terms = rt.get("title_terms") or []
        heading_terms = rt.get("heading_terms") or []
        scoring = []
        for idx in cand:
            ch = chunks[idx]
            if doc_id and ch.get("doc") != doc_id:
                continue
            score = 0.0
            matched = 0.0
            total_w = 0.0
            dl = rt["lengths"][idx] or 1
            tt = title_terms[idx] if idx < len(title_terms) else frozenset()
            ht = heading_terms[idx] if idx < len(heading_terms) else frozenset()
            for tok, w in weights.items():
                total_w += w
                plist = rt["postings"].get(tok)
                if not plist:
                    continue
                tf = plist.get(idx)
                if not tf:
                    continue
                df = len(plist)
                idf = math.log(1.0 + (n_chunks - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl / avgdl)
                score += w * idf * (tf * (k1 + 1.0)) / denom
                # BM25F 字段加权：命中标题/小节额外加分
                if tok in tt:
                    score += w * idf * 0.35
                if tok in ht:
                    score += w * idf * 0.25
                matched += w
            if score <= 0:
                continue
            coverage = matched / total_w if total_w else 0.0
            score *= (0.45 + 0.55 * coverage)
            text_low = (ch.get("text") or "").lower()
            title_h = (ch.get("title") or "") + "\n" + (ch.get("heading") or "")
            title_h_low = title_h.lower()
            if len(ql) >= 2:
                if ql in text_low:
                    score += 1.1
                if ql in title_h_low:
                    score += 1.8
            # 问句里的关键短语命中（如“公平赔率怎么算”→ 片段“公平赔率”）
            ph_bonus = 0.0
            for ph in phrases:
                if ph in title_h_low:
                    ph_bonus += 0.5 * (len(ph) - 1)
                elif ph in text_low:
                    ph_bonus += 0.25 * (len(ph) - 1)
            if ph_bonus:
                score += min(ph_bonus, 2.2)
            if score >= min_score:
                scoring.append((score, idx))
        scoring.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for score, idx in scoring[:k]:
            ch = chunks[idx]
            out.append({
                "id": ch["id"],
                "doc": ch["doc"],
                "title": ch.get("title") or "",
                "heading": ch.get("heading") or "",
                "score": round(score, 3),
                "snippet": _snippet(ch.get("text") or "", q),
                "text": ch.get("text") or "",
            })
        return out

    def build_context(self, query, top_k=4, max_chars=3000, min_score=0.6):
        """为 RAG 组装上下文和引用列表。"""
        q = str(query or "").strip()
        hits = self.search(q, top_k=top_k, min_score=min_score) if q else []
        parts = []
        citations = []
        used = 0
        for i, h in enumerate(hits, 1):
            text = str(h.get("text") or "").strip()
            remain = max_chars - used
            if remain <= 120:
                break
            if len(text) > remain:
                text = text[:remain] + "…"
            head = "《%s》" % h["title"]
            if h.get("heading") and h["heading"] != h["title"]:
                head += " / " + h["heading"]
            block = "[知识库资料 %d] %s\n%s" % (i, head, text)
            parts.append(block)
            used += len(block)
            citations.append({
                "n": i,
                "doc": h["doc"],
                "title": h["title"],
                "heading": h.get("heading") or "",
                "score": h["score"],
            })
        return {
            "query": q,
            "hits": hits,
            "context": "\n\n".join(parts),
            "citations": citations,
        }

    # -------------------- 文档管理 --------------------
    def status(self, light=False):
        sig = self._source_signature()
        rt = self._ensure()
        data = rt["data"]
        return {
            "docs": len(rt["docs"]),
            "chunks": len(rt["chunks"]),
            "builtAt": data.get("builtAt") or "",
            "stale": sig != data.get("signature"),
            "indexVersion": INDEX_VERSION,
            "kbDir": self.kb_dir,
            "indexFile": self.index_file,
            "readonlyDocs": [d["id"] for d in rt["docs"] if d.get("readonly")],
            "rerank": "bm25+field-boost+phrase+synonyms+cjk-bigram",
        }

    def list_docs(self):
        rt = self._ensure()
        return [{
            "id": d["id"],
            "title": d["title"],
            "editable": bool(d.get("editable")),
            "readonly": bool(d.get("readonly")),
            "chars": d.get("chars", 0),
            "chunks": d.get("chunks", 0),
        } for d in sorted(rt["docs"], key=lambda x: (1 if x.get("readonly") else 0, x["id"]))]

    def _find_source(self, doc_id):
        doc_id = str(doc_id or "").strip().replace("\\", "/")
        for s in self._iter_sources():
            if s["id"] == doc_id:
                return s
        return None

    def get_doc(self, doc_id):
        s = self._find_source(doc_id)
        if not s:
            raise ValueError("知识库文档不存在：%s" % doc_id)
        with open(s["path"], "r", encoding="utf-8-sig", errors="replace") as f:
            content = f.read()
        return {
            "id": s["id"],
            "title": _extract_title(content, os.path.splitext(os.path.basename(s["path"]))[0]),
            "content": content,
            "readonly": bool(s["readonly"]),
            "editable": not s["readonly"],
            "chars": len(content),
        }

    def _safe_filename(self, name):
        base = os.path.splitext(str(name or "").strip())[0]
        base = _BAD_NAME_RE.sub("_", base).strip(" ._")
        base = re.sub(r"\s+", "-", base)
        if not base:
            base = "doc-" + datetime.now().strftime("%Y%m%d%H%M%S")
        return base[:60] + ".md"

    def upsert_doc(self, title, content, doc_id=None):
        title = str(title or "").strip()
        content = str(content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if len(content) < 10:
            raise ValueError("文档内容太短（至少 10 个字）")
        if len(content) > 200000:
            raise ValueError("文档内容太长（上限 200000 字）")
        if len(title) > 80:
            raise ValueError("标题最多 80 个字")
        with self._lock:
            if doc_id:
                s = self._find_source(doc_id)
                if s and s["readonly"]:
                    raise ValueError("系统文档 %s 为只读，请新建文档" % doc_id)
                fname = os.path.basename(str(doc_id).replace("\\", "/"))
                if not fname.lower().endswith((".md", ".txt")):
                    fname = self._safe_filename(fname)
                if fname != str(doc_id).replace("\\", "/") and "/" in str(doc_id).replace("\\", "/"):
                    raise ValueError("文档 id 不支持子目录")
                existed = bool(s)
            else:
                fname = self._safe_filename(title or ("doc-" + datetime.now().strftime("%Y%m%d%H%M%S")))
                existed = False
            if not title:
                title = _extract_title(content, os.path.splitext(fname)[0])
            full = os.path.join(self.kb_dir, fname)
            os.makedirs(self.kb_dir, exist_ok=True)
            if not existed:
                stem, ext = os.path.splitext(fname)
                n = 2
                while os.path.exists(full):
                    fname = "%s-%d%s" % (stem, n, ext)
                    full = os.path.join(self.kb_dir, fname)
                    n += 1
            body = content
            first = ""
            for line in content.splitlines():
                if line.strip():
                    first = line.strip()
                    break
            if not _HEADING_RE.match(first):
                body = "# %s\n\n%s" % (title or os.path.splitext(fname)[0], content)
            tmp = full + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(tmp, full)
            self._runtime = None
            self._sig = None
            rt = self._ensure()
            doc = next((d for d in rt["docs"] if d["id"] == fname), None)
            return {
                "ok": True,
                "id": fname,
                "title": (doc or {}).get("title") or title,
                "readonly": False,
                "chars": len(body),
                "chunks": (doc or {}).get("chunks", 0),
                "rebuilt": True,
            }

    def delete_doc(self, doc_id):
        with self._lock:
            s = self._find_source(doc_id)
            if not s:
                raise ValueError("知识库文档不存在：%s" % doc_id)
            if s["readonly"]:
                raise ValueError("系统文档 %s 为只读，不能删除" % doc_id)
            os.makedirs(self.recycle_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base = os.path.basename(s["path"])
            dest = os.path.join(self.recycle_dir, "知识库-%s-%s" % (stamp, base))
            n = 2
            while os.path.exists(dest):
                dest = os.path.join(self.recycle_dir,
                                    "知识库-%s-%d-%s" % (stamp, n, base))
                n += 1
            shutil.move(s["path"], dest)
            self._runtime = None
            self._sig = None
            self._ensure()
            return {"ok": True, "id": s["id"], "recycledTo": dest}

    def rebuild(self):
        with self._lock:
            data = self._build_data()
            self._save_index(data)
            self._runtime = self._make_runtime(data)
            self._sig = data["signature"]
            return self.status()


# ---------------------------------------------------------------------
# 默认单例
# ---------------------------------------------------------------------
_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def get_kb():
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = KnowledgeBase()
        return _DEFAULT


def search(query, top_k=5, doc_id=None):
    return get_kb().search(query, top_k=top_k, doc_id=doc_id)


def build_context(query, top_k=4):
    return get_kb().build_context(query, top_k=top_k)


def status(light=False):
    return get_kb().status(light=light)


def list_docs():
    return get_kb().list_docs()


def get_doc(doc_id):
    return get_kb().get_doc(doc_id)


def upsert_doc(title, content, doc_id=None):
    return get_kb().upsert_doc(title, content, doc_id=doc_id)


def delete_doc(doc_id):
    return get_kb().delete_doc(doc_id)


def rebuild():
    return get_kb().rebuild()


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "rebuild":
        print(json.dumps(rebuild(), ensure_ascii=False, indent=2))
    elif cmd == "search":
        q = " ".join(sys.argv[2:]) or "胜平负 概率"
        res = search(q, top_k=5)
        for i, h in enumerate(res, 1):
            print("%d. [%.3f] %s / %s" % (i, h["score"], h["title"], h["heading"]))
            print("   " + h["snippet"])
    elif cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
    else:
        print("用法: python knowledge_base.py [rebuild|status|search 查询词]")
