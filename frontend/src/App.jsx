import React, { useEffect, useMemo, useRef, useState } from "react";

const API_BASE = "http://localhost:8000";
const DEFAULT_DB = "C\\Users\\Filip Heyda\\Downloads\\duckdb_cli-windows-amd64\\mydata.duckdb";


// Kleine UI-Helfer
const cls = (...xs) => xs.filter(Boolean).join(" ");

function Dot({ ok }) {
  return <span className={cls("inline-block h-2 w-2 rounded-full", ok ? "bg-emerald-500" : "bg-red-500")} />;
}

function Spinner({ size = 20, label }) {
  return (
    <div className="flex items-center gap-2 text-neutral-300">
      <svg width={size} height={size} viewBox="0 0 24 24" className="animate-spin">
        <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" fill="none" opacity="0.2" />
        <path d="M22 12a10 10 0 0 0-10-10" stroke="currentColor" strokeWidth="4" fill="none" />
      </svg>
      {label && <span className="text-sm">{label}</span>}
    </div>
  );
}

function LoadingOverlay({ show, text = "Bitte warten…" }) {
  if (!show) return null;
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/40 backdrop-blur-sm">
      <div className="px-5 py-4 rounded-2xl bg-neutral-900 border border-neutral-800 shadow-xl">
        <Spinner label={text} />
      </div>
    </div>
  );
}

