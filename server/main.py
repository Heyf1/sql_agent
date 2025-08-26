# -------------------------------------------------
# Starte mit:
#   uvicorn main:app --reload --host 127.0.0.1 --port 8000
# Benötigt:
#   pip install fastapi uvicorn duckdb pandas pydantic-settings langchain-community
# (Optional) für Ollama:
#   ollama serve && ollama pull gemma
# -------------------------------------------------

import re
import uuid
from typing import List, Optional, Tuple, Dict, Any

import duckdb
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

try:
    from langchain_community.chat_models import ChatOllama
except Exception:
    # Falls nicht verfügbar
    ChatOllama = None  # type: ignore

# ---------- Defaults ----------

DEFAULT_DB_PATH = r"C:\Users\Filip Heyda\Downloads\duckdb_cli-windows-amd64\mydata.duckdb"
DEFAULT_MODEL = "gemma"
DEFAULT_TEMPERATURE = 0.1
AUTO_FIX_ATTEMPTS = 2

FORMAT_RULES = (
    """
Du erzeugst **nur** eine SQL-Query (DuckDB) in einem ```sql ... ``` Codeblock. **Kein** Fließtext.
Regeln (wichtig bei JSON-Spalten):
- **Keine Platzhalter** wie '...'. Wenn kein Wert da ist, Bedingung weglassen.
- Strings immer **case-insensitive** vergleichen, z. B.: lower(category) = lower('...')
- JSON-Werte als Zahl mit **json_extract_string(...)** lesen (nicht json_extract / json_extract_scalar) und mit TRY_CAST nach DOUBLE parsen (Komma→Punkt).
- Nutze die Hilfs-Ausdrücke masse_num / dichte_num (Definitionen stehen unten) für Zahlvergleiche, z. B. ABS(masse_num - 1100) < 1e-6
- Für Ja/Nein-Fragen: SELECT EXISTS(SELECT 1 ... ) AS found
- Nur SELECT/WITH/EXPLAIN, keine DDL/DML/PRAGMA
"""
)

MASSE_NUM_EXPR = (
    "COALESCE("
    " try_cast(replace(json_extract_string(masse_kg,'$'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(masse_kg,'$[0]'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(masse_kg,'$.value'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(masse_kg,'$.masse'), ',', '.') AS DOUBLE),"
    " try_cast(replace(regexp_replace(json_extract_string(masse_kg,'$'), '[^0-9.,-]', ''), ',', '.') AS DOUBLE)"
    ")"
)

DICKE_NUM_EXPR = (
    "COALESCE("
    " try_cast(replace(json_extract_string(dicke_m,'$'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dicke_m,'$[0]'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dicke_m,'$.value'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dicke_m,'$.dicke'), ',', '.') AS DOUBLE),"
    " try_cast(replace(regexp_replace(json_extract_string(dicke_m,'$'), '[^0-9.,-]', ''), ',', '.') AS DOUBLE)"
    ")"
)

DICHTE_NUM_EXPR = (
    "COALESCE("
    " try_cast(replace(json_extract_string(dichte,'$'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dichte,'$[0]'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dichte,'$.value'), ',', '.') AS DOUBLE),"
    " try_cast(replace(json_extract_string(dichte,'$.dichte'), ',', '.') AS DOUBLE),"
    " try_cast(replace(regexp_replace(json_extract_string(dichte,'$'), '[^0-9.,-]', ''), ',', '.') AS DOUBLE)"
    ")"
)

FORBIDDEN_SQL = re.compile(
    r"(?is)^(insert|update|delete|drop|alter|create|attach|pragma|vacuum|copy|replace)\b"
)

# ---------- Models ----------


class CreateSession(BaseModel):
    db_path: Optional[str] = None
    model_name: Optional[str] = None
    temperature: Optional[float] = None


class ConnectIn(BaseModel):
    session_id: str
    db_path: str


class AskIn(BaseModel):
    session_id: str
    question: str


class RunSQLIn(BaseModel):
    session_id: str
    sql: str


# ---------- Session Store ----------


