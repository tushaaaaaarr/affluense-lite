import { Fragment, useEffect, useRef, useState } from "react";
import { Bot, CircleAlert, LoaderCircle, MessageSquareText, Search, Send, X } from "lucide-react";
import { api, apiError, errorDetail, readNdjson } from "./shared";

const CHAT_SUGGESTIONS = [
  "Which saved events have the largest estimated proceeds?",
  "Does anyone appear in more than one event?",
  "How does Affluense verify a lead?",
  "What is an offer for sale?",
];

const FOCUSED_CHAT_SUGGESTIONS = [
  "Who should I call first, and why?",
  "Which leads have the weakest evidence?",
  "Summarize the proceeds estimates and how they were worked out.",
];

const LOOKUP_LABELS = {
  list_events: "saved analyses",
  get_event: "event details",
  search_leads: "leads",
  get_person: "person profile",
  search_evidence: "source quotes",
};

const INLINE_MARKDOWN = /(\*\*[^*]+\*\*|\(S\d+(?:,\s*(?:page|p\.?)\s*\d+)?\)|\[[^\]]+\]\(https?:\/\/[^)\s]+\)|`[^`]+`)/g;

function chatCitation(id, page, sources, key) {
  const url = sources[id];
  const label = page ? `${id} · p.${page}` : id;
  if (!url || !/^https?:\/\//i.test(url)) return <span key={key} className="chat-cite">{label}</span>;
  const base = url.split("#")[0];
  const href = page && /\.pdf($|\?)/i.test(base) ? `${base}#page=${page}` : url;
  return <a key={key} className="chat-cite" href={href} target="_blank" rel="noreferrer" title={url}>{label}</a>;
}

function mentionedPerson(text, people) {
  const wanted = text.trim().toLowerCase();
  return wanted.length >= 4 && people?.find((name) => {
    const known = name.toLowerCase();
    return known === wanted || known.includes(wanted) || wanted.includes(known);
  });
}

function renderInline(text, ctx, keyPrefix) {
  return text.split(INLINE_MARKDOWN).filter(Boolean).map((part, index) => {
    const key = `${keyPrefix}-${index}`;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) {
      const inner = part.slice(2, -2);
      const person = ctx.onOpenPerson && mentionedPerson(inner, ctx.people);
      return person
        ? <button key={key} type="button" className="chat-person" onClick={() => ctx.onOpenPerson(person)} title={`Open ${person}'s profile`}>{inner}</button>
        : <strong key={key}>{renderInline(inner, ctx, key)}</strong>;
    }
    const cite = part.match(/^\((S\d+)(?:,\s*(?:page|p\.?)\s*(\d+))?\)$/);
    if (cite) return chatCitation(cite[1], cite[2], ctx.sources, key);
    const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
    // only links to the analysis sources are clickable; scraped text could plant others
    if (link) return Object.values(ctx.sources).includes(link[2]) ? <a key={key} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a> : <Fragment key={key}>{link[1]}</Fragment>;
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) return <code key={key}>{part.slice(1, -1)}</code>;
    return <Fragment key={key}>{part}</Fragment>;
  });
}

function renderChatMarkdown(text, ctx) {
  const blocks = [];
  let list = null;
  const flush = () => {
    if (list) blocks.push(list);
    list = null;
  };
  for (const raw of text.split(/\r?\n/)) {
    const item = raw.match(/^(\s*)(?:([-*•])|\d+[.)])\s+(.*)$/);
    if (item) {
      const type = item[2] ? "ul" : "ol";
      if (!list || list.type !== type) {
        flush();
        list = { type, items: [] };
      }
      list.items.push({ text: item[3], nested: item[1].length >= 2 });
      continue;
    }
    flush();
    const line = raw.trim();
    if (!line || /^(-{3,}|\*{3,})$/.test(line)) continue;
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    blocks.push(heading ? { type: "h", text: heading[1] } : { type: "p", text: line });
  }
  flush();
  return blocks.map((block, index) => {
    if (block.type === "h") return <h4 key={index}>{renderInline(block.text, ctx, `h${index}`)}</h4>;
    if (block.type === "p") return <p key={index}>{renderInline(block.text, ctx, `p${index}`)}</p>;
    const List = block.type;
    return <List key={index}>{block.items.map((entry, itemIndex) => <li key={itemIndex} className={entry.nested ? "nested" : undefined}>{renderInline(entry.text, ctx, `${index}-${itemIndex}`)}</li>)}</List>;
  });
}

// hides the follow-up block (and a half-arrived marker) while the answer is still streaming
function visibleText(text) {
  const cut = text.search(/\*{0,2}-{3}F/);
  return (cut >= 0 ? text.slice(0, cut) : text).replace(/\n[-*]{1,3}$/, "");
}

function lookupSummary(lookups) {
  const labels = [...new Set((lookups || []).map((call) => LOOKUP_LABELS[call.tool] || call.tool))];
  return labels.length ? labels.join(", ") : "";
}

