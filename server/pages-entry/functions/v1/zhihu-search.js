// Official Cloudflare service binding. No upstream credentials at the public entry.
export async function onRequestPost({request, env}) {
  if (!env.LECSIDE_SEARCH) {
    return Response.json({ok: false, error: "service_disabled"}, {status: 503, headers: {"cache-control": "no-store"}});
  }
  return env.LECSIDE_SEARCH.fetch(request);
}
