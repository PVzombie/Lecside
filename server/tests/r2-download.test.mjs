import test from "node:test";
import assert from "node:assert/strict";
import {onRequest} from "../pages-entry/functions/download/lecside-0.8.5.exe.js";
const size=539386526;
const meta={size,etag:"verified-version",httpEtag:'"verified-version"',uploaded:new Date("2026-12-06T00:00:00Z")};
const calls=[];
const bucket={
  async head(key){assert.equal(key,"releases/lecside-0.8.5.exe");return meta;},
  async get(key,options){calls.push(options);return {...meta,body:new ReadableStream({start(c){c.enqueue(new Uint8Array([1,2,3]));c.close();}})};}
};
const send=(method="GET",headers={})=>onRequest({request:new Request("https://example.test/download/lecside-0.8.5.exe",{method,headers}),env:{LECSIDE_RELEASES:bucket}});
test("private release only; public HEAD and GET stream with download metadata",async()=>{
 const head=await send("HEAD");assert.equal(head.status,200);assert.equal(head.headers.get("content-length"),String(size));assert.equal(head.headers.get("accept-ranges"),"bytes");assert.equal(await head.text(),"");
 const response=await send();assert.equal(response.status,200);assert.equal(response.headers.get("content-length"),String(size));assert.equal(response.headers.get("content-disposition"),`attachment; filename="Lecside.exe"; filename*=UTF-8''${encodeURIComponent("课畔安装包.exe")}`);assert.deepEqual(calls.at(-1).onlyIf,{etagMatches:meta.etag});
 assert.equal((await send("POST")).status,405);
});
test("resumable bytes range, suffix, invalid range and conditional request",async()=>{
 const r=await send("GET",{Range:"bytes=10-99"});assert.equal(r.status,206);assert.equal(r.headers.get("content-range"),"bytes 10-99/"+size);assert.equal(r.headers.get("content-length"),"90");assert.deepEqual(calls.at(-1).range,{offset:10,length:90});
 const tail=await send("GET",{Range:"bytes=-10"});assert.equal(tail.status,206);assert.deepEqual(calls.at(-1).range,{offset:size-10,length:10});
 const bad=await send("GET",{Range:"bytes="+size+"-"});assert.equal(bad.status,416);
 const changed=await send("GET",{Range:"bytes=0-19","If-Range":'"other"'});assert.equal(changed.status,200);assert.equal(calls.at(-1).range,undefined);
 assert.equal((await send("GET",{"If-None-Match":meta.httpEtag})).status,304);
});
test("missing or wrong size object never exposes an arbitrary bucket object",async()=>{
 const r=await onRequest({request:new Request("https://example.test/download/lecside-0.8.5.exe"),env:{LECSIDE_RELEASES:{head:async()=>({...meta,size:1})}}});assert.equal(r.status,404);
});
