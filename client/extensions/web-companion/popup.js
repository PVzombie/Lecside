(() => {
  'use strict';
  const Identity = globalThis.LessonScribeWebIdentity;
  const el = id => document.getElementById(id);
  const MESSAGES = Object.freeze({
    'ready': '可接收课堂文字', 'checking': '正在检查输入框…', 'loading': '网页加载中，仍保留绑定',
    'offline': '未连接到课畔，请先打开课畔的 AI 陪读设置。',
    'auth': '配对已失效，请先在课畔中点击“一键配对”，再回到这里点击“一键连接”。',
    'auto-not-armed': '请先在课畔中点击“一键配对”，再在两分钟内回到这里点击“一键连接”。',
    'bad-code': '连接码无效或已过期，请在课畔重新生成。',
    'invalid-code': '请输入课畔生成的 8 位数字连接码。',
    'rate-limit': '尝试次数过多，请在课畔重新生成连接码。',
    'pair-first': '请先与课畔完成配对，再绑定聊天。',
    'not-existing-chat': '请先打开已创建的正式聊天。新聊天首页、登录页或分享页不支持绑定。',
    'wrong-page': '当前网页不是受支持的正式聊天，请先打开已创建的正式聊天。', 'document-changed': '聊天地址已变化，原绑定已撤销，请重新绑定。',
    'page-blocked': '请先在网页完成提示、权限确认或验证步骤。',
    'sign-in-required': '请先在网页完成登录。',
    'unsupported-composer': '未识别到聊天输入框，请确认当前网页是正式聊天。',
    'ambiguous-composer': '无法安全确定输入框，请关闭多余面板后重试。',
    'ambiguous-send': '无法安全确定发送按钮，请刷新网页或稍后再试。',
    'unavailable-send': '网页当前无法发送消息，请先返回聊天网页检查页面状态。',
    'busy': '网页正在生成回复，请等待回复完成。',
    'draft-present': '输入框已有未发送草稿，不会自动覆盖；请先发送或清空草稿。',
    'refresh-page': '绑定仍保留；如果未自动恢复，请刷新聊天网页。',
    'tab-unavailable': '聊天暂时不可用，仍保留绑定；待网页恢复后可继续接收。',
    'too-many-bindings': '最多绑定 6 个聊天，请先解绑不再使用的聊天。',
    'unsupported-browser': '当前 Edge 版本不支持安全的扩展存储，请更新 Edge。',
    'bridge-error': '连接失败，请先确认课畔已运行且聊天网页正常，再重试。',
    'bad-response': '课畔版本可能不匹配，请先更新课畔。',
    'desktop-update': '请更新并打开新版课畔，再连接网页陪读。',
    'deadline-expired': '本条已超时，未提交到网页。',
    'adapter-error': '网页界面暂时无法识别，未发送消息；请先刷新聊天网页后重试。',
    'submission-unconfirmed': '未能确认发送结果，不会自动重发。请先在聊天网页中确认是否已发送。',
    'input-not-confirmed': '网页未接受本次输入，不会自动重发。请先检查聊天网页输入框状态。',
    'not-bound': '该聊天未绑定。',
  });
  let busy = false;
  let pairingForm = false;
  let showCode = false;
  let latest = null;
  const bindingRows = new Map();
  let refreshSequence = 0;
  let refreshInFlight = false;

  function words(code) { return MESSAGES[code] || MESSAGES['bridge-error']; }

  function notice(message, success = false) {
    const target = el('notice');
    target.textContent = message || '';
    target.hidden = !message;
    target.classList.toggle('success', success);
  }

  async function send(message) {
    try { return await chrome.runtime.sendMessage(message); }
    catch (_) { return { ok: false, code: 'bridge-error' }; }
  }

  function renderBindings(bindings) {
    const list = el('bindings');
    const present = new Set(bindings.map(binding => binding.id));
    for (const [id, parts] of bindingRows) {
      if (!present.has(id)) {
        parts.row.remove();
        bindingRows.delete(id);
      }
    }
    for (const [index, binding] of bindings.entries()) {
      let parts = bindingRows.get(binding.id);
      if (!parts) {
        const row = document.createElement('div');
        row.className = 'binding';
        row.setAttribute('role', 'listitem');
        const info = document.createElement('div'); info.className = 'binding-info';
        const title = document.createElement('div'); title.className = 'binding-name';
        const status = document.createElement('div'); status.className = 'binding-status';
        const button = document.createElement('button'); button.type = 'button'; button.textContent = '解绑';
        const id = binding.id;
        button.addEventListener('click', () => { void act({ type: 'ls-unbind', id }, '已解绑，后续课堂文字不会再发送到该聊天。'); });
        info.append(title, status); row.append(info, button);
        parts = { row, title, status, button };
        bindingRows.set(id, parts);
      }
      const name = `${Identity.LABELS[binding.provider]} · ${binding.title}`;
      const detail = words(binding.ready ? 'ready' : binding.reason);
      if (parts.title.textContent !== name) {
        parts.title.textContent = name;
        parts.title.title = name;
        parts.button.setAttribute('aria-label', '解绑 ' + name);
      }
      if (parts.status.textContent !== detail) parts.status.textContent = detail;
      parts.status.classList.toggle('ready', binding.ready === true);
      parts.button.disabled = busy;
      // Keep the same button node in the same place during background refresh;
      // rebuilding it constantly steals keyboard focus and scroll position.
      if (list.children[index] !== parts.row) list.insertBefore(parts.row, list.children[index] || null);
    }
    el('binding-count').textContent = String(bindings.length);
  }

  function render(state) {
    if (!state?.ok) {
      el('connection-status').textContent = words(state?.code);
      el('connection-dot').className = 'dot';
      el('connection').dataset.state = 'error';
      return;
    }
    latest = state;
    el('connection').dataset.state = state.connected ? 'connected' :
      state.error === 'auth' ? 'error' : state.paired ? 'waiting' : 'checking';
    el('connection-dot').className = 'dot ' + (state.connected ? 'connected' : state.paired ? 'waiting' : '');
    el('connection-status').textContent = state.connected ? '已连接课畔'
      : !state.paired ? '尚未配对' : state.error === 'auth' ? '需要重新配对' : '已配对 · 等待课畔';
    el('pair-card').hidden = state.paired && !pairingForm && state.error !== 'auth';
    el('pair-form').hidden = !showCode;
    el('show-code').textContent = showCode ? '收起备用连接码' : '使用备用连接码';
    el('account-actions').hidden = !state.paired;
    el('chat-card').hidden = !state.paired;
    el('bindings-card').hidden = !state.bindings.length;
    const active = state.current;
    el('current-chat').textContent = active
      ? `${Identity.LABELS[active.provider]} · ${active.title}`
      : '请先在当前标签页打开豆包、DeepSeek 或 Gemini 中已创建的正式聊天。';
    const already = state.bindings.some(binding => binding.current);
    el('bind').disabled = busy || !state.paired || !active || already;
    el('bind').textContent = already ? '当前聊天已绑定' : '绑定当前聊天';
    el('bind').classList.toggle('is-bound', already);
    el('pair').disabled = busy;
    el('auto-pair').disabled = busy;
    el('show-code').disabled = busy;
    el('unpair').disabled = busy;
    el('repair').disabled = busy;
    renderBindings(state.bindings);
  }

  async function refresh() {
    if (busy || refreshInFlight) return;
    const sequence = ++refreshSequence;
    refreshInFlight = true;
    try {
      const state = await send({ type: 'ls-popup-state' });
      if (!busy && sequence === refreshSequence) render(state);
    } finally {
      refreshInFlight = false;
      if (!busy && sequence !== refreshSequence) void refresh();
    }
  }

  async function act(message, successText) {
    if (busy) return;
    busy = true;
    ++refreshSequence;
    if (latest) render(latest);
    try {
      const result = await send(message);
      if (result?.ok) {
        if (message.type === 'ls-pair' || message.type === 'ls-pair-auto') {
          pairingForm = false;
          showCode = false;
          el('code').value = '';
        }
        notice(successText, true);
      } else notice(words(result?.code));
    } finally {
      busy = false;
      await refresh();
    }
  }

  el('pair-form').addEventListener('submit', event => {
    event.preventDefault();
    void act({ type: 'ls-pair', code: el('code').value.trim() }, '配对成功。请打开已创建的正式聊天，再点击“绑定当前聊天”。');
  });
  el('auto-pair').addEventListener('click', () => {
    void act({ type: 'ls-pair-auto' }, '配对成功。请打开已创建的正式聊天，再点击“绑定当前聊天”。');
  });
  el('show-code').addEventListener('click', () => {
    showCode = !showCode;
    if (latest) render(latest);
    if (showCode) el('code').focus();
  });
  el('bind').addEventListener('click', () => {
    void act({ type: 'ls-bind' }, '聊天已绑定。请回到课畔刷新聊天列表，并选择该聊天。');
  });
  el('repair').addEventListener('click', () => {
    pairingForm = !pairingForm;
    showCode = false;
    if (latest) render(latest);
    if (pairingForm) el('auto-pair').focus();
    notice(pairingForm ? '请先在课畔中点击“一键配对”。重新配对后，原有聊天绑定将被清除。' : '');
  });
  el('unpair').addEventListener('click', () => {
    void act({ type: 'ls-unpair' }, '已取消配对并清除聊天绑定。');
  });
  void refresh();
  setInterval(() => { void refresh(); }, 2200);
})();
