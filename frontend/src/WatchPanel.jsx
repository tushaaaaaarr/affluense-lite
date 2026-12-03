import { useEffect, useState } from "react";
import { Bell, CircleAlert, ExternalLink, LoaderCircle, RefreshCw, X } from "lucide-react";
import { API_URL, apiError, errorDetail } from "./shared";

const STATUS_LABELS = { new: "New", analyzing: "Analyzing", analyzed: "Analyzed", no_leads: "No leads", failed: "Failed" };

export default function WatchPanel({ authHeader, onClose, onUseItem, onOpenRun, onSeen }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [polling, setPolling] = useState(false);
  const [notice, setNotice] = useState("");

  async function load() {
    try {
      const response = await fetch(`${API_URL}/api/watch`);
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(errorDetail(body, "Could not load filings."));
      setData(body);
      onSeen(body.items || []);
    } catch (reason) {
      setError(apiError(reason));
    }
  }

  useEffect(() => { load(); }, []);

  async function pollNow() {
    if (!authHeader) {
      setNotice("Sign in under Review & logs to check the feeds now.");
      return;
    }
    setPolling(true);
    setNotice("");
    setError("");
    try {
      const response = await fetch(`${API_URL}/api/watch/poll`, { method: "POST", headers: { Authorization: authHeader } });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(errorDetail(body, "Could not check the feeds."));
      setNotice(`${body.new.length} new filing${body.new.length === 1 ? "" : "s"}${body.errors.length ? `; ${body.errors.length} feed error(s)` : ""}.`);
      await load();
    } catch (reason) {
      setError(apiError(reason));
    } finally {
      setPolling(false);
    }
  }

  const items = data?.items || [];
  return (
    <div className="logs-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="logs-modal watch-modal" role="dialog" aria-modal="true" aria-labelledby="watch-heading" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
        <div className="logs-heading">
          <div>
            <h2 id="watch-heading"><Bell size={18} /> New filings</h2>
            <p>IPO, buyback and acquisition filings found in public feeds{data?.feeds?.length ? ` (${data.feeds.map((feed) => new URL(feed).hostname).join(", ")})` : ""}.</p>
          </div>
          <button className="logs-close-button" type="button" aria-label="Close filings" onClick={onClose} autoFocus><X size={18} /></button>
        </div>
        <div className="watch-toolbar">
          <small>
            {data ? (data.enabled ? `Checked automatically every ${data.interval_minutes} min` : "Automatic checks are off (set WATCH_ENABLED=1)")
              + (data.auto_analyze ? " · new filings are analyzed automatically" : "")
              + (data.alerts ? " · chat alerts on" : "")
              + (data.last_poll ? ` · last check ${new Date(data.last_poll).toLocaleString("en-IN")}` : " · never checked") : ""}
          </small>
          <button type="button" className="secondary-button" onClick={pollNow} disabled={polling}>{polling ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />} Check now</button>
        </div>
        {notice && <p className="watch-notice">{notice}</p>}
        {error && <div className="error-message" role="alert"><CircleAlert size={16} /> {error}</div>}
        {!data && !error && <p className="profile-loading"><LoaderCircle className="spin" size={16} /> Loading filings…</p>}
        {data && (
          <ul className="watch-list">
            {items.map((item) => (
              <li key={item.id} className={`watch-item watch-${item.status}`}>
                <div className="watch-main">
                  <span className={`watch-kind kind-${item.kind}`}>{item.kind}</span>
                  <strong>{item.title}</strong>
                  <small>{item.published || item.found_at} · {STATUS_LABELS[item.status] || item.status}{item.note ? ` · ${item.note}` : ""}</small>
                </div>
                <div className="watch-actions">
                  <a className="evidence-link" href={item.link} target="_blank" rel="noreferrer">Source <ExternalLink size={12} /></a>
                  {item.saved_id
                    ? <button type="button" className="secondary-button" onClick={() => onOpenRun(item.saved_id)}>Open analysis</button>
                    : <button type="button" className="secondary-button" onClick={() => onUseItem(item)}>Analyze</button>}
                </div>
              </li>
            ))}
            {items.length === 0 && <li className="no-people">No filings yet. Use "Check now" or wait for the next automatic check.</li>}
          </ul>
        )}
      </section>
    </div>
  );
}
