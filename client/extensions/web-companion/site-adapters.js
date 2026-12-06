/* Only the visible, ordinary chat controls of the explicitly bound page.
 * No service endpoints, cookies, history, account data or background sends.
 * An unfamiliar/ambiguous control is a stop condition, not a reason to guess.
 */
(() => {
  'use strict';

  const Identity = globalThis.LessonScribeWebIdentity;
  const PROVIDERS = new Set(['doubao', 'deepseek', 'gemini']);
  const EDITORS = 'textarea,[contenteditable="true"],[contenteditable="plaintext-only"]';
  const BUTTONS = 'button,[role="button"]';
  const EDITOR_IDS = new Set([
    'chat-input', 'chat-input-input', 'chat-input-textarea', 'chat-textarea',
    'message-input', 'message-textarea', 'prompt-input', 'prompt-textarea', 'chat-composer',
    'message-composer', 'composer-input', 'input-box',
  ]);
  const SEND_IDS = new Set([
    'send', 'send-btn', 'send-button', 'send-message', 'send-message-button',
    'message-send', 'message-send-button', 'chat-send', 'chat-send-button', 'chat-input-send',
    'chat-input-send-button', 'chat-send-btn', 'submit-prompt', 'submit-prompt-button',
    'prompt-submit', 'prompt-submit-button',
  ]);
  const SEND_LABELS = new Set([
    'send', 'send message', 'send prompt', 'submit prompt', 'submit message',
    '发送', '发送消息', '发送提示', '提交提示', '提交消息', '送出', '送出訊息', '傳送訊息',
  ]);
  const BUSY_LABELS = new Set([
    'stop generating', 'stop generation', 'stop response', 'stop answering', 'stop answer',
    'stop response generation', '停止生成', '停止回复', '停止回答', '停止输出', '停止回應', '停止回覆',
  ]);
  const BUSY_IDS = new Set(['stop-generating', 'stop-generation', 'stop-response', 'stop-button',
    'stop-generation-button', 'stop-response-button', 'chat-stop-button', 'stop-answer']);
  const SIGNIN_LABELS = new Set(['sign in', 'log in', 'login', 'sign up', '登录', '登錄', '登入', '立即登录']);
  const SIGNIN_IDS = new Set(['signin', 'sign-in', 'login', 'log-in', 'signin-button', 'sign-in-button', 'login-button', 'log-in-button']);
  const ATTACHMENT_LABELS = new Set([
    'remove attachment', 'remove file', 'remove image', 'delete attachment', 'remove uploaded file',
    '移除附件', '删除附件', '移除文件', '删除文件', '移除图片', '删除图片',
  ]);
  const IDENTIFIERS = ['id', 'data-testid', 'data-test-id', 'data-e2e', 'data-test', 'data-action'];
  const MAX_TEXT = 200_000;
  let sending = false;

  const yes = () => ({ ready: true, reason: 'ready' });
  const no = reason => ({ ready: false, reason });
  const failed = reason => ({ ok: false, reason });
  const attr = (el, name) => el.getAttribute(name) || '';
  const norm = s => String(s || '').trim().replace(/\s+/gu, ' ').toLowerCase();
  const key = s => norm(s).replace(/[_\s]+/gu, '-');
  const normalizeNewlines = s => String(s ?? '').replace(/\r\n?/gu, '\n');
  const items = (scope, query) => Array.from(scope.querySelectorAll(query));

  function allowedLocation(provider, href) {
    if (!PROVIDERS.has(provider)) return false;
    return Identity?.identify(href)?.provider === provider;
  }

  function sameLocation(provider, expected) {
    return Identity?.matches(location.href, provider, expected) === true;
  }

  function visible(el) {
    if (!el || !el.isConnected || !el.getClientRects().length) return false;
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    const win = el.ownerDocument.defaultView;
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      if (e.hidden || e.inert || attr(e, 'aria-hidden') === 'true') return false;
      const style = win.getComputedStyle(e);
      if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse' || style.opacity === '0') return false;
    }
    return true;
  }

  function enabled(el) {
    if (!visible(el) || el.disabled || el.matches(':disabled') || el.readOnly || el.classList.contains('ds-button--disabled')) return false;
    const win = el.ownerDocument.defaultView;
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      if (e.inert || attr(e, 'aria-disabled') === 'true' || win.getComputedStyle(e).pointerEvents === 'none') return false;
    }
    return true;
  }

  const values = el => IDENTIFIERS.map(name => key(attr(el, name))).filter(Boolean);
  const labelValues = (el, allowText = true) => {
    const result = [norm(attr(el, 'aria-label')), norm(attr(el, 'title'))];
    // Read visible text only on controls in the bounded composer scope, never
    // on arbitrary page-wide buttons (which may include past chat titles).
    if (allowText) {
      const value = String(el.innerText || '');
      if (value.length <= 40) result.push(norm(value));
    }
    return result.filter(Boolean);
  };
  const labelIn = (el, labels, allowText = true) => labelValues(el, allowText).some(v => labels.has(v));

  function editorCandidate(el) {
    return visible(el) && enabled(el) && attr(el, 'aria-readonly') !== 'true' &&
      attr(el, 'role') !== 'searchbox' && !el.classList.contains('ql-clipboard') &&
      (el.tagName === 'TEXTAREA' || el.isContentEditable);
  }

  function doubaoComposer(editor) {
    // Current Doubao renders the editor marker on a wrapper, not the actual
    // Tiptap/ProseMirror contenteditable. Recognize the observed dedicated
    // guidance-input hierarchy, rather than treating any rich editor as chat.
    if (!editor.classList.contains('tiptap') || !editor.classList.contains('ProseMirror') || !editor.isContentEditable) return null;
    const marker = editor.parentElement?.closest('[data-testid="chat_input_input"]');
    const viewport = marker?.closest('.guidance-input-editor-viewport');
    const wrapper = viewport?.closest('.guidance-input-editor-wrapper');
    const scope = wrapper?.closest('.guidance-input-content');
    return scope && visible(scope) ? scope : null;
  }

  function geminiSimplifiedComposer(editor) {
    if (attr(editor, 'role') !== 'textbox' || !editor.isContentEditable || !editor.classList.contains('ql-editor') ||
      !editor.classList.contains('new-input-ui') || !editor.closest('rich-textarea')) return null;
    const scope = editor.closest('.text-input-field.simplified-input-area');
    return scope && visible(scope) ? scope : null;
  }

  function deepseekArrowButton(button) {
    // The observed DeepSeek action is an unlabeled role=button DIV. Its
    // distinctive round primary control plus this exact upward arrow path
    // disambiguate Send from the similarly shaped Stop and attachment
    // controls. Do not use location, SVG size, or the class alone.
    if (button.tagName !== 'DIV' || attr(button, 'role') !== 'button' ||
      !['ds-button', 'ds-button--primary', 'ds-button--filled', 'ds-button--circle',
        'ds-button--m', 'ds-button--icon-relative-m'].every(c => button.classList.contains(c))) return false;
    const svg = items(button, 'svg[viewBox="0 0 16 16"]').filter(visible);
    if (svg.length !== 1) return false;
    const paths = items(svg[0], 'path');
    return paths.length === 1 && attr(paths[0], 'd').startsWith('M8.3125 0.980206C8.66767 1.05312 8.97902 1.2042 9.2627 1.43235') &&
      attr(paths[0], 'd').includes('L14.707 6.8347L13.293 8.24876L9 3.95579V15.0417H7V3.95579');
  }

  function semanticEditor(provider, el) {
    if (provider === 'doubao' && doubaoComposer(el)) return true;
    if (values(el).some(v => EDITOR_IDS.has(v))) return true;
    const descriptions = [attr(el, 'aria-label'), attr(el, 'placeholder'), attr(el, 'data-placeholder')].map(norm);
    if (descriptions.some(v => /^(?:message deepseek|send deepseek a message|message doubao|type a message|enter a message|send a message|发消息(?:[。… .]|或.*)?|发送消息(?:给.*)?|输入消息|请输入消息|给\s*deepseek\s*(?:发|发送)消息|给豆包发消息)(?:[!！。… .]*)$/u.test(v))) return true;
    if (provider === 'doubao' && descriptions.some(v => /^(?:发消息或.*|输入你的问题|输入你的问题或.*|输入消息或.*)$/u.test(v))) return true;
    if (provider === 'deepseek' && descriptions.some(v => /^(?:message\s+deepseek|给\s*deepseek\s*发送消息|输入你的问题|向\s*deepseek\s*提问)$/u.test(v))) return true;
    // Gemini's public composer uses rich-textarea > div.ql-editor, role=textbox.
    if (provider === 'gemini' && (descriptions.some(v => /^(?:enter a prompt(?: here| for gemini)?|type a prompt|ask gemini|向\s*gemini\s*提问|(?:在此处)?输入提示(?:字词)?|在这(?:里|裡)输入提示|输入你的提示|輸入提示)$/u.test(v)) ||
      (el.classList.contains('ql-editor') && attr(el, 'role') === 'textbox' && !!el.closest('rich-textarea')))) return true;
    // Explicit nearby composer container is acceptable; a generic textarea
    // on its own (or one in history/edit/search) is not a known chat input.
    let parent = el.parentElement;
    for (let i = 0; parent && i < 3; i++, parent = parent.parentElement) {
      if (parent.tagName === 'BODY' || parent.tagName === 'HTML') break;
      const markers = [...values(parent), ...Array.from(parent.classList, key)];
      if (markers.some(v => ['chat-input', 'chat-input-container', 'chat-composer', 'message-composer', 'message-input', 'message-input-container', 'composer-input', 'prompt-input'].includes(v))) return true;
      if (provider === 'gemini' && parent.tagName === 'RICH-TEXTAREA') return attr(el, 'role') === 'textbox' && el.isContentEditable;
    }
    return false;
  }

  function findEditor(provider) {
    const candidates = items(document, EDITORS).filter(el => editorCandidate(el) && semanticEditor(provider, el));
    if (candidates.length > 1) return { reason: 'ambiguous-composer' };
    if (!candidates.length) return { reason: 'unsupported-composer' };
    return { editor: candidates[0] };
  }

  function isSend(provider, button) {
    if (labelIn(button, SEND_LABELS) || values(button).some(v => SEND_IDS.has(v))) return true;
    if (provider === 'gemini' && (labelIn(button, new Set(['submit', '提交'])) || button.classList.contains('send-button') || button.classList.contains('send-button-rounded') ||
      labelValues(button, false).some(v => /^(?:send message|send prompt|submit|发送消息|提交提示)\s*\([^)]+\)$/u.test(v)) ||
      items(button, 'mat-icon[data-mat-icon-name="send"]').some(visible))) return true;
    if (provider === 'deepseek' && (button.classList.contains('chat-send-button') || deepseekArrowButton(button))) return true;
    if (provider === 'doubao' && (button.classList.contains('send-message-button') || button.classList.contains('chat-send-button'))) return true;
    return false;
  }

  function isBusy(button, scoped = false) {
    if (!visible(button) || !enabled(button)) return false;
    return labelIn(button, BUSY_LABELS, scoped) || values(button).some(v => BUSY_IDS.has(v)) ||
      (scoped && (labelIn(button, new Set(['stop', '停止', '取消生成'])) || button.classList.contains('stop-button')));
  }

  function pageBlocker() {
    if (items(document, '[aria-modal="true"],dialog[open],[role="dialog"]').some(visible)) return 'page-blocked';
    if (items(document, 'button,[role="button"],a[href]').some(el => visible(el) &&
      (labelIn(el, SIGNIN_LABELS, false) || values(el).some(v => SIGNIN_IDS.has(v))))) return 'sign-in-required';
    // Mere presence of an authentication field is a blocker. Never access
    // its value or inspect credentials.
    if (items(document, 'input[type="password"],input[autocomplete="one-time-code"]').some(visible)) return 'sign-in-required';
    if (items(document, BUTTONS).some(el => isBusy(el, false))) return 'busy';
    return null;
  }

  function doubaoSend(button) {
    return button.tagName === 'BUTTON' && attr(button, 'id') === 'flow-end-msg-send' &&
      attr(button, 'data-testid') === 'chat_input_send_button';
  }

  function doubaoControls(editor, base) {
    // Empty Doubao chat shows a microphone instead of Send. Permit entering a
    // draft only inside this recognized composer; never use the microphone or
    // any anonymous button as a fallback. After input the exact Send control
    // must appear and be enabled before the usual one-click confirmation.
    const baseButtons = items(base, BUTTONS).filter(visible);
    if (baseButtons.length > 32) return { reason: 'ambiguous-send' };
    if (items(base, EDITORS).some(el => el !== editor && editorCandidate(el))) return { reason: 'ambiguous-composer' };
    if (attr(base, 'aria-busy') === 'true' || baseButtons.some(el => isBusy(el, true))) return { reason: 'busy' };
    const hasAnchor = marker => baseButtons.some(el => attr(el, 'data-testid') === marker);
    const dormant = hasAnchor('upload_file_button') && hasAnchor('chat_input_action_model');
    let scope = base;
    // The action bar can be a sibling immediately above the guidance content
    // in the observed editor hierarchy. Bound the lookup to two ancestors.
    for (let i = 0; scope && i < 3; i++, scope = scope.parentElement) {
      if (scope.tagName === 'BODY' || scope.tagName === 'HTML') break;
      const buttons = items(scope, BUTTONS).filter(visible);
      if (buttons.length > 32 || items(scope, EDITORS).some(el => el !== editor && editorCandidate(el))) {
        if (buttons.some(doubaoSend)) return { reason: 'ambiguous-send' };
        break;
      }
      const send = buttons.filter(doubaoSend);
      const other = buttons.filter(el => !doubaoSend(el) && isSend('doubao', el));
      if (send.length > 1 || (send.length && other.length) || (i === 0 && other.length)) return { reason: 'ambiguous-send' };
      if (send.length === 1) {
        if (attr(scope, 'aria-busy') === 'true' || buttons.some(el => isBusy(el, true))) return { reason: 'busy' };
        return { scope, button: send[0] };
      }
    }
    return dormant ? { scope: base, deferred: true } : { reason: 'unavailable-send' };
  }

  function controls(provider, editor) {
    // Find one specific send control in the closest bounded composer region.
    // Never fall back to a page-global button, its order, a generic submit,
    // CSS coordinates, or keyboard Enter.
    const doubao = provider === 'doubao' && doubaoComposer(editor);
    if (doubao) return doubaoControls(editor, doubao);
    let scope = editor.parentElement;
    for (let i = 0; scope && i < 9; i++, scope = scope.parentElement) {
      if (scope.tagName === 'BODY' || scope.tagName === 'HTML') break;
      const buttons = items(scope, BUTTONS).filter(visible);
      if (buttons.length > 32) return { reason: 'ambiguous-send' };
      if (attr(scope, 'aria-busy') === 'true' || buttons.some(el => isBusy(el, true))) return { reason: 'busy' };
      const send = buttons.filter(el => isSend(provider, el));
      if (send.length > 1) return { reason: 'ambiguous-send' };
      if (send.length === 1) {
        // If scope contains another visible input, we cannot establish that
        // the send control belongs to this particular composer.
        if (items(scope, EDITORS).some(el => el !== editor && editorCandidate(el))) return { reason: 'ambiguous-composer' };
        return { scope, button: send[0] };
      }
      // Gemini's ordinary composer publicly renders a Dictate control while
      // the editor is empty; the distinct Submit/Send control appears only
      // after text entry. This narrowly identified composer may accept a draft,
      // but no send is possible until the explicit send control has appeared.
      const simplifiedGemini = provider === 'gemini' && scope === geminiSimplifiedComposer(editor) &&
        buttons.some(button => attr(button, 'data-test-id') === 'bard-mode-menu-button');
      if (provider === 'gemini' && (scope.tagName === 'INPUT-AREA-V2' || simplifiedGemini) &&
        editor.classList.contains('ql-editor') && editor.closest('rich-textarea') &&
        items(scope, EDITORS).filter(editorCandidate).length === 1 &&
        buttons.some(button => labelValues(button, false).some(v => /^(?:dictate|语音输入|听写|語音輸入)(?:\s*\([^)]+\))?$/u.test(v))) &&
        buttons.some(button => labelValues(button, false).some(v => /^(?:upload & tools|add files|上传和工具|上传文件|添加文件|上傳和工具)$/u.test(v)))) {
        return { scope, deferred: true };
      }
    }
    return { reason: 'unavailable-send' };
  }

  function hasAttachments(editor, scope) {
    if (editor.tagName !== 'TEXTAREA' && items(editor, 'img,video,audio,iframe,[contenteditable="false"]').length) return true;
    if (scope) {
      if (items(scope, 'input[type="file"]').some(el => el.files && el.files.length > 0)) return true;
      if (items(scope, BUTTONS).some(el => visible(el) && labelIn(el, ATTACHMENT_LABELS))) return true;
    }
    return false;
  }

  function hasDraft(editor, scope) {
    if (editor.tagName === 'TEXTAREA') {
      if (editor.value !== '') return true;
    } else {
      // A blank rich editor often contains <p><br></p>. That is not a draft;
      // literal user whitespace, text, inline chips, images, etc. are.
      if ((editor.textContent || '') !== '') return true;
    }
    return hasAttachments(editor, scope);
  }

  function inspect(provider, expected, requireEmpty) {
    if (!sameLocation(provider, expected)) return { reason: 'wrong-page' };
    const blocked = pageBlocker();
    if (blocked) return { reason: blocked };
    const located = findEditor(provider);
    if (!located.editor) return located;
    const found = controls(provider, located.editor);
    if (!found.button && !found.deferred) return found;
    if (requireEmpty && hasDraft(located.editor, found.scope)) return { reason: 'draft-present' };
    return { editor: located.editor, scope: found.scope, button: found.button, deferred: found.deferred };
  }

  function textRepresentations(editor) {
    if (editor.tagName === 'TEXTAREA') return [normalizeNewlines(editor.value)];
    const raw = normalizeNewlines(editor.textContent || '');
    const rendered = normalizeNewlines(editor.innerText || '');
    const alternatives = [raw, rendered];
    // Quill/contenteditable may normalize newlines into paragraph nodes.
    const children = Array.from(editor.children);
    if (children.length && children.every(el => ['P', 'DIV'].includes(el.tagName)) &&
      Array.from(editor.childNodes).every(el => el.nodeType === 1)) {
      alternatives.push(children.map(el => normalizeNewlines(el.textContent || '')).join('\n'));
    }
    return alternatives;
  }

  function containsTextExactly(editor, text) {
    if (editor.tagName !== 'TEXTAREA' && items(editor, 'img,video,audio,iframe,[contenteditable="false"]').length) return false;
    return textRepresentations(editor).includes(text);
  }

  function insertPlainText(editor, text) {
    const doc = editor.ownerDocument;
    const win = doc.defaultView;
    const nativeRichScope = doubaoComposer(editor) || geminiSimplifiedComposer(editor);
    if (editor.tagName === 'TEXTAREA') {
      const setter = Object.getOwnPropertyDescriptor(win.HTMLTextAreaElement.prototype, 'value')?.set;
      if (!setter) return false;
      setter.call(editor, text);
    } else if (nativeRichScope) {
      // ProseMirror and Quill keep an internal document synchronized with browser
      // editing. Directly replacing its DOM can leave its Send action unaware
      // of the draft. Use Chromium's ordinary plain-text insertion, with a
      // caret only in this exact empty editor, and let its input event update
      // the normal site editor. No HTML, clipboard or private editor API.
      editor.focus({ preventScroll: true });
      if (doc.activeElement !== editor || hasDraft(editor, nativeRichScope)) return false;
      const selection = doc.getSelection();
      if (!selection || typeof doc.execCommand !== 'function') return false;
      const caret = doc.createRange();
      caret.selectNodeContents(editor);
      caret.collapse(true);
      selection.removeAllRanges();
      selection.addRange(caret);
      let input = false;
      const seenInput = () => { input = true; };
      editor.addEventListener('input', seenInput);
      let inserted;
      try { inserted = doc.execCommand('insertText', false, text); }
      finally { editor.removeEventListener('input', seenInput); }
      if (!inserted) return false;
      // Chrome usually emits input for this native edit. If a browser omits
      // it, notify ordinary listeners once, never repeat the insertion.
      if (input) return true;
    } else if (editor.classList.contains('ql-editor')) {
      // Preserve Quill's paragraph structure without interpreting any input
      // as markup. Only text nodes and empty paragraphs are constructed.
      const nodes = text.split('\n').map(line => {
        const node = doc.createElement('p');
        node.appendChild(line ? doc.createTextNode(line) : doc.createElement('br'));
        return node;
      });
      editor.replaceChildren(...nodes);
    } else {
      editor.replaceChildren(doc.createTextNode(text));
    }
    const event = typeof win.InputEvent === 'function'
      ? new win.InputEvent('input', { bubbles: true, composed: true, inputType: 'insertText', data: text })
      : new win.Event('input', { bubbles: true, composed: true });
    editor.dispatchEvent(event);
    return true;
  }

  function discardUnsentDraft(provider, expected, permitted, draft, text) {
    if (!permitted() || !sameLocation(provider, expected) || draft.edited) return;
    const editor = draft.editor;
    if (!editor.isConnected || findEditor(provider).editor !== editor ||
        hasAttachments(editor, draft.scope) || !containsTextExactly(editor, text)) return;
    if (editor.tagName === 'TEXTAREA') {
      insertPlainText(editor, '');
    } else {
      const doc = editor.ownerDocument;
      if (doc.activeElement !== editor || typeof doc.execCommand !== 'function') return;
      const selection = doc.getSelection();
      if (!selection) return;
      // Only the text inserted into this exact rich editor belongs to this job.
      const range = doc.createRange();
      range.selectNodeContents(editor);
      selection.removeAllRanges();
      selection.addRange(range);
      doc.execCommand('delete', false);
    }
  }

  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  function probe(provider) {
    try {
      if (sending) return no('busy');
      const state = inspect(provider, location.href, true);
      // A disabled send button while the editor is empty is expected. It
      // must become visibly enabled after input; we never click it disabled.
      return state.button || state.deferred ? yes() : no(state.reason);
    } catch (_) { return no('adapter-error'); }
  }

  async function send(provider, rawText, expectedIdentity, stillBound, deadline = Infinity) {
    if (sending) return failed('busy');
    if (typeof rawText !== 'string' || !rawText.trim() || rawText.length > MAX_TEXT || rawText.includes('\0')) return failed('invalid-prompt');
    const expected = typeof expectedIdentity === 'string' ? expectedIdentity : location.href;
    const text = normalizeNewlines(rawText);
    const permitted = () => typeof stillBound !== 'function' || stillBound() === true;
    const expired = () => performance.timeOrigin + performance.now() >= deadline;
    if (expired()) return failed('deadline-expired');
    if (!sameLocation(provider, expected) || !permitted()) return failed('wrong-page');
    sending = true;
    let draft = null;
    let clicked = false;
    const markEdited = () => { draft.edited = true; };
    try {
      const start = inspect(provider, expected, true);
      if (!start.button && !start.deferred) return failed(start.reason);
      if (!sameLocation(provider, expected) || !permitted() || hasDraft(start.editor, start.scope)) return failed('document-changed');
      if (expired()) return failed('deadline-expired');
      if (!insertPlainText(start.editor, text)) return failed('input-not-confirmed');
      draft = {editor: start.editor, scope: start.scope, edited: false};
      draft.editor.addEventListener('beforeinput', markEdited);

      // Let the site's normal input listener/render update the composer.
      // Never repeat the insertion, press Enter, or search for private APIs.
      let submit = null;
      for (let i = 0; i < 16; i++) {
        await delay(100);
        if (expired()) return failed('deadline-expired');
        if (!sameLocation(provider, expected) || !permitted()) return failed('document-changed');
        const state = inspect(provider, expected, false);
        if (state.editor && hasAttachments(state.editor, state.scope)) return failed('draft-present');
        if (state.button && containsTextExactly(state.editor, text) && enabled(state.button)) {
          submit = state;
          break;
        }
        if (state.editor && !containsTextExactly(state.editor, text)) return failed('input-not-confirmed');
        if (['busy', 'page-blocked', 'sign-in-required', 'ambiguous-send', 'ambiguous-composer'].includes(state.reason)) return failed(state.reason);
      }
      if (!submit) return failed('input-not-confirmed');

      // Revalidate synchronously immediately before the one ordinary click.
      // Any user-edited draft or changed chat URL is left untouched.
      const current = inspect(provider, expected, false);
      if (!sameLocation(provider, expected) || !permitted() || current.button !== submit.button || current.editor !== submit.editor ||
        !containsTextExactly(submit.editor, text) || !enabled(submit.button) || hasAttachments(submit.editor, submit.scope)) return failed('document-changed');
      if (expired()) return failed('deadline-expired');
      clicked = true;
      submit.button.click();

      // An acknowledgement is only visible UI acceptance, not an AI reply.
      // If the input did not clear, page changed, or receipt is uncertain,
      // return failure; never click a second time (which can duplicate text).
      for (let i = 0; i < 25; i++) {
        await delay(100);
        if (!sameLocation(provider, expected)) return failed('document-changed');
        const blocked = pageBlocker();
        if (blocked === 'sign-in-required' || blocked === 'page-blocked') return failed(blocked);
        const found = findEditor(provider);
        if (found.editor && !hasDraft(found.editor, null)) return { ok: true, reason: 'submitted' };
      }
      return failed('submission-unconfirmed');
    } catch (_) {
      return failed('adapter-error');
    } finally {
      if (draft) {
        draft.editor.removeEventListener('beforeinput', markEdited);
        if (!clicked) {
          try { discardUnsentDraft(provider, expected, permitted, draft, text); }
          catch (_) { /* Keep the draft if the editor cannot confirm ownership. */ }
        }
      }
      sending = false;
    }
  }

  globalThis.LessonScribeSiteAdapter = Object.freeze({ probe, send });
})();