export default function Assistant({ focusRun, onOpenPerson, onUsed }) {
  const [open, setOpen] = useState(false);
  const [useFocus, setUseFocus] = useState(true);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const logRef = useRef(null);
  const focusId = useFocus && focusRun?.saved_id ? focusRun.saved_id : "";

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages, open]);

  function updateLast(change) {
    setMessages((current) => [...current.slice(0, -1), { ...current.at(-1), ...change(current.at(-1)) }]);
  }

  async function ask(event, preset) {
    event?.preventDefault();
    const question = (preset ?? input).trim();
    if (question.length < 2 || busy) return;
    const history = messages.filter((m) => m.content && !m.streaming).slice(-8)
      .map(({ role, content }) => ({ role, content: content.slice(0, 4000) }));
    setMessages((current) => [...current, { role: "user", content: question },
      { role: "assistant", content: "", streaming: true, sources: {}, people: [] }]);
    setInput("");
    setError("");
    setBusy(true);
    try {
      const response = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: focusId || null, question, history, stream: true }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(errorDetail(body, "The assistant could not answer."));
      }
      await readNdjson(response, (item) => {
        if (item.type === "error") throw new Error(item.detail);
        if (item.type === "lookups") updateLast(() => ({ lookups: item.lookups }));
        else if (item.type === "delta") updateLast((last) => ({ content: last.content + item.text }));
        else if (item.type === "done") {
          updateLast(() => ({
            content: item.answer, streaming: false, unverified: item.unverified_numbers || [],
            sources: item.sources || {}, suggestions: item.suggestions || [], people: item.people || [],
            lookups: item.lookups || [],
          }));
          return true;
        }
        return false;
      }, "The answer stopped before it finished. Try again.");
    } catch (reason) {
      setMessages((current) => current.at(-1)?.streaming && !current.at(-1).content ? current.slice(0, -1)
        : [...current.slice(0, -1), { ...current.at(-1), streaming: false }]);
      setError(apiError(reason));
    } finally {
      setBusy(false);
      onUsed?.();
    }
  }

  function followUps(message) {
    if (message.suggestions?.length) return message.suggestions;
    const asked = new Set(messages.filter((m) => m.role === "user").map((m) => m.content));
    return [...(focusId ? FOCUSED_CHAT_SUGGESTIONS : []), ...CHAT_SUGGESTIONS].filter((q) => !asked.has(q)).slice(0, 3);
  }

  if (!open) {
    return <button type="button" className="assistant-fab" onClick={() => setOpen(true)} aria-label="Open the Affluense assistant" title="Affluense assistant"><Bot size={24} /></button>;
  }

  return (
    <aside className="assistant-panel" aria-labelledby="assistant-heading" onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}>
      <div className="assistant-head">
        <div>
          <h2 id="assistant-heading"><Bot size={17} /> Affluense assistant</h2>
          <p>Searches your saved analyses and explains how the tool works. Numbers not found in them are flagged.</p>
        </div>
        <div className="assistant-head-actions">
          {messages.length > 0 && <button type="button" className="assistant-clear" onClick={() => { setMessages([]); setError(""); }} disabled={busy}>Clear</button>}
          <button type="button" className="logs-close-button" aria-label="Close assistant" onClick={() => setOpen(false)}><X size={18} /></button>
        </div>
      </div>
      {focusRun?.saved_id && (
        <label className="assistant-context">
          <input type="checkbox" checked={useFocus} onChange={(event) => setUseFocus(event.target.checked)} />
          <span>Focus on the open analysis: <strong>{focusRun.event}</strong></span>
        </label>
      )}
      <div className="assistant-body" ref={logRef}>
        {messages.length === 0 ? (
          <div className="assistant-empty">
            <MessageSquareText size={22} />
            <p>Ask about any saved analysis, compare events, or how a lead is verified.</p>
            <div className="chat-suggestions">
              {(focusId ? FOCUSED_CHAT_SUGGESTIONS : CHAT_SUGGESTIONS).map((q) => <button key={q} type="button" onClick={() => ask(null, q)}>{q}</button>)}
            </div>
          </div>
        ) : (
          <ol className="chat-log" aria-live="polite">
            {messages.map((message, index) => {
              const isLast = index === messages.length - 1;
              const lookups = lookupSummary(message.lookups);
              return (
                <li key={index} className={`chat-msg chat-${message.role}`}>
                  {message.role === "assistant" && lookups && <small className="chat-lookups"><Search size={11} /> {message.streaming && !message.content ? "Looking up" : "Looked up"} {lookups}</small>}
                  {message.role === "assistant" && message.streaming && !message.content ? (
                    <div className="chat-bubble chat-thinking"><LoaderCircle className="spin" size={14} /> {message.lookups ? "Writing the answer…" : "Choosing what to look up…"}</div>
                  ) : (
                    <div className={`chat-bubble${message.streaming ? " is-streaming" : ""}`}>
                      {message.role === "assistant"
                        ? renderChatMarkdown(message.streaming ? visibleText(message.content) : message.content, { sources: message.sources || {}, people: message.people, onOpenPerson })
                        : <p>{message.content}</p>}
                    </div>
                  )}
                  {message.unverified?.length > 0 && <small className="chat-flag"><CircleAlert size={12} /> Not found in your analyses: {message.unverified.join(", ")}. Check before using.</small>}
                  {message.role === "assistant" && isLast && !busy && !message.streaming && (
                    <div className="chat-suggestions chat-follow-ups" aria-label="Suggested follow-up questions">
                      {followUps(message).map((q) => <button key={q} type="button" onClick={() => ask(null, q)}>{q}</button>)}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </div>
      {error && <div className="error-message assistant-error" role="alert"><CircleAlert size={16} /> {error}</div>}
      <form className="chat-form" onSubmit={ask}>
        <input value={input} onChange={(event) => setInput(event.target.value)} placeholder="Ask anything about your leads…" maxLength={1000} aria-label="Message the assistant" autoFocus />
        <button type="submit" className="chat-send" disabled={busy || input.trim().length < 2} aria-label="Send message"><Send size={15} /></button>
      </form>
    </aside>
  );
}
