export const API_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");

export function percent(rate) {
  return rate == null ? "n/a" : `${Math.round(rate * 100)}%`;
}

export function errorDetail(body, fallback) {
  if (typeof body?.detail === "string") return body.detail;
  if (Array.isArray(body?.detail) && body.detail[0]?.msg) return body.detail[0].msg.replace(/^Value error, /, "");
  return fallback;
}

export function apiError(reason) {
  return reason.message === "Failed to fetch"
    ? "Can't reach the analysis API. Check its URL and that the backend is awake."
    : reason.message;
}

export function evidenceHref(item) {
  if (!/^https?:\/\//i.test(item.url || "")) return undefined;
  const base = item.url.split("#")[0];
  return item.page && /\.pdf($|\?)/i.test(base) ? `${base}#page=${item.page}` : item.url;
}

export function amountLabel(amount) {
  if (amount?.high == null) return "Not estimable";
  const crore = (amount.high / 10_000_000).toLocaleString("en-IN", { maximumFractionDigits: 1 });
  if (amount.low === amount.high) return `₹${crore} cr`;
  const low = (amount.low / 10_000_000).toLocaleString("en-IN", { maximumFractionDigits: 1 });
  return `₹${low}–${crore} cr`;
}

export const TRANSACTION_LABELS = {
  sold_in_offer: "Sold shares in offer",
  tendered_in_buyback: "Tendered shares in buyback",
  sold_to_acquirer: "Sold shares to acquirer",
  esop: "ESOP shares held or paid out",
  early_investor: "Early investor exit",
  other: "Other transaction",
};

export function reasonLabel(link) {
  return TRANSACTION_LABELS[link] || "Transaction not classified";
}

export function basicAuthHeader(username, password) {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  const binary = Array.from(bytes, (byte) => String.fromCharCode(byte)).join("");
  return `Basic ${btoa(binary)}`;
}

/** Reads a newline-delimited JSON response, calling onEvent for each object until it returns true. */
export async function readNdjson(response, onEvent, stoppedMessage) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop();
    for (const line of lines) {
      if (line.trim() && onEvent(JSON.parse(line))) return;
    }
    if (done) throw new Error(stoppedMessage);
  }
}
