import { useEffect, useState } from "react";
import { CircleAlert, ExternalLink, LoaderCircle, UserRound, X } from "lucide-react";
import { API_URL, amountLabel, apiError, errorDetail, evidenceHref, reasonLabel } from "./shared";

export default function PersonProfile({ name, onClose, onOpenRun }) {
  const [current, setCurrent] = useState(name);
  const [profile, setProfile] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => setCurrent(name), [name]);

  useEffect(() => {
    let cancelled = false;
    setProfile(null);
    setError("");
    fetch(`${API_URL}/api/person?${new URLSearchParams({ name: current })}`)
      .then(async (response) => {
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(body, "Could not load this profile."));
        if (!cancelled) setProfile(body);
      })
      .catch((reason) => { if (!cancelled) setError(apiError(reason)); });
    return () => { cancelled = true; };
  }, [current]);

  const appearances = profile?.appearances || [];
  const events = new Set(appearances.map((a) => a.saved_id)).size;
  const top = appearances[0];

  return (
    <div className="logs-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="logs-modal profile-modal" role="dialog" aria-modal="true" aria-labelledby="profile-heading" onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
        <div className="logs-heading">
          <div>
            <h2 id="profile-heading"><UserRound size={18} /> {profile?.name || current}</h2>
            <p>{profile ? `${appearances.length} appearance${appearances.length === 1 ? "" : "s"} across ${events} saved analys${events === 1 ? "is" : "es"}` : "Every saved analysis that names this person or institution."}</p>
          </div>
          <button className="logs-close-button" type="button" aria-label="Close profile" onClick={onClose} autoFocus><X size={18} /></button>
        </div>
        {error && <div className="error-message" role="alert"><CircleAlert size={16} /> {error}</div>}
        {!profile && !error && <p className="profile-loading"><LoaderCircle className="spin" size={16} /> Loading profile…</p>}
        {profile && (
          <>
            <div className="metric-strip profile-metrics">
              <div><span>Largest estimate</span><strong className="metric-amount">{amountLabel({ low: top?.amount_low, high: top?.amount_high })}</strong></div>
              <div><span>Events</span><strong>{events}</strong></div>
              <div><span>Best confidence</span><strong>{Math.round(Math.max(...appearances.map((a) => a.confidence || 0)) * 100)}%</strong></div>
            </div>
            {profile.possible_matches.length > 0 && (
              <div className="profile-similar">
                <span>Possible look-alikes (not merged):</span>
                {profile.possible_matches.map((other) => <button key={other} type="button" onClick={() => setCurrent(other)}>{other}</button>)}
              </div>
            )}
            <div className="profile-list">
              {appearances.map((a) => (
                <article key={`${a.saved_id}-${a.category}-${a.rank}`} className="profile-card">
                  <header>
                    <div>
                      <strong>{a.event}</strong>
                      <small>#{a.rank} {a.category === "institution" ? "institution" : "person"} · {reasonLabel(a.link)}{a.role ? ` · ${a.role}` : ""}</small>
                    </div>
                    <button type="button" className="secondary-button" onClick={() => onOpenRun(a.saved_id)}>Open analysis</button>
                  </header>
                  <div className="profile-facts">
                    <span>Estimate <b>{amountLabel({ low: a.amount_low, high: a.amount_high })}</b></span>
                    <span>Timing <b className={`timing-pill timing-${a.timing}`}>{a.timing}</b></span>
                    <span>Confidence <b>{Math.round((a.confidence || 0) * 100)}%</b></span>
                    <span>Sources <b>{a.sources}</b></span>
                  </div>
                  {a.brief && <p className="profile-brief">{a.brief}</p>}
                  {a.working && <p className="profile-working"><span>Working:</span> {a.working}</p>}
                  {a.timing_text && <p className="profile-working"><span>Timing:</span> {a.timing_text}</p>}
                  {a.evidence.map((item, index) => (
                    <div className="evidence-item" key={`${item.url}-${index}`}>
                      <blockquote>{item.quote}</blockquote>
                      {evidenceHref(item) && <a className="evidence-link" href={evidenceHref(item)} target="_blank" rel="noreferrer">{item.page ? `Open page ${item.page}` : "Open source"}<ExternalLink size={12} /></a>}
                    </div>
                  ))}
                </article>
              ))}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