// Session (auto erstellen & wiederverwenden)
function useSession() {
  const [sessionId, setSessionId] = React.useState(() => localStorage.getItem("sql_agent_session") || "");

  const createNewSession = async () => {
    const r = await fetch(API_BASE + "/session", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    const d = await r.json();
    setSessionId(d.session_id);
    localStorage.setItem("sql_agent_session", d.session_id);
    return d.session_id;
  };

  React.useEffect(() => { if (!sessionId) { createNewSession().catch(console.error); } }, [sessionId]);
  return { sessionId, createNewSession };
}

export default function App() {
  const { sessionId, createNewSession } = useSession();

  // Minimalzustand
  const [dbPath, setDbPath] = useState(() => localStorage.getItem("sql_agent_db_path") || DEFAULT_DB);
  useEffect(() => { localStorage.setItem("sql_agent_db_path", dbPath); }, [dbPath]);
  const [schema, setSchema] = useState("");

  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState([]);

  // Eingabe-Modus: "chat" (Text) oder "sql"
  const [mode, setMode] = useState("chat");
  const [question, setQuestion] = useState("");
  const [sqlText, setSqlText] = useState("");

  // Einstellungen (Modal)
  const [settingsOpen, setSettingsOpen] = useState(false);

  const chatRef = useRef(null);
  useEffect(() => { if (chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight; }, [history, busy]);

  const connected = useMemo(() => !!schema && !!sessionId, [schema, sessionId]);

  async function connect(auto = false) {
    if (!sessionId) return;
    setBusy(true);
    try {
      let sid = sessionId;
      let r = await fetch(API_BASE + "/connect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, db_path: dbPath || DEFAULT_DB }) });
      if (r.status === 404) {
        sid = await createNewSession();
        r = await fetch(API_BASE + "/connect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, db_path: dbPath || DEFAULT_DB }) });
      }
      const d = await r.json();
      if (d.ok) setSchema(d.schema);
      else if (!auto && d.detail) console.warn(d.detail);
    } finally { setBusy(false); }
  }

  async function refreshSchema() {
    if (!sessionId) return;
    const r = await fetch(API_BASE + "/schema?session_id=" + sessionId);
    const d = await r.json();
    setSchema(d.schema || "");
  }

  async function loadHistory() {
    if (!sessionId) return;
    const r = await fetch(API_BASE + "/history?session_id=" + sessionId);
    const d = await r.json();
    setHistory(d.items || []);
  }

  useEffect(() => { if (!sessionId) return; loadHistory(); if (dbPath && !schema) { connect(true); } }, [sessionId]);

  async function ask() {
    if (!question.trim()) return;
    setBusy(true);
    try {
      let sid = sessionId || await createNewSession();
      let r = await fetch(API_BASE + "/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, question: question }) });
      if (r.status === 404) { sid = await createNewSession(); r = await fetch(API_BASE + "/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, question: question }) }); }
      await loadHistory();
      setQuestion("");
    } finally { setBusy(false); }
  }

  async function runSql() {
    if (!sqlText.trim()) return;
    setBusy(true);
    try {
      let sid = sessionId || await createNewSession();
      let r = await fetch(API_BASE + "/run_sql", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, sql: sqlText }) });
      if (r.status === 404) { sid = await createNewSession(); r = await fetch(API_BASE + "/run_sql", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: sid, sql: sqlText }) }); }
      await loadHistory();
      // SQL Eingabe beibehalten, Nutzer passt oft nur leicht an
    } finally { setBusy(false); }
  }

  function onKeyDownChat(e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (!busy && connected) ask(); }
  }
  function onKeyDownSql(e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "enter") { e.preventDefault(); if (!busy && connected) runSql(); }
  }

  // -----------------------------
  // UI
  // -----------------------------
  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-100 flex flex-col">
      <LoadingOverlay show={busy} text="Arbeite…" />

      {/* Top Bar */}
      <header className="border-b border-neutral-800 px-4 py-3 sticky top-0 z-30 bg-neutral-950/70 backdrop-blur">
        <div className="max-w-5xl mx-auto flex items-center justify-between gap-3">
          {/* Links: kleiner Settings-Button */}
          <div className="flex items-center gap-2">
            <button onClick={() => setSettingsOpen(true)} className="h-8 w-8 grid place-items-center rounded-lg bg-neutral-900 border border-neutral-800 hover:border-neutral-700" title="Einstellungen">
              ⚙️
            </button>
            <div className="text-sm font-medium">SQL‑Agent</div>
          </div>
          {/* Rechts: Verbindungsstatus */}
          <div className="text-xs px-2 py-1 rounded-full border border-neutral-700 bg-neutral-900 flex items-center gap-2">
            <Dot ok={connected} />
            <span>{connected ? "Verbunden" : "Nicht verbunden"}</span>
          </div>
        </div>
      </header>

      {/* Verlauf (kompakt) */}
      <main className="max-w-3xl w-full mx-auto px-4 flex-1 flex flex-col gap-3">
        <div ref={chatRef} className="flex-1 overflow-y-auto flex flex-col gap-3 py-3">
          {history.length === 0 && (
            <div className="text-center text-neutral-400 mt-6 text-sm">Stell eine Frage oder öffne ⚙️, um die Datenbank zu verbinden.</div>
          )}

          {/* neueste unten: keine reverse() */}
          {history.map((item, idx) => (
            <div key={idx} className="rounded-xl border border-neutral-800 bg-neutral-900/60 p-3">
              {item.type === "qa" ? (
                <>
                  {item.question && (
                    <div className="text-sm mb-1"><span className="text-neutral-400">Frage:</span> {item.question}</div>
                  )}
                  {item.answer && (
                    <div className="text-sm leading-relaxed">{item.answer}</div>
                  )}
                </>
              ) : (
                <>
                  <div className="text-xs text-neutral-400 mb-1">SQL ausgeführt</div>
                  {item.answer && <div className="text-sm leading-relaxed">{item.answer}</div>}
                </>
              )}

              {/* Details erst aufklappen → SQL nur bei Bedarf sichtbar */}
              <details className="mt-2">
                <summary className="text-xs text-neutral-400 cursor-pointer">Details</summary>
                <div className="mt-2 text-xs text-neutral-300">
                  {item.sql && (
                    <>
                      <div className="mb-1 text-neutral-400">SQL</div>
                      <pre className="p-2 rounded-lg bg-neutral-950 border border-neutral-800 overflow-x-auto whitespace-pre-wrap">{item.sql}</pre>
                    </>
                  )}
                  {typeof item.rows === 'number' && (
                    <div className="mt-2 text-neutral-400">Zeilen: {item.rows}</div>
                  )}
                  {item.error && (
                    <div className="mt-2 text-red-400">Fehler: {item.error}</div>
                  )}
                </div>
              </details>
            </div>
          ))}
        </div>

        {/* Composer: klein & simpel */}
        <div className="sticky bottom-0 bg-neutral-950/70 backdrop-blur pt-2 pb-3">
          <div className="rounded-2xl border border-neutral-800 bg-neutral-900/60 p-2">
            <div className="flex items-center justify-between mb-2">
              <div className="text-xs text-neutral-400">{mode === 'chat' ? 'Frage an die KI' : 'SQL eingeben'}</div>
              <button onClick={() => setMode(m => m === 'chat' ? 'sql' : 'chat')} className="text-xs px-2 py-1 rounded-lg border border-neutral-700 bg-neutral-900 hover:border-neutral-600">
                {mode === 'chat' ? 'SQL‑Modus' : 'Text‑Modus'}
              </button>
            </div>

            {mode === 'chat' ? (
              <div className="flex items-center gap-2">
                <input
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={onKeyDownChat}
                  placeholder="In natürlicher Sprache fragen…"
                  className="flex-1 text-sm px-3 py-2 rounded-xl bg-neutral-950 border border-neutral-800 outline-none"
                />
                <button onClick={ask} disabled={!connected || busy || !question.trim()} className="px-3 py-2 rounded-xl bg-white text-black disabled:opacity-60">Senden</button>
              </div>
            ) : (
              <div className="flex items-center gap-2">
                <textarea
                  rows={2}
                  value={sqlText}
                  onChange={(e) => setSqlText(e.target.value)}
                  onKeyDown={onKeyDownSql}
                  placeholder="SQL hier eingeben (Strg/⌘+Enter ausführen)"
                  className="flex-1 text-sm px-3 py-2 rounded-xl bg-neutral-950 border border-neutral-800 outline-none resize-y"
                />
                <button onClick={runSql} disabled={!connected || busy || !sqlText.trim()} className="px-3 py-2 rounded-xl bg-neutral-800 hover:bg-neutral-700 disabled:opacity-60">Ausführen</button>
              </div>
            )}

            <div className="mt-2 text-[11px] text-neutral-500">Nur Lesezugriffe (SELECT/EXPLAIN). LIMIT 200 wird automatisch ergänzt (außer bei EXISTS).</div>
          </div>
        </div>
      </main>

      {/* Einstellungen (Modal) */}
      {settingsOpen && (
        <div className="fixed inset-0 z-40">
          <div className="absolute inset-0 bg-black/40" onClick={() => setSettingsOpen(false)} />
          <div className="absolute left-4 top-4 right-4 md:left-1/2 md:-translate-x-1/2 md:right-auto w-[min(520px,calc(100%-2rem))] rounded-2xl bg-neutral-900 border border-neutral-800 p-4 shadow-xl">
            <div className="flex items-center justify-between mb-3">
              <div className="text-sm font-medium">Einstellungen</div>
              <button onClick={() => setSettingsOpen(false)} className="text-sm px-2 py-1 rounded-lg border border-neutral-700 bg-neutral-900 hover:border-neutral-600">Schließen</button>
            </div>

            <label className="text-xs text-neutral-400">Pfad zur DuckDB‑Datei</label>
            <input value={dbPath} onChange={(e) => setDbPath(e.target.value)} placeholder="C:\…\mydata.duckdb" className="mt-1 w-full px-3 py-2 rounded-xl bg-neutral-950 border border-neutral-800 outline-none" />

            <div className="mt-3 flex items-center gap-2">
              <button onClick={() => connect(false)} disabled={!sessionId || busy} className="px-3 py-2 rounded-xl bg-white text-black disabled:opacity-60">{busy ? 'Verbinden…' : 'Verbinden'}</button>
              <button onClick={refreshSchema} disabled={!connected} className="px-3 py-2 rounded-xl bg-neutral-800 disabled:opacity-50">Schema aktualisieren</button>
            </div>

            {connected && (
              <details className="mt-3 bg-neutral-950 rounded-xl border border-neutral-800 p-3">
                <summary className="cursor-pointer text-xs text-neutral-400">Datenbankschema anzeigen</summary>
                <pre className="mt-2 text-xs bg-neutral-900 p-2 rounded-lg overflow-x-auto whitespace-pre-wrap">{schema}</pre>
              </details>
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <footer className="text-center text-[11px] text-neutral-500 py-4">Made for DuckDB • React + FastAPI</footer>
    </div>
  );
}
