import { useEffect, useState } from "react";
import { CircleAlert, LoaderCircle, UserPlus } from "lucide-react";
import { ROLE_LABELS, api, apiError, errorDetail } from "./shared";

const EMPTY = { email: "", name: "", role: "rm", password: "" };

export default function UsersAdmin({ currentUserId }) {
  const [users, setUsers] = useState(null);
  const [form, setForm] = useState(EMPTY);
  const [resetFor, setResetFor] = useState(null);
  const [resetPassword, setResetPassword] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  async function call(path, options, success) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const response = await api(path, options);
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(errorDetail(body, "The change could not be saved."));
      if (success) setNotice(success);
      return body;
    } catch (reason) {
      setError(apiError(reason));
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function load() {
    const body = await call("/api/users");
    if (body) setUsers(body.users);
  }

  useEffect(() => { load(); }, []);

  const post = (payload) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });

  async function update(user, change, success) {
    if (await call(`/api/users/${user.id}`, post(change), success)) load();
  }

  async function addUser(event) {
    event.preventDefault();
    if (await call("/api/users", post(form), `Added ${form.email}. Share the temporary password privately.`)) {
      setForm(EMPTY);
      load();
    }
  }

  async function savePassword(user) {
    await update(user, { password: resetPassword }, `Password changed for ${user.email}; they were signed out everywhere.`);
    setResetFor(null);
    setResetPassword("");
  }

  return (
    <div className="users-admin">
      <form className="users-add" onSubmit={addUser}>
        <input type="email" required placeholder="Work email" aria-label="New user email" value={form.email} onChange={(event) => setForm({ ...form, email: event.target.value })} />
        <input placeholder="Name" aria-label="New user name" value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} maxLength={120} />
        <select aria-label="New user role" value={form.role} onChange={(event) => setForm({ ...form, role: event.target.value })}>
          {Object.entries(ROLE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <input type="password" required minLength={10} placeholder="Temporary password (10+ characters)" aria-label="Temporary password" autoComplete="new-password" value={form.password} onChange={(event) => setForm({ ...form, password: event.target.value })} />
        <button type="submit" className="secondary-button" disabled={busy}><UserPlus size={14} /> Add user</button>
      </form>
      {error && <div className="error-message" role="alert"><CircleAlert size={16} /> {error}</div>}
      {notice && <p className="watch-notice">{notice}</p>}
      {!users && !error && <p className="profile-loading"><LoaderCircle className="spin" size={16} /> Loading users…</p>}
      {users && (
        <div className="table-wrap logs-table-wrap">
          <table className="logs-table users-table">
            <thead><tr><th>Email</th><th>Name</th><th>Role</th><th>Status</th><th>Last sign-in</th><th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {users.map((user) => {
                const self = user.id === currentUserId;
                return (
                  <tr key={user.id} className={user.active ? "" : "is-disabled"}>
                    <td>{user.email}{self && " (you)"}</td>
                    <td>{user.name || "—"}</td>
                    <td>
                      <select aria-label={`Role for ${user.email}`} value={user.role} disabled={self || busy} onChange={(event) => update(user, { role: event.target.value }, `${user.email} is now ${ROLE_LABELS[event.target.value]}.`)}>
                        {Object.entries(ROLE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                      </select>
                    </td>
                    <td>{user.active ? "Active" : "Disabled"}</td>
                    <td>{user.last_login ? new Date(user.last_login).toLocaleString("en-IN") : "Never"}</td>
                    <td className="users-actions">
                      {resetFor === user.id ? (
                        <>
                          <input type="password" minLength={10} placeholder="New password" aria-label={`New password for ${user.email}`} autoComplete="new-password" value={resetPassword} onChange={(event) => setResetPassword(event.target.value)} />
                          <button type="button" className="secondary-button" disabled={busy || resetPassword.length < 10} onClick={() => savePassword(user)}>Save</button>
                          <button type="button" className="link-button" onClick={() => { setResetFor(null); setResetPassword(""); }}>Cancel</button>
                        </>
                      ) : (
                        <>
                          <button type="button" className="link-button" onClick={() => setResetFor(user.id)}>Reset password</button>
                          {!self && <button type="button" className="link-button" disabled={busy} onClick={() => update(user, { active: !user.active }, `${user.email} ${user.active ? "disabled and signed out" : "enabled"}.`)}>{user.active ? "Disable" : "Enable"}</button>}
                        </>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
