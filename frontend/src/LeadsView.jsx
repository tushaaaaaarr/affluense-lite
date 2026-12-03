import { useEffect, useMemo, useState } from "react";
import { ArrowUpDown, CircleAlert, LoaderCircle, Repeat, Search, Users } from "lucide-react";
import { API_URL, TRANSACTION_LABELS, amountLabel, apiError, errorDetail } from "./shared";

const HONORIFICS = /^(mr|mrs|ms|dr|shri|smt|sh|prof)\.?\s+/i;
const normName = (name) => (name || "").toLowerCase().replace(HONORIFICS, "").replace(/[^a-z0-9]+/g, " ").trim();

const SORTS = {
  amount: (row) => row.amount_high ?? -1,
  confidence: (row) => row.confidence ?? -1,
  score: (row) => row.score ?? -1,
  name: (row) => (row.name || "").toLowerCase(),
  event: (row) => (row.event || "").toLowerCase(),
};

export default function LeadsView({ onOpenPerson, onOpenRun }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("person");
  const [transaction, setTransaction] = useState("");
  const [timing, setTiming] = useState("");
  const [minCrore, setMinCrore] = useState("");
  const [minConfidence, setMinConfidence] = useState("");
  const [repeatOnly, setRepeatOnly] = useState(false);
  const [sort, setSort] = useState({ key: "amount", desc: true });

  useEffect(() => {
    fetch(`${API_URL}/api/leads`)
      .then(async (response) => {
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(body, "Could not load leads."));
        setRows(body.rows || []);
      })
      .catch((reason) => setError(apiError(reason)));
  }, []);

  // same name (ignoring honorifics) in more than one saved analysis
  const repeatCounts = useMemo(() => {
    const events = {};
    for (const row of rows || []) (events[normName(row.name)] ||= new Set()).add(row.saved_id);
    return Object.fromEntries(Object.entries(events).map(([name, set]) => [name, set.size]));
  }, [rows]);

  const shown = useMemo(() => {
    const text = query.trim().toLowerCase();
    const floor = Number(minCrore) * 10_000_000 || 0;
    const confidenceFloor = Number(minConfidence) / 100 || 0;
    const filtered = (rows || []).filter((row) => (!category || row.category === category)
      && (!transaction || row.link === transaction)
      && (!timing || row.timing === timing)
      && (!floor || (row.amount_high || 0) >= floor)
      && (!confidenceFloor || (row.confidence || 0) >= confidenceFloor)
      && (!repeatOnly || repeatCounts[normName(row.name)] > 1)
      && (!text || `${row.name} ${row.role || ""} ${row.event}`.toLowerCase().includes(text)));
    const key = SORTS[sort.key];
    return filtered.sort((a, b) => {
      const [x, y] = [key(a), key(b)];
      return (x < y ? -1 : x > y ? 1 : 0) * (sort.desc ? -1 : 1);
    });
  }, [rows, query, category, transaction, timing, minCrore, minConfidence, repeatOnly, repeatCounts, sort]);

  const sortHeader = (key, label) => (
    <th aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
      <button type="button" className="sort-button" onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== "name" && key !== "event" }))}>
        {label} <ArrowUpDown size={12} />
      </button>
    </th>
  );

  return (
    <section className="leads-view" aria-labelledby="leads-heading">
      <div className="panel-heading">
        <h2 id="leads-heading"><Users size={18} /> All leads</h2>
        <p className="panel-subtitle">Every person and institution across your saved analyses. Select a row for the full profile.</p>
      </div>
      <div className="leads-filters">
        <label className="leads-search"><Search size={14} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search name, role or event" aria-label="Search leads" /></label>
        <select value={category} onChange={(event) => setCategory(event.target.value)} aria-label="Lead type">
          <option value="person">People</option><option value="institution">Institutions</option><option value="">People and institutions</option>
        </select>
        <select value={transaction} onChange={(event) => setTransaction(event.target.value)} aria-label="Transaction">
          <option value="">Any transaction</option>
          {Object.entries(TRANSACTION_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <select value={timing} onChange={(event) => setTiming(event.target.value)} aria-label="Timing">
          <option value="">Any timing</option><option value="now">Now</option><option value="later">Later</option><option value="unknown">Unknown</option>
        </select>
        <input type="number" min="0" step="1" value={minCrore} onChange={(event) => setMinCrore(event.target.value)} placeholder="Min ₹ cr" aria-label="Minimum estimate in crore" />
        <input type="number" min="0" max="100" step="5" value={minConfidence} onChange={(event) => setMinConfidence(event.target.value)} placeholder="Min conf. %" aria-label="Minimum confidence percent" />
        <label className="leads-toggle"><input type="checkbox" checked={repeatOnly} onChange={(event) => setRepeatOnly(event.target.checked)} /> In 2+ events</label>
      </div>
      {error && <div className="error-message" role="alert"><CircleAlert size={16} /> {error}</div>}
      {!rows && !error && <p className="profile-loading"><LoaderCircle className="spin" size={16} /> Loading leads…</p>}
      {rows && (
        <>
          <p className="logs-count">{shown.length} of {rows.length} leads</p>
          <div className="table-wrap">
            <table className="leads-table all-leads-table">
              <thead><tr>{sortHeader("name", "Name")}{sortHeader("event", "Event")}<th>Transaction</th>{sortHeader("amount", "Est. proceeds")}<th>Timing</th>{sortHeader("confidence", "Confidence")}{sortHeader("score", "Score")}</tr></thead>
              <tbody>
                {shown.map((row) => {
                  const repeats = repeatCounts[normName(row.name)];
                  return (
                    <tr key={`${row.saved_id}-${row.category}-${row.rank}`} className="lead-row" onClick={() => onOpenPerson(row.name)}>
                      <td><div className="person-cell"><strong>{row.name}</strong><small>{row.role || (row.category === "institution" ? "Institution" : "Role not stated in quote")}</small>{repeats > 1 && <span className="repeat-badge"><Repeat size={11} /> {repeats} events</span>}</div></td>
                      <td><button type="button" className="link-button" onClick={(event) => { event.stopPropagation(); onOpenRun(row.saved_id); }}>{row.event}</button><small className="cell-subtext">#{row.rank}{row.event_date ? ` · ${row.event_date}` : ""}</small></td>
                      <td><span className="reason-value">{TRANSACTION_LABELS[row.link] || "Not classified"}</span></td>
                      <td><strong className="amount-value">{amountLabel({ low: row.amount_low, high: row.amount_high })}</strong></td>
                      <td><span className={`timing-pill timing-${row.timing}`}>{row.timing}</span></td>
                      <td><div className="confidence"><span>{Math.round((row.confidence || 0) * 100)}%</span><i><b style={{ width: `${Math.round((row.confidence || 0) * 100)}%` }} /></i></div></td>
                      <td>{row.score == null ? "—" : row.score.toFixed(2)}</td>
                    </tr>
                  );
                })}
                {shown.length === 0 && <tr><td className="no-people" colSpan="7">{rows.length ? "No leads match these filters." : "No saved analyses yet. Run one first."}</td></tr>}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
