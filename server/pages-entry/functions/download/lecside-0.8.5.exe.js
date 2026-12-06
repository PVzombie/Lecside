// Public distribution of the one verified release object, not a general R2 gateway.
const OBJECT_KEY = "releases/lecside-0.8.5.exe";
const FILE_SIZE = 539386526;
const NAME = "Lecside.exe";
const UTF8_NAME = "课畔安装包.exe";
function rangeOf(raw, size) {
  if (!raw) return null;
  const m = /^bytes=(\d*)-(\d*)$/.exec(raw.trim());
  if (!m || (!m[1] && !m[2])) return false;
  const parse = v => Number.isSafeInteger(Number(v)) ? Number(v) : NaN;
  if (!m[1]) {
    const suffix = parse(m[2]);
    return suffix > 0 ? { offset: Math.max(0,size-suffix), length: Math.min(suffix,size) } : false;
  }
  const start = parse(m[1]);
  const end = m[2] ? Math.min(parse(m[2]),size-1) : size-1;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start >= size || end < start) return false;
  return { offset: start, length: end-start+1 };
}
export async function onRequest({request, env}) {
  if (!["GET","HEAD"].includes(request.method)) return new Response(null,{status:405,headers:{Allow:"GET, HEAD"}});
  if (!env.LECSIDE_RELEASES) return new Response("Installation package not yet available.", {status:503});
  const meta = await env.LECSIDE_RELEASES.head(OBJECT_KEY);
  if (!meta || meta.size !== FILE_SIZE) return new Response("Installation package not yet available.", {status:404});
  const headers = new Headers({
    "Content-Type":"application/octet-stream",
    "Content-Disposition":`attachment; filename="${NAME}"; filename*=UTF-8''${encodeURIComponent(UTF8_NAME)}`,
    "Content-Length":String(meta.size),
    "Accept-Ranges":"bytes",
    "ETag":meta.httpEtag,
    "Cache-Control":"public, max-age=3600",
    "X-Content-Type-Options":"nosniff"
  });
  if (meta.uploaded) headers.set("Last-Modified",meta.uploaded.toUTCString());
  const noneMatch=request.headers.get("If-None-Match");
  if (noneMatch && noneMatch.split(",").some(v=>v.trim()===meta.httpEtag || v.trim()==="*")) {
    headers.delete("Content-Length");return new Response(null,{status:304,headers});
  }
  if (request.method==="HEAD") return new Response(null,{status:200,headers});
  const ifRange=request.headers.get("If-Range");
  const rawRange=(!ifRange || ifRange===meta.httpEtag || (meta.uploaded && ifRange===meta.uploaded.toUTCString()))?request.headers.get("Range"):null;
  const range=rangeOf(rawRange,meta.size);
  if (range===false) return new Response(null,{status:416,headers:{"Content-Range":"bytes */"+meta.size,"Accept-Ranges":"bytes"}});
  // Fail closed if the versioned object changes between metadata and body.
  const object=await env.LECSIDE_RELEASES.get(OBJECT_KEY,{
    ...(range?{range}:{}),
    onlyIf:{etagMatches:meta.etag}
  });
  if (!object || !object.body || object.etag!==meta.etag) return new Response("Installation package unavailable.", {status:503});
  if (range) {
    headers.set("Content-Length",String(range.length));
    headers.set("Content-Range","bytes "+range.offset+"-"+(range.offset+range.length-1)+"/"+meta.size);
  }
  return new Response(object.body,{status:range?206:200,headers});
}
