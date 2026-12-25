// صيّاد العروض — مختصر لينكات الشراء الخاص بإسلام
// Stateless Cloudflare Worker: no database, no secrets, nothing to store.
//
//   /<ASIN>            -> https://www.amazon.eg/dp/<ASIN>?tag=offershunte0f-21
//   /<ASIN>?th=1&psc=1 -> same, variant params preserved (allowlist only)
//   /g/<base64url>     -> grouped/collection destination encoded by the bot;
//                         host is forced to www.amazon.eg, every tag/tracking
//                         param is stripped and the owner's tag is forced,
//                         so a tampered link is never an open redirect and
//                         never carries anyone else's tag.
//
// Anything else is a plain 404. Deploy: see README.md in this folder.

const TAG = "offershunte0f-21";
const ASIN_RE = /^[A-Z0-9]{10}$/;
// Variant/locale params the bot may pass through (mirrors shortlink.py).
const VARIANT_PARAMS = ["th", "psc", "language", "currency"];
// Tracking/affiliate params never allowed through a grouped destination.
const DROP_PARAMS = new Set([
  "tag", "linkid", "linkcode", "ascsubtag", "ref", "ref_",
  "btn_type", "btn_ref", "creativeasin", "camp", "creative",
]);

function redirect(url) {
  return new Response(null, {
    status: 302,
    headers: { Location: url, "Cache-Control": "no-store" },
  });
}

function notFound() {
  return new Response("Not Found", {
    status: 404,
    headers: { "Content-Type": "text/plain; charset=utf-8" },
  });
}

function productDestination(asin, searchParams) {
  const dest = new URL(`https://www.amazon.eg/dp/${asin}`);
  for (const name of VARIANT_PARAMS) {
    const value = searchParams.get(name);
    if (value) dest.searchParams.set(name, value);
  }
  dest.searchParams.set("tag", TAG);
  return dest.toString();
}

function groupedDestination(code) {
  let decoded;
  try {
    const b64 = code.replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    decoded = atob(padded);
  } catch {
    return null;
  }
  // The bot encodes only path+query. Anything that is not a plain absolute
  // path (full URL, protocol-relative //host, backslashes) is rejected, and
  // the host is forced below regardless of what was encoded.
  if (!decoded.startsWith("/") || decoded.startsWith("//") ||
      decoded.includes("\\") || decoded.length > 4000) {
    return null;
  }
  let dest;
  try {
    dest = new URL(decoded, "https://www.amazon.eg");
  } catch {
    return null;
  }
  if (dest.protocol !== "https:" || dest.hostname !== "www.amazon.eg") {
    return null;
  }
  for (const name of [...dest.searchParams.keys()]) {
    if (DROP_PARAMS.has(name.toLowerCase())) dest.searchParams.delete(name);
  }
  dest.searchParams.set("tag", TAG);
  dest.hash = "";
  return dest.toString();
}

// Pure routing, exported for the bot's unit tests (node --test style import).
export function destinationFor(urlString) {
  const url = new URL(urlString);
  const parts = url.pathname.split("/").filter(Boolean);
  if (parts.length === 1 && ASIN_RE.test(parts[0])) {
    return productDestination(parts[0], url.searchParams);
  }
  if (parts.length === 2 && parts[0] === "g") {
    return groupedDestination(parts[1]);
  }
  return null;
}

export default {
  async fetch(request) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return notFound();
    }
    const dest = destinationFor(request.url);
    return dest ? redirect(dest) : notFound();
  },
};