class Session:
    def __init__(self, db_path: str, model_name: str, temperature: float):
        self.db_path = db_path
        self.model_name = model_name
        self.temperature = temperature
        self.con: Optional[duckdb.DuckDBPyConnection] = None
        self.history: List[Dict[str, Any]] = []

    def llm(self):
        if ChatOllama is None:
            raise RuntimeError(
                "ChatOllama nicht verfügbar – bitte langchain-community installieren."
            )
        return ChatOllama(model=self.model_name, temperature=self.temperature)


SESSIONS: Dict[str, Session] = {}

# ---------- Helpers ----------


def extract_sql_from_llm(resp_text: str) -> str:
    # Versucht SQL zwischen ```sql ... ``` zu finden, sonst Rohtext
    m = re.search(r"```(?:sql|duckdb)?\s*(.*?)\s*```", resp_text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return resp_text.strip()


def _add_limit_if_needed(q: str) -> str:
    q_stripped = q.strip().rstrip(";")
    q_lower = q_stripped.lower()
    if q_lower.startswith("select") and " limit " not in q_lower and "exists(" not in q_lower:
        # optional: LIMIT 200 anhängen
        q_stripped = q_stripped + " LIMIT 200"
    return q_stripped


def _validate_sql_syntax(con: duckdb.DuckDBPyConnection, q: str) -> Optional[str]:
    try:
        q_to_check = q.strip().rstrip(";")
        if FORBIDDEN_SQL.match(q_to_check):
            return "Nur SELECT/EXPLAIN erlaubt."
        if not q_to_check.lower().startswith("explain"):
            q_to_check = "EXPLAIN " + q_to_check
        con.execute(q_to_check)
        return None
    except Exception as e:
        return str(e)


def get_schema_hint(con: duckdb.DuckDBPyConnection) -> str:
    try:
        tables = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' ORDER BY table_name"
            ).fetchall()
        ]
        parts = []
        for t in tables:
            cols = con.execute(
                """
                SELECT column_name, data_type FROM information_schema.columns
                WHERE table_schema='main' AND table_name = ?
                ORDER BY ordinal_position
                """,
                [t],
            ).fetchall()
            if not cols:
                continue
            col_str = ", ".join(f"{name} {dtype}" for name, dtype in cols)
            parts.append(f"CREATE TABLE {t} ({col_str});")
        return "\n".join(parts) if parts else "(keine Tabellen gefunden)"
    except Exception as e:
        return f"(Schema konnte nicht gelesen werden: {e})"


def _silent_autofix_sql(con: duckdb.DuckDBPyConnection, sql_in: str, schema_hint: str, llm) -> Tuple[str, Optional[str]]:
    candidate = _add_limit_if_needed(sql_in)
    err = _validate_sql_syntax(con, candidate)
    if err is None:
        return candidate, None

    for _ in range(AUTO_FIX_ATTEMPTS):
        fix_prompt = f"""Du bist ein SQL-Korrektur-Assistent für DuckDB.
Repariere **nur die Syntax** der folgenden SELECT-Query, ohne Semantik unnötig zu verändern.
Gib **nur** die finale SQL in einem ```sql ... ``` Codeblock zurück – keine Erklärungen.

Schema (nur Orientierung):
{schema_hint}

Regeln:
{FORMAT_RULES}

Fehlermeldung des Parsers:
{err}

Ursprüngliche SQL:
```sql
{candidate}
```"""
        try:
            if llm is None:
                break
            resp = llm.invoke(fix_prompt).content
        except Exception:
            break

        fixed_sql = extract_sql_from_llm(resp)
        fixed_sql = _add_limit_if_needed(fixed_sql)
        err2 = _validate_sql_syntax(con, fixed_sql)
        if err2 is None:
            return fixed_sql, None
        else:
            candidate, err = fixed_sql, err2

    return candidate, err


