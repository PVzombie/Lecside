/* Restricted transport; only the site adapter may interact with the visible composer. */
(() => {
  'use strict';
  const Identity = globalThis.LessonScribeWebIdentity;
  if (!Identity) return;
  let currentBinding = null;
  let pulseId = null;
  let inFlight = false;
  const seen = new Set();
  const clockMs = () => performance.timeOrigin + performance.now();

  function cleanReason(value) {
    return typeof value === 'string' && /^[a-z0-9-]{1,64}$/.test(value) ? value : 'adapter-error';
  }

  function sameDocument(message) {
    return Identity.idValid(message?.bindingId)
      && Identity.matches(location.href, message.provider, message.expectedUrl);
  }

  function stopPulse() {
    if (pulseId !== null) clearInterval(pulseId);
    pulseId = null;
    currentBinding = null;
  }

  function activate(message) {
    if (!sameDocument(message)) return false;
    const canonical = Identity.identify(message.expectedUrl).url;
    if (currentBinding?.bindingId === message.bindingId && currentBinding.expectedUrl === canonical) return true;
    stopPulse();
    currentBinding = { bindingId: message.bindingId, provider: message.provider, expectedUrl: canonical };
    pulseId = setInterval(() => { void heartbeat(); }, 3000);
    return true;
  }

  async function heartbeat() {
    if (!currentBinding) return;
    const binding = currentBinding;
    // Even a same-document SPA switch revokes the old chat identity.
    const same = sameDocument(binding);
    if (!same) stopPulse();
    try {
      const state = await chrome.runtime.sendMessage({ type: 'ls-heartbeat' });
      if (!same || currentBinding !== binding) return;
      if (state?.ok !== true) return; // the alarm will recover a temporary worker error
      if (state.bound !== true || state.bindingId !== binding.bindingId
          || !Identity.matches(state.expectedUrl, binding.provider, binding.expectedUrl)) stopPulse();
    } catch (_) { /* if service worker is restarting, the alarm can re-activate future heartbeats */ }
  }

  async function handler(message, sender) {
    // Only our service worker/extension can ask this content script to act.
    // No window.postMessage listener or externally-connectable entry point exists.
    if (sender?.id !== chrome.runtime.id || sender.tab || !message || typeof message !== 'object') {
      return { ok: false, reason: 'unauthorized' };
    }
    if (message.type === 'ls-deactivate') {
      if (currentBinding?.bindingId === message.bindingId) stopPulse();
      return { ok: true };
    }
    if (!sameDocument(message)) return { ok: false, ready: false, reason: 'document-changed' };
    if (message.type === 'ls-activate') return { ok: activate(message) };
    const adapter = globalThis.LessonScribeSiteAdapter;
    if (!adapter) return { ok: false, ready: false, reason: 'adapter-error' };
    if (message.type === 'ls-probe') {
      if (inFlight) return { ready: false, reason: 'busy' };
      try {
        const result = await adapter.probe(message.provider);
        if (!sameDocument(message)) return { ready: false, reason: 'document-changed' };
        return { ready: result?.ready === true, reason: cleanReason(result?.reason) };
      } catch (_) { return { ready: false, reason: 'adapter-error' }; }
    }
    if (message.type !== 'ls-send') return { ok: false, reason: 'invalid' };
    if (!currentBinding || currentBinding.bindingId !== message.bindingId ||
        !Identity.matches(message.expectedUrl, currentBinding.provider, currentBinding.expectedUrl)) {
      return { ok: false, reason: 'not-bound' };
    }
    if (inFlight) return { ok: false, reason: 'busy' };
    if (!Identity.idValid(message.jobId) || seen.has(message.jobId) || typeof message.text !== 'string'
        || !message.text.trim() || message.text.includes('\0')
        || new TextEncoder().encode(message.text).byteLength > 128 * 1024
        || !Number.isFinite(message.deadline) || message.deadline > clockMs() + 25_000) {
      return { ok: false, reason: 'invalid-prompt' };
    }
    if (clockMs() >= message.deadline) return { ok: false, reason: 'deadline-expired' };
    seen.add(message.jobId);
    if (seen.size > 256) seen.delete(seen.values().next().value);
    inFlight = true;
    const binding = currentBinding;
    try {
      // The adapter repeats its own composer and URL checks before a single visible click.
      const result = await adapter.send(message.provider, message.text, message.expectedUrl,
        () => currentBinding === binding && sameDocument(binding), message.deadline);
      if (!sameDocument(message)) return { ok: false, reason: 'document-changed' };
      return { ok: result?.ok === true, reason: cleanReason(result?.reason) };
    } catch (_) { return { ok: false, reason: 'adapter-error' }; }
    finally { inFlight = false; }
  }

  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    handler(message, sender).then(respond).catch(() => respond({ ok: false, reason: 'adapter-error' }));
    return true;
  });
  // Only restore an explicitly bound original tab and canonical chat route.
  // A newly opened tab never becomes bound merely because it is supported.
  (async () => {
    if (!Identity.identify(location.href)) return;
    try {
      const state = await chrome.runtime.sendMessage({ type: 'ls-hello' });
      if (state?.ok && state.bound) activate(state);
    } catch (_) { /* will be checked by the extension on bind or alarm */ }
  })();
})();
