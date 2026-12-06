/* Pure, fail-closed identification of an existing supported chat route. */
(() => {
  'use strict';
  const LABELS = Object.freeze({ doubao: '豆包', deepseek: 'DeepSeek', gemini: 'Gemini' });
  // Only discard conventional referral/tracking fields, never unknown query
  // fields (authuser, account, chat identifiers, etc.). The path, including
  // Gemini's optional /u/<account> prefix, always identifies the destination.
  const COSMETIC_QUERY = new Set(['from', 'source', 'ref', 'referrer', 'enter_from', 'enter_method',
    'utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content', 'utm_id',
    'gclid', 'msclkid', 'fbclid', 'ttclid']);

  function identify(value) {
    if (typeof value !== 'string' || value.length > 4096) return null;
    let url;
    try { url = new URL(value); } catch (_) { return null; }
    if (url.protocol !== 'https:' || url.username || url.password || url.port) return null;
    // Refuse blank, new, share, login, bot-management and search pages.
    let provider = null;
    if (url.hostname === 'www.doubao.com' && /^\/chat\/\d{5,40}\/?$/.test(url.pathname)) provider = 'doubao';
    if (url.hostname === 'chat.deepseek.com' && /^\/a\/chat\/s\/[A-Za-z0-9_-]{8,160}\/?$/.test(url.pathname)) provider = 'deepseek';
    if (url.hostname === 'gemini.google.com' && /^\/(?:u\/\d{1,3}\/)?app\/[A-Za-z0-9_-]{8,160}\/?$/.test(url.pathname)) provider = 'gemini';
    if (!provider) return null;
    url.pathname = url.pathname.replace(/\/$/, '');
    for (const name of [...url.searchParams.keys()]) {
      if (COSMETIC_QUERY.has(name)) url.searchParams.delete(name);
    }
    // A plain anchor (such as a focused message) cannot choose another chat
    // path. Retain route- or parameter-like fragments conservatively.
    if (/^#[A-Za-z0-9_.:-]*$/.test(url.hash)) url.hash = '';
    return Object.freeze({ provider, url: url.href });
  }

  function safeTitle(value, provider) {
    const label = LABELS[provider] || '网页聊天';
    if (typeof value !== 'string') return label;
    const text = value.replace(/[\p{C}\p{Z}]/gu, ' ').trim();
    return Array.from(text || label).slice(0, 100).join('');
  }

  function idValid(value) {
    return typeof value === 'string' && /^[A-Za-z0-9_.:-]{1,128}$/.test(value);
  }

  function matches(value, expectedProvider, expectedUrl) {
    const current = identify(value);
    const expected = identify(expectedUrl);
    return Boolean(current && expected && current.provider === expectedProvider
      && expected.provider === expectedProvider && current.url === expected.url);
  }

  globalThis.LessonScribeWebIdentity = Object.freeze({ LABELS, identify, safeTitle, idValid, matches });
})();
