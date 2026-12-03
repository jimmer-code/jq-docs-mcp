"""P2 retrieval engine for the JoinQuant documentation knowledge base."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Iterable

from rapidfuzz import fuzz

from .db import extract_cjk_bigrams
from .glossary import TABLE_ALIASES, expand as glossary_expand, normalize_table_alias

K_CHANNEL = 20
RRF_K = 60
BM25_W = (0.0, 0.0, 12.0, 6.0, 1.0, 3.5)
CHANNEL_W = {"exact": 2.0, "scoped": 1.5, "alias": 0.75, "fts": 1.0, "fuzzy": 0.5}
FUZZY_CUTOFF = 82.0
CORRECT_CUTOFF = 85.0
CORRECT_MARGIN = 6.0

ASCII_RUN = re.compile(r"[A-Za-z][A-Za-z0-9_.]*")
CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
FIELD_CUES = ("字段", "列名", "哪一列", "哪个列", "是哪个列", "叫什么名字", "叫什么")
TABLE_CUES = ("哪张表", "哪个表", "数据表", "表名", "什么表", "哪张数据表")
ASCII_STOP = {
    "the", "a", "an", "is", "are", "of", "to", "in", "on", "for", "and", "or",
    "what", "how", "which", "does", "do", "can", "it", "api", "jq", "joinquant", "python",
}
QUERY_STOP_PHRASES = [
    "的完整调用方式", "完整调用方式", "调用方式", "怎么用", "怎么取", "怎么写", "怎么填",
    "能不能", "是不是", "应该用哪个", "应该用", "应该换成", "对应哪个", "在哪里", "在哪个",
    "叫什么", "叫什么名字", "有什么区别", "是什么", "有什么", "怎么", "如何", "哪个", "哪些",
    "什么", "为什么", "多少", "是否", "可以", "一般", "以及", "对应", "相关", "说明", "用法", "写法",
]


@dataclass
class SearchHit:
    entity_id: str
    entity_type: str
    score: float
    title: str
    subtitle: str
    warning_count: int = 0
    has_future_warning: bool = False
    table_name: str | None = None
    column_name: str | None = None
    doc_id: str | None = None
    object_name: str | None = None
    signature: str | None = None


def _row_get(row, key: str, default=""):
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def _one_line(text: str, max_len: int = 120) -> str:
    value = re.sub(r"\s+", " ", text or "").strip()
    return value if len(value) <= max_len else value[: max_len - 1].rstrip() + "…"


def _strip_query_noise(query: str) -> str:
    q = query or ""
    for phrase in QUERY_STOP_PHRASES:
        q = q.replace(phrase, " ")
    return q


def _ascii_tokens(text: str, min_len: int = 2) -> list[str]:
    out: list[str] = []
    for match in ASCII_RUN.findall(text or ""):
        token = match.lower().strip(".")
        if len(token) < min_len or token in ASCII_STOP:
            continue
        out.append(token)
        if "_" in token or "." in token:
            for part in re.split(r"[_.]", token):
                if len(part) >= min_len and part not in ASCII_STOP:
                    out.append(part)
    return list(dict.fromkeys(out))


def _normalize_type(entity_type: str | None) -> str:
    value = (entity_type or "").strip().lower()
    return {
        "func": "function", "function": "function",
        "col": "column", "column": "column", "table_column": "column",
        "table": "table", "obj": "object", "object": "object",
    }.get(value, value)


def _quote_token(token: str) -> str:
    return '"' + token.replace('"', "") + '"'


def _fts_match_expr(idents: Iterable[str], cjk: Iterable[str]) -> str:
    def quoted(tokens: Iterable[str]) -> str:
        seen, parts = set(), []
        for token in tokens:
            token = token.strip().lower()
            if not token or token in seen:
                continue
            seen.add(token)
            parts.append(_quote_token(token))
        return " OR ".join(parts)

    groups = []
    ident = quoted(idents)
    cjk_expr = quoted(cjk)
    if ident:
        groups.append(f"(title : ({ident}) OR keywords : ({ident}) OR body : ({ident}))")
    if cjk_expr:
        groups.append(f"cjk_bigrams : ({cjk_expr})")
    return " OR ".join(groups)


class SearchEngine:
    """FTS5 + glossary + rapidfuzz weighted-RRF search over one SQLite connection."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self._meta: dict[str, dict] = {}
        self._fts_rows: dict[str, dict] = {}
        self._name_to_keys: dict[str, list[str]] = {}
        self._table_lookup: dict[str, str] = {}
        self._function_lookup: dict[str, str] = {}
        self._object_lookup: dict[str, str] = {}
        self._load_metadata()

    # ------------------------------------------------------------------ cache
    def _register_name(self, name: str | None, key: str) -> None:
        if not name:
            return
        normalized = str(name).strip().lower()
        if not normalized:
            return
        keys = self._name_to_keys.setdefault(normalized, [])
        if key not in keys:
            keys.append(key)

    def _add_meta(self, key: str, entity_type: str, name: str, subtitle: str, **extra) -> None:
        meta = {
            "key": key,
            "type": entity_type,
            "name": name,
            "title": name,
            "subtitle": _one_line(subtitle),
            "warning_count": 0,
            "has_future_warning": False,
            "table_name": None,
            "column_name": None,
            "doc_id": None,
            "object_name": None,
            "signature": None,
        }
        meta.update(extra)
        meta["search_text"] = " ".join(
            str(x) for x in [name, meta.get("subtitle", ""), meta.get("description", ""), meta.get("chinese_name", "")] if x
        ).lower()
        self._meta[key] = meta

    def _load_metadata(self) -> None:
        warning_stats: dict[str, dict[str, object]] = {}
        try:
            for row in self.conn.execute("SELECT doc_id, category, content FROM api_warnings"):
                stat = warning_stats.setdefault(row["doc_id"], {"count": 0, "future": False})
                stat["count"] = int(stat["count"]) + 1
                text = f"{_row_get(row, 'category')} {_row_get(row, 'content')}".lower()
                if "未来" in text or "future" in text or "lookahead" in text:
                    stat["future"] = True
        except sqlite3.OperationalError:
            pass

        try:
            for row in self.conn.execute("SELECT * FROM api_docs"):
                doc_id = row["id"]
                key = f"function:{doc_id}"
                stat = warning_stats.get(doc_id, {"count": 0, "future": False})
                subtitle = row["chinese_name"] or row["description"] or ""
                display_name = row["function_name"] if row["namespace"] in {"core", "jqdata"} else doc_id
                self._add_meta(
                    key, "function", display_name, subtitle,
                    doc_id=doc_id,
                    function_name=row["function_name"],
                    namespace=row["namespace"] or "",
                    chinese_name=row["chinese_name"] or "",
                    description=row["description"] or "",
                    signature=row["call_signature"] or "",
                    warning_count=int(stat["count"]),
                    has_future_warning=bool(stat["future"]),
                )
                self._function_lookup[doc_id.lower()] = doc_id
                self._function_lookup[row["function_name"].lower()] = doc_id
                self._register_name(doc_id, key)
                self._register_name(row["function_name"], key)
        except sqlite3.OperationalError:
            pass

        try:
            for row in self.conn.execute("SELECT * FROM api_objects"):
                name = row["object_name"]
                key = f"object:{name}"
                subtitle = row["chinese_name"] or row["description"] or ""
                self._add_meta(
                    key, "object", name, subtitle,
                    object_name=name,
                    chinese_name=row["chinese_name"] or "",
                    description=row["description"] or "",
                )
                self._object_lookup[name.lower()] = name
                self._register_name(name, key)
        except sqlite3.OperationalError:
            pass

        try:
            for row in self.conn.execute("SELECT * FROM doc_tables"):
                table = row["table_name"]
                key = f"table:{table}"
                subtitle = row["chinese_name"] or row["description"] or ""
                self._add_meta(
                    key, "table", table, subtitle,
                    table_name=table,
                    chinese_name=row["chinese_name"] or "",
                    description=row["description"] or "",
                    module=row["module"] or "",
                )
                self._table_lookup[table.lower()] = table
                self._register_name(table, key)
        except sqlite3.OperationalError:
            pass

        try:
            for row in self.conn.execute("SELECT * FROM table_columns ORDER BY table_name, id"):
                table, column = row["table_name"], row["column_name"]
                key = f"column:{table}.{column}"
                subtitle = row["meaning"] or row["description"] or ""
                self._add_meta(
                    key, "column", f"{table}.{column}", subtitle,
                    table_name=table,
                    column_name=column,
                    column_type=row["column_type"] or "",
                    meaning=row["meaning"] or "",
                    description=row["description"] or "",
                )
                self._register_name(column, key)
                self._register_name(f"{table}.{column}", key)
        except sqlite3.OperationalError:
            pass

        self._name_list = sorted(self._name_to_keys)
        self._load_fts_rows()

    def _split_prefixed_entity(self, entity_type: str, entity_id: str) -> tuple[str, str]:
        etype = _normalize_type(entity_type)
        raw = (entity_id or "").strip()
        if raw.startswith("jqdocs://"):
            raw = "jq://" + raw[len("jqdocs://"):]
        if raw.startswith("jq://"):
            parts = [p for p in raw[len("jq://"):].split("/") if p]
            if parts:
                kind = _normalize_type(parts[0])
                if kind in {"function", "table", "object"} and len(parts) >= 2:
                    etype = kind
                    raw = parts[-1]
                elif kind == "column" and len(parts) >= 3:
                    etype = "column"
                    raw = f"{parts[-2]}.{parts[-1]}"
        match = re.match(r"^(function|func|table|column|col|object|obj)[:/](.+)$", raw, re.IGNORECASE)
        if match:
            etype = _normalize_type(match.group(1))
            raw = match.group(2)
        return etype, raw

    def _canonical_key(self, entity_type: str, entity_id: str) -> str:
        etype, raw = self._split_prefixed_entity(entity_type, entity_id)
        if etype == "function":
            doc_id = self._function_lookup.get(raw.lower(), raw)
            return f"function:{doc_id}"
        if etype == "object":
            obj = self._object_lookup.get(raw.lower(), raw)
            return f"object:{obj}"
        if etype == "table":
            table = self._table_lookup.get(raw.lower(), raw)
            return f"table:{table}"
        if etype == "column":
            value = raw
            if "/" in value and "." not in value:
                head, _, tail = value.rpartition("/")
                value = f"{head}.{tail}"
            table, sep, column = value.rpartition(".")
            if not sep:
                table, column = "", value
            else:
                table = self._table_lookup.get(table.lower(), table)
            return f"column:{table}.{column}" if table else f"column:{column}"
        return f"{etype}:{raw}"

    def _load_fts_rows(self) -> None:
        try:
            rows = self.conn.execute(
                "SELECT rowid, entity_id, entity_type, title, keywords, body, cjk_bigrams FROM fts_entities"
            ).fetchall()
        except sqlite3.OperationalError:
            return
        for row in rows:
            key = self._canonical_key(row["entity_type"], row["entity_id"])
            stored = {
                "entity_id": row["entity_id"],
                "entity_type": _normalize_type(row["entity_type"]),
                "title": row["title"] or "",
                "keywords": row["keywords"] or "",
                "body": row["body"] or "",
                "cjk_bigrams": row["cjk_bigrams"] or "",
            }
            self._fts_rows[key] = stored
            if key not in self._meta:
                etype = stored["entity_type"] or key.split(":", 1)[0]
                name = stored["title"] or key.split(":", 1)[1]
                extra: dict[str, object] = {}
                if etype == "function":
                    extra["doc_id"] = key.split(":", 1)[1]
                elif etype == "object":
                    extra["object_name"] = key.split(":", 1)[1]
                elif etype == "table":
                    extra["table_name"] = key.split(":", 1)[1]
                elif etype == "column":
                    tail = key.split(":", 1)[1]
                    table, _, column = tail.rpartition(".")
                    extra.update(table_name=table or None, column_name=column or tail)
                self._add_meta(key, etype, name, stored["keywords"] or stored["body"], **extra)

    # ------------------------------------------------------------ tokenization
    def _query_tokens(self, query: str) -> tuple[list[str], list[str]]:
        q = _strip_query_noise(query)
        idents = _ascii_tokens(q, 3)
        cjk = extract_cjk_bigrams(q).split()
        return idents, list(dict.fromkeys(cjk))

    def _correct_identifiers(self, idents: list[str]) -> list[str]:
        out: list[str] = []
        for token in idents:
            out.append(token)
            if token in self._name_to_keys or len(token) < 5:
                continue
            candidates = []
            for name in self._name_list:
                if not name or name[0] != token[0] or abs(len(name) - len(token)) > 3:
                    continue
                score = fuzz.ratio(token, name)
                candidates.append((name, score))
            candidates.sort(key=lambda item: -item[1])
            if not candidates:
                continue
            best, best_score = candidates[0]
            runner_up = candidates[1][1] if len(candidates) > 1 else 0.0
            if best_score >= CORRECT_CUTOFF and best_score - runner_up >= CORRECT_MARGIN:
                out.append(best)
        return list(dict.fromkeys(out))

    # ---------------------------------------------------------------- channels
    def _fts_rows_for(self, idents: list[str], cjk: list[str], limit: int = K_CHANNEL) -> list[str]:
        expr = _fts_match_expr(idents, cjk)
        if not expr:
            return []
        sql = (
            "SELECT entity_id, entity_type, bm25(fts_entities, ?, ?, ?, ?, ?, ?) AS rank "
            "FROM fts_entities WHERE fts_entities MATCH ? ORDER BY rank LIMIT ?"
        )
        try:
            rows = self.conn.execute(sql, (*BM25_W, expr, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        keys: list[str] = []
        for row in rows:
            key = self._canonical_key(row["entity_type"], row["entity_id"])
            if key not in keys:
                keys.append(key)
        return keys

    def _exact(self, idents: list[str], limit: int = K_CHANNEL) -> list[str]:
        hits: list[str] = []
        names = sorted(self._name_to_keys)
        for token in idents:
            for key in self._name_to_keys.get(token, []):
                hits.append(key)
        for token in idents:
            if len(token) < 4:
                continue
            for name in names:
                if name != token and name.startswith(token):
                    hits.extend(self._name_to_keys[name])
        return list(dict.fromkeys(hits))[:limit]

    def _fuzzy(self, idents: list[str], limit: int = K_CHANNEL) -> list[str]:
        scores: dict[str, float] = {}
        for token in idents:
            if len(token) < 4:
                continue
            candidates: list[tuple[str, float]] = []
            for name in self._name_list:
                if not name or name[0] != token[0] or abs(len(name) - len(token)) > 4:
                    continue
                score = max(float(fuzz.ratio(token, name)), float(fuzz.WRatio(token, name)) * 0.96)
                candidates.append((name, score))
            candidates.sort(key=lambda item: -item[1])
            for name, score in candidates[:6]:
                if score < FUZZY_CUTOFF:
                    continue
                for key in self._name_to_keys.get(name, []):
                    scores[key] = max(scores.get(key, 0.0), score)
        return [key for key, _ in sorted(scores.items(), key=lambda item: -item[1])][:limit]

    def _table_for_token(self, token: str) -> str | None:
        normalized = normalize_table_alias(token)
        if normalized in self._table_lookup:
            return self._table_lookup[normalized]
        alias = TABLE_ALIASES.get(normalized)
        if alias and alias.lower() in self._table_lookup:
            return self._table_lookup[alias.lower()]
        return None

    def _split_table_constraints(self, idents: list[str]) -> tuple[list[str], list[str]]:
        constraints: list[str] = []
        rest: list[str] = []
        for token in idents:
            table = self._table_for_token(token)
            if table:
                constraints.append(table)
            else:
                rest.append(token)
        return list(dict.fromkeys(constraints)), rest

    def _resolve_hint(self, hint: str) -> list[str]:
        etype, raw = self._split_prefixed_entity("", hint)
        if not etype:
            if re.match(r"^(function|func|table|column|col|object|obj)[:/]", hint, re.IGNORECASE):
                etype, raw = self._split_prefixed_entity("", hint)
            elif hint.lower() in self._name_to_keys:
                return self._name_to_keys[hint.lower()]
        if not etype:
            return []
        key = self._canonical_key(etype, raw)
        return [key] if key in self._meta else []

    def _scoped(self, idents: list[str], cjk: list[str], tables: list[str]) -> list[list[str]]:
        if not tables:
            return []
        keys = self._fts_rows_for(idents, cjk, limit=K_CHANNEL * 4)
        out = []
        for table in tables:
            wanted = table.lower()
            scoped = []
            for key in keys:
                meta = self._meta.get(key, {})
                table_name = (meta.get("table_name") or "").lower()
                if table_name == wanted:
                    scoped.append(key)
            out.append(scoped)
        return out

    def _sql_fallback(self, query: str, idents: list[str]) -> list[str]:
        stripped = _strip_query_noise(query)
        terms = [t for t in idents if len(t) >= 3]
        terms.extend(run for run in CJK_RUN.findall(stripped) if len(run) >= 2)
        terms.extend(t for t in extract_cjk_bigrams(stripped).split() if len(t) >= 2)
        terms = list(dict.fromkeys(terms))
        if not terms:
            return []
        scores: dict[str, int] = {}
        for key, meta in self._meta.items():
            haystack = meta.get("search_text", "")
            score = sum(1 for term in terms if term.lower() in haystack)
            if score >= (2 if not idents else 1):
                scores[key] = score
        return [key for key, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:K_CHANNEL]]

    # ---------------------------------------------------------------- ranking
    def _intent(self, query: str, idents: list[str]) -> str | None:
        raw_idents = re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", query or "")
        for raw in raw_idents:
            if f"object:{raw}" in self._meta:
                return "object"
        if "对象" in (query or ""):
            for token in idents:
                if any(key.startswith("object:") for key in self._name_to_keys.get(token, [])):
                    return "object"
        for token in idents:
            if any(key.startswith("function:") for key in self._name_to_keys.get(token, [])):
                return "function"
        for token in idents:
            if any(key.startswith("object:") for key in self._name_to_keys.get(token, [])):
                return "object"
        if any(cue in query for cue in FIELD_CUES):
            return "column"
        if any(cue in query for cue in TABLE_CUES):
            return "table"
        return None

    @staticmethod
    def _apply_intent(keys: list[str], kind: str | None) -> list[str]:
        if not kind:
            return keys
        preferred = [key for key in keys if key.split(":", 1)[0] == kind]
        rest = [key for key in keys if key.split(":", 1)[0] != kind]
        return preferred + rest

    def _candidate_label_text(self, key: str) -> str:
        meta = self._meta.get(key, {})
        fts = self._fts_rows.get(key, {})
        return " ".join(
            str(x) for x in [meta.get("title", ""), meta.get("subtitle", ""), fts.get("title", ""), fts.get("keywords", "")] if x
        )

    def _phrase_adjustment(self, key: str, query: str) -> float:
        query_compact = re.sub(r"\s+", "", query or "")
        if not query_compact or not CJK_RUN.search(query_compact):
            return 0.0
        label = self._candidate_label_text(key)
        phrases = []
        for source in [self._meta.get(key, {}).get("subtitle", ""), self._meta.get(key, {}).get("title", ""), label]:
            for phrase in CJK_RUN.findall(str(source)):
                if len(phrase) >= 2 and phrase not in phrases:
                    phrases.append(phrase)
        query_fragments: list[str] = []
        for run in CJK_RUN.findall(query_compact):
            max_len = min(8, len(run))
            for size in range(max_len, 3, -1):
                for index in range(0, len(run) - size + 1):
                    fragment = run[index:index + size]
                    if fragment not in query_fragments:
                        query_fragments.append(fragment)
        phrases.extend(fragment for fragment in query_fragments if fragment in label and fragment not in phrases)
        adjustment = 0.0
        for phrase in sorted(phrases, key=len, reverse=True)[:4]:
            positive_context = False
            start = 0
            while True:
                index = query_compact.find(phrase, start)
                if index < 0:
                    break
                preceding = query_compact[index - 1] if index > 0 else ""
                if preceding not in {"非", "不"}:
                    positive_context = True
                    break
                start = index + 1
            if positive_context:
                adjustment += min(14.0, 4.0 + len(phrase) * 0.8)
                if "非" not in query_compact and f"非{phrase}" in label:
                    adjustment -= 18.0
                if "不" not in query_compact and f"不{phrase}" in label:
                    adjustment -= 10.0
        return adjustment

    def _make_hit(self, key: str, score: float) -> SearchHit:
        meta = self._meta.get(key, {})
        fts = self._fts_rows.get(key, {})
        entity_type = meta.get("type") or key.split(":", 1)[0]
        title = meta.get("title") or fts.get("title") or key.split(":", 1)[1]
        if entity_type == "column" and meta.get("table_name") and meta.get("column_name"):
            title = f"{meta['table_name']}.{meta['column_name']}"
        subtitle = meta.get("subtitle") or fts.get("keywords") or ""
        return SearchHit(
            entity_id=fts.get("entity_id") or key,
            entity_type=entity_type,
            score=round(float(score), 4),
            title=title,
            subtitle=subtitle,
            warning_count=int(meta.get("warning_count") or 0),
            has_future_warning=bool(meta.get("has_future_warning")),
            table_name=meta.get("table_name"),
            column_name=meta.get("column_name"),
            doc_id=meta.get("doc_id"),
            object_name=meta.get("object_name"),
            signature=meta.get("signature") or meta.get("column_type") or meta.get("module") or entity_type,
        )

    def search(self, query: str, entity_type: str = "all", limit: int = 5) -> list[SearchHit]:
        requested_type = _normalize_type(entity_type or "all")
        if requested_type not in {"all", "function", "table", "column", "object"}:
            raise ValueError("entity_type must be one of: all, function, table, column, object")
        limit = max(1, int(limit))
        if not (query or "").strip():
            return []

        idents, cjk = self._query_tokens(query)
        idents = self._correct_identifiers(idents)
        intent = self._intent(query, idents)
        surfaces, expansion_terms, hints = glossary_expand(query)
        del surfaces

        constraints, idents = self._split_table_constraints(idents)
        for hint in hints:
            if hint.lower().startswith(("table:", "func:table", "table/")):
                table = self._table_for_token(hint.split(":", 1)[1])
                if table:
                    constraints.append(table)
        constraints = list(dict.fromkeys(constraints))
        constraint_set = {table.lower() for table in constraints}

        remaining_terms: list[str] = []
        for term in expansion_terms:
            table = self._table_for_token(term)
            if table:
                if table.lower() not in constraint_set:
                    constraints.append(table)
                    constraint_set.add(table.lower())
            else:
                remaining_terms.append(term)

        expansion_idents = [t.lower() for t in remaining_terms if not CJK_RUN.search(t)]
        expansion_cjk_text = " ".join(t for t in remaining_terms if CJK_RUN.search(t))
        expansion_cjk = extract_cjk_bigrams(expansion_cjk_text).split() if expansion_cjk_text else []

        hint_keys: list[str] = []
        for hint in hints:
            if hint.lower().startswith("table:"):
                continue
            for key in self._resolve_hint(hint):
                if key not in hint_keys:
                    hint_keys.append(key)
        alias_fts = self._fts_rows_for(expansion_idents, expansion_cjk)
        alias_ids = hint_keys + [key for key in alias_fts if key not in hint_keys]

        scoped = self._scoped(idents, cjk, constraints)
        channels = [
            ("exact", self._exact(idents)),
            ("alias", alias_ids),
            ("fts", self._fts_rows_for(idents, cjk)),
            ("fuzzy", self._fuzzy(idents)),
        ]
        channels.extend(("scoped", channel) for channel in scoped)

        scores: dict[str, float] = {}
        first_seen: dict[str, int] = {}
        for channel_name, channel in channels:
            weight = CHANNEL_W[channel_name]
            for rank, key in enumerate(channel, start=1):
                if key not in self._meta:
                    continue
                scores[key] = scores.get(key, 0.0) + weight / (RRF_K + rank)
                first_seen.setdefault(key, len(first_seen))

        if not scores:
            for rank, key in enumerate(self._sql_fallback(query, idents), start=1):
                scores[key] = 0.25 / (RRF_K + rank)
                first_seen.setdefault(key, len(first_seen))

        constraint_rank = {table.lower(): rank for rank, table in enumerate(constraints)}
        adjusted: dict[str, float] = {}
        for key, score in scores.items():
            final = score * 1000.0 + self._phrase_adjustment(key, query)
            meta = self._meta.get(key, {})
            table_rank = constraint_rank.get((meta.get("table_name") or "").lower())
            if table_rank is not None:
                final += max(4.0, 10.0 - table_rank * 3.0)
            if meta.get("type") == "function":
                namespace = meta.get("namespace") or ""
                if namespace == "core":
                    final += 6.0
                elif namespace == "jqdata":
                    final += 5.0
            adjusted[key] = final

        ordered_keys = [
            key for key, _ in sorted(adjusted.items(), key=lambda item: (-item[1], first_seen.get(item[0], 9999), item[0]))
        ]
        ordered_keys = self._apply_intent(ordered_keys, intent)
        if requested_type != "all":
            ordered_keys = [key for key in ordered_keys if key.split(":", 1)[0] == requested_type]
        return [self._make_hit(key, adjusted[key]) for key in ordered_keys[:limit]]

    # -------------------------------------------------------------- suggestions
    def suggest_functions(self, name: str, limit: int = 5) -> list[str]:
        query = (name or "").strip()
        if not query:
            return []
        choices: list[tuple[str, str]] = []
        try:
            rows = self.conn.execute("SELECT id, function_name, namespace FROM api_docs").fetchall()
            for row in rows:
                display = row["function_name"] if row["namespace"] in {"core", "jqdata"} else row["id"]
                choices.append((row["id"], display))
                choices.append((row["function_name"], display))
        except sqlite3.OperationalError:
            rows = []
        try:
            for row in self.conn.execute("SELECT object_name FROM api_objects"):
                choices.append((row["object_name"], row["object_name"]))
        except sqlite3.OperationalError:
            pass
        scored: dict[str, float] = {}
        display_namespace: dict[str, str] = {}
        for candidate, canonical in choices:
            score = float(fuzz.WRatio(query, candidate))
            scored[canonical] = max(scored.get(canonical, 0.0), score)
        for row in rows:
            display = row["function_name"] if row["namespace"] in {"core", "jqdata"} else row["id"]
            display_namespace[display] = row["namespace"] or ""
        priority = {"core": 0, "jqdata": 1, "stock": 2}
        return [
            item for item, _ in sorted(
                scored.items(),
                key=lambda kv: (-kv[1], priority.get(display_namespace.get(kv[0], ""), 5), kv[0]),
            )[: max(1, int(limit))]
        ]

    def suggest_tables(self, name: str, limit: int = 5) -> list[str]:
        query = (name or "").strip()
        if not query:
            return []
        try:
            tables = [row["table_name"] for row in self.conn.execute("SELECT table_name FROM doc_tables")]
        except sqlite3.OperationalError:
            tables = []
        if not tables:
            return []
        normalized = normalize_table_alias(query)
        suggestions: dict[str, float] = {}
        alias = TABLE_ALIASES.get(normalized)
        if alias:
            for table in tables:
                if table.lower() == alias.lower():
                    suggestions[table] = 100.0
        for table in tables:
            suggestions[table] = max(suggestions.get(table, 0.0), float(fuzz.WRatio(query, table)))
        return [
            item for item, _ in sorted(suggestions.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, int(limit))]
        ]