def execute_sql(con: duckdb.DuckDBPyConnection, q: str) -> Tuple[List[str], List[tuple], Optional[str], str]:
    original_q = q.strip()
    if FORBIDDEN_SQL.match(original_q.strip().rstrip(";")):
        return [], [], "Nur SELECT/EXPLAIN erlaubt.", original_q

    schema_hint = get_schema_hint(con)
    llm = None  # Autokorrektur ohne LLM hier
    final_sql, validation_error = _silent_autofix_sql(con, original_q, schema_hint, llm)

    if validation_error:
        return [], [], f"SQL-Fehler: {validation_error}", final_sql

    try:
        res = con.execute(final_sql)
        cols = [d[0] for d in res.description] if res.description else []
        rows = res.fetchall()
        return cols, rows, None, final_sql
    except Exception as e:
        return [], [], f"SQL-Fehler: {e}", final_sql


# ---------- Human answer helpers ----------

import math


def _bool_from_value(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        return s in ("true", "t", "1", "yes", "ja")
    return None


def _as_preview_rows(cols, rows, max_rows: int = 3, max_cols: int = 4) -> str:
    preview = []
    for r in rows[: max_rows or 0]:
        items = []
        for name, val in list(zip(cols or [], r or []))[: max_cols or 0]:
            try:
                txt = str(val)
            except Exception:
                txt = "<wert>"
            items.append(f"{name}={txt}")
        if items:
            preview.append(", ".join(items))
    return "; ".join(preview)


def make_human_answer(question: str, final_sql: str, cols, rows, error: Optional[str] = None) -> str:
    if error:
        return f"Fehler bei der Ausführung: {error}"

    ql = (final_sql or "").lower()
    is_exists = "select exists(" in ql

    # EXISTS-Spezialfall
    if is_exists:
        val = rows[0][0] if rows else None
        b = _bool_from_value(val)
        if b is True:
            return "Ja – die Bedingung ist erfüllt (EXISTS = TRUE)."
        if b is False:
            return "Nein – die Bedingung ist nicht erfüllt (EXISTS = FALSE)."
        # Fallback falls kein bool erkannt
        return "Ergebnis der EXISTS-Abfrage konnte nicht eindeutig interpretiert werden."

    # Heuristik: Ein-Zell-Ergebnis (Boolean/Count)
    if rows and len(rows) == 1 and cols:
        name0 = (cols[0] or "").strip().lower()
        val0 = rows[0][0]

        b = _bool_from_value(val0)  # boolean-artiges Ergebnis oder typische Spaltennamen
        if b is not None or name0 in ("found", "exists", "has", "ok", "present", "available"):
            if b is None:
                try:
                    b = bool(val0)
                except Exception:
                    b = None
            if b is True:
                return "Ja – es gibt mindestens einen passenden Datensatz."
            if b is False:
                return "Nein – kein passender Datensatz vorhanden."

        # COUNT-Ergebnis
        if isinstance(val0, (int, float)) and (
            name0 in ("count", "cnt", "anzahl", "total", "rowcount") or " count(" in ql or "count(" in ql
        ):
            n = int(val0)
            if n == 0:
                return "Keine Treffer gefunden."
            if n == 1:
                return "1 Treffer gefunden."
            return f"{n} Treffer gefunden."

    # Allgemeine Antworten
    n = len(rows or [])
    if n == 0:
        return "Keine Treffer gefunden."
    if n == 1:
        return f"1 Treffer gefunden: {_as_preview_rows(cols, rows, 1, 6)}."
    if n <= 5:
        return f"{n} Treffer gefunden. Beispiele: {_as_preview_rows(cols, rows, n, 4)}."
    return f"{n} Treffer gefunden. Verfeinere die Anfrage oder zeige eine Teilmenge an."


# ---------- FastAPI ----------

app = FastAPI(title="SQL-Agent API (DuckDB + Ollama)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/session")
def create_session(payload: CreateSession):
    session_id = str(uuid.uuid4())
    s = Session(
        db_path=payload.db_path or DEFAULT_DB_PATH,
        model_name=payload.model_name or DEFAULT_MODEL,
        temperature=payload.temperature if payload.temperature is not None else DEFAULT_TEMPERATURE,
    )
    SESSIONS[session_id] = s
    return {"session_id": session_id, "db_path": s.db_path, "model": s.model_name, "temperature": s.temperature}


@app.post("/connect")
def connect(payload: ConnectIn):
    s = SESSIONS.get(payload.session_id)
    if not s:
        raise HTTPException(404, "Unbekannte Session")
    try:
        s.con = duckdb.connect(payload.db_path)
        s.db_path = payload.db_path
        schema = get_schema_hint(s.con)
        return {"ok": True, "schema": schema}
    except Exception as e:
        raise HTTPException(500, f"DB-Verbindung fehlgeschlagen: {e}")


@app.get("/schema")
def schema(session_id: str):
    s = SESSIONS.get(session_id)
    if not s or s.con is None:
        raise HTTPException(400, "Nicht verbunden.")
    return {"schema": get_schema_hint(s.con)}


@app.post("/ask")
def ask(payload: AskIn):
    s = SESSIONS.get(payload.session_id)
    if not s or s.con is None:
        raise HTTPException(400, "Keine DB-Verbindung.")

    schema_hint = get_schema_hint(s.con)
    fmt_rules = (
        FORMAT_RULES
        + "Definiere die Hilfs-Ausdrücke und benutze sie bei Zahlenvergleichen:\n"
        + "- masse_num := " + MASSE_NUM_EXPR + "\n"
        + "- dicke_num := " + DICKE_NUM_EXPR + "\n"
        + "- dichte_num := " + DICHTE_NUM_EXPR + "\n"
        + "Beispiele:\n"
        + "- ABS(dicke_num - 0.15) < 1e-6\n"
        + "- ABS(dichte_num - 9.38) < 1e-6\n"
    )

    prompt = f"""Du bist ein SQL-Assistent für DuckDB.
Schema:
{schema_hint}

{fmt_rules}

Frage:
{payload.question}

Gib nur **eine** SQL-Query in ```sql ... ``` zurück.
"""

    try:
        if ChatOllama is None:
            raise RuntimeError("ChatOllama nicht verfügbar")
        llm = s.llm()
        resp_text = llm.invoke(prompt).content
    except Exception as e:
        raise HTTPException(500, f"LLM-Fehler: {e}")

    raw_sql = extract_sql_from_llm(resp_text)
    final_sql, validation_err = _silent_autofix_sql(s.con, raw_sql, schema_hint, s.llm() if ChatOllama else None)

    rows: List[tuple] = []
    cols: List[str] = []
    executed_sql: Optional[str] = None
    error_text: Optional[str] = validation_err

    if validation_err is None:
        c, r, err_exec, ex_sql = execute_sql(s.con, final_sql)
        cols, rows, executed_sql = c, r, ex_sql
        if err_exec:
            error_text = err_exec

    # Menschliche Kurzantwort erzeugen (ohne LLM, robust)
    answer = make_human_answer(payload.question, final_sql, cols, rows, error_text)

    result: Dict[str, Any] = {
        "sql": final_sql,
        "error": error_text,
        "rows": rows if not error_text else [],
        "cols": cols if not error_text else [],
        "executed_sql": executed_sql,
        "answer": answer,
    }

    s.history.append(
        {
            "type": "qa",
            "question": payload.question,
            "sql": final_sql,
            "error": error_text,
            "rows": len(rows or []),
            "cols": cols,
            "answer": answer,
        }
    )

    return result


@app.post("/run_sql")
def run_sql(payload: RunSQLIn):
    s = SESSIONS.get(payload.session_id)
    if not s or s.con is None:
        raise HTTPException(400, "Keine DB-Verbindung.")

    cols, rows, err_exec, executed_sql = execute_sql(s.con, payload.sql)

    # Menschliche Kurzantwort (ohne Frage-Kontext)
    answer = make_human_answer("", executed_sql or payload.sql, cols, rows, err_exec)

    item = {
        "type": "sql_only",
        "sql": executed_sql or payload.sql,
        "error": err_exec,
        "rows": len(rows) if rows else 0,
        "cols": cols,
        "answer": answer,
    }
    s.history.append(item)

    return {"rows": rows, "cols": cols, "error": err_exec, "executed_sql": executed_sql, "answer": answer}


@app.get("/history")
def history(session_id: str):
    s = SESSIONS.get(session_id)
    if not s:
        raise HTTPException(404, "Unbekannte Session")
    return {"items": s.history}
