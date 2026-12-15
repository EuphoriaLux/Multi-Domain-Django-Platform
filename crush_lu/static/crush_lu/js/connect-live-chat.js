/* Incremental Connect chat. Text is inserted as textContent, never HTML. */
(() => {
  const root = document.querySelector('[data-connect-chat]');
  if (!root) return;
  const thread = root.querySelector('[data-thread]');
  const form = root.querySelector('[data-composer]');
  const older = root.querySelector('[data-older]');
  const newButton = root.querySelector('[data-new]');
  const pollStatus = root.querySelector('[data-poll-status]');
  const sendStatus = root.querySelector('[data-send-status]');
  const csrf = root.querySelector('[name=csrfmiddlewaretoken]')?.value;
  const ids = new Set([...thread.querySelectorAll('[data-message-id]')].map(e => +e.dataset.messageId));
  const acknowledged = new Set();
  let cursor = Math.max(0, ...ids), oldest = Math.min(Infinity, ...ids);
  let timer, polling = false, stopped = !form, sending = false, historyLoading = false;
  let pending = null;
  const submissionId = () => {
    if (typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    const bytes = window.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };
  const expiryChip = root.querySelector('[data-expiry-chip]');
  const expiryText = root.querySelector('[data-expiry-text]');
  // Sends roll chat.expires_at 7 days forward (either participant's), so
  // the header chip must be refreshed from the send/poll response — a
  // page-load-only value would keep showing the old, eventually past,
  // deadline. The server pre-renders closes_label so nothing here needs
  // to translate or format the date itself.
  const updateExpiry = data => {
    if (!expiryChip) return;
    if (!data.closes_label) { expiryChip.hidden = true; return; }
    if (expiryText) expiryText.textContent = data.closes_label;
  };
  const nearBottom = () => thread.scrollHeight - thread.clientHeight - thread.scrollTop < 70;
  // Two scrollable levels: the thread itself (bounded height, its own
  // internal scroll for long message lists) and the page around it (the
  // pinned coffee-date section, or the full venue-picker form when no plan
  // exists yet, can push the composer below the fold on a short viewport).
  // Both must move, or the composer can stay off-screen even once the
  // thread has scrolled to its own newest message.
  const bottom = () => {
    thread.scrollTop = thread.scrollHeight;
    (form || thread).scrollIntoView({block: 'end'});
    newButton.hidden = true;
    acknowledge();
  };
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    pollStatus.textContent = root.dataset.closed;
    if (form) form.querySelector('button').disabled = true;
  };
  async function request(url, options = {}) {
    // AbortController also works in WebViews without AbortSignal.timeout.
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const timeout = controller ? setTimeout(() => controller.abort(), 12000) : null;
    try {
      const response = await fetch(url, {
        credentials: 'same-origin', cache: 'no-store', ...options,
        headers: {Accept: 'application/json', 'X-CSRFToken': csrf || '', ...options.headers},
        signal: controller?.signal,
      });
      if ([401, 403, 404, 410].includes(response.status) || response.redirected) stop();
      if (!response.ok || response.redirected) throw new Error('request_failed');
      return await response.json();
    } finally {
      if (timeout !== null) clearTimeout(timeout);
    }
  }
  function bubble(message) {
    if (ids.has(message.id)) return null;
    ids.add(message.id);
    oldest = Math.min(oldest, message.id);
    root.querySelector('[data-empty]')?.remove();
    const element = document.createElement('div');
    element.dataset.messageId = message.id;
    element.dataset.mine = String(message.mine);
    element.className = 'max-w-[85%] rounded-2xl px-3.5 py-2 text-sm ' + (message.mine
      ? 'self-end bg-gradient-to-br from-crush-purple to-crush-pink text-white'
      : 'self-start bg-gray-100 dark:bg-slate-700 text-gray-800 dark:text-gray-100');
    const text = document.createElement('p');
    text.className = 'mb-0 whitespace-pre-wrap break-words';
    text.textContent = message.text;
    const time = document.createElement('time');
    time.className = 'block text-xs opacity-80';
    time.dateTime = message.sent_at;
    time.textContent = new Date(message.sent_at).toLocaleString(document.documentElement.lang);
    element.append(text, time);
    return element;
  }
  function append(message) {
    const element = bubble(message);
    if (!element) return false;
    // A send response can arrive before the next poll; keep server order.
    const next = [...thread.querySelectorAll('[data-message-id]')].find(e => +e.dataset.messageId > message.id);
    thread.insertBefore(element, next || null);
    return true;
  }
  async function acknowledge() {
    if (document.hidden || stopped) return;
    const bounds = thread.getBoundingClientRect();
    const visible = [...thread.querySelectorAll('[data-mine="false"]')].filter(e => {
      const rect = e.getBoundingClientRect();
      return rect.bottom > Math.max(bounds.top, 0) && rect.top < Math.min(bounds.bottom, window.innerHeight) && !acknowledged.has(+e.dataset.messageId);
    }).slice(0, 100).map(e => +e.dataset.messageId);
    if (!visible.length) return;
    visible.forEach(id => acknowledged.add(id));
    const body = new URLSearchParams();
    visible.forEach(id => body.append('message_ids', id));
    try { await request(root.dataset.readUrl, {method: 'POST', body}); }
    catch { visible.forEach(id => acknowledged.delete(id)); }
  }
  async function poll() {
    clearTimeout(timer);
    if (stopped || document.hidden || polling) return;
    polling = true;
    let delay = 5000;
    try {
      const data = await request(root.dataset.messagesUrl + '?after=' + cursor);
      if (!data.is_open) stop();
      updateExpiry(data);
      const stick = nearBottom();
      let added = false;
      for (const message of data.messages) {
        added = append(message) || added;
        cursor = Math.max(cursor, message.id);
      }
      if (added && stick) bottom();
      else if (added) newButton.hidden = false;
      if (data.has_more) delay = 0;
      if (!stopped) pollStatus.textContent = '';
      acknowledge();
    } catch {
      delay = 30000;
      if (!stopped) pollStatus.textContent = root.dataset.retrying;
    } finally {
      polling = false;
      if (!stopped && !document.hidden) timer = setTimeout(poll, delay);
    }
  }
  older.addEventListener('click', async () => {
    if (historyLoading || !Number.isFinite(oldest)) return;
    historyLoading = true;
    older.disabled = true;
    try {
      const data = await request(root.dataset.messagesUrl + '?before=' + oldest);
      if (!data.is_open) stop();
      const height = thread.scrollHeight, top = thread.scrollTop;
      data.messages.forEach(append);
      thread.scrollTop = top + thread.scrollHeight - height;
      older.hidden = !data.has_older;
      acknowledge();
    } catch { pollStatus.textContent = root.dataset.retrying; }
    finally { historyLoading = false; older.disabled = false; }
  });
  form?.addEventListener('submit', async event => {
    // Keep the normal POST fallback when Web Crypto itself is unavailable.
    if (!sending && !stopped && typeof window.crypto?.randomUUID !== 'function' && typeof window.crypto?.getRandomValues !== 'function') return;
    event.preventDefault();
    if (sending || stopped || !form.reportValidity()) return;
    const input = form.elements.message;
    const text = input.value;
    if (!pending || pending.text !== text) pending = {text, id: submissionId()};
    sending = true;
    form.querySelector('button').disabled = true;
    sendStatus.textContent = root.dataset.sending;
    const body = new FormData(form);
    body.set('client_submission_id', pending.id);
    try {
      const data = await request(form.action, {method: 'POST', body});
      append(data.message);
      updateExpiry(data);
      if (input.value === text) input.value = '';
      pending = null;
      sendStatus.textContent = '';
      bottom();
      // Do not advance the polling cursor: unseen incoming messages may precede this send.
      poll();
    } catch { sendStatus.textContent = root.dataset.failed; }
    finally { sending = false; form.querySelector('button').disabled = stopped; }
  });
  thread.addEventListener('scroll', () => { if (nearBottom()) newButton.hidden = true; acknowledge(); });
  window.addEventListener('scroll', acknowledge, {passive: true});
  newButton.addEventListener('click', bottom);
  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (!document.hidden) { poll(); acknowledge(); }
  });
  const keyboard = event => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const edge = viewport.offsetTop + viewport.height;
    const inset = Math.max(0, window.innerHeight - edge);
    root.style.setProperty('--connect-keyboard', inset + 'px');
    // A tall date form can leave the entire thread below the keyboard.
    // Sticky positioning stops at the thread's top. Move the page as well
    // when the keyboard opens, without fighting manual scroll or pinch zoom.
    if (event?.type !== 'resize' || viewport.scale !== 1 || !inset ||
        !form?.contains(document.activeElement)) return;
    const composer = form.getBoundingClientRect();
    const bottomEdge = nearBottom()
      ? thread.getBoundingClientRect().bottom + composer.height
      : composer.bottom;
    if (bottomEdge > edge) {
      window.scrollBy({top: Math.ceil(bottomEdge - edge), behavior: 'instant'});
    }
  };
  window.visualViewport?.addEventListener('resize', keyboard);
  window.visualViewport?.addEventListener('scroll', keyboard);
  keyboard();
  // `older.hidden` is set server-side from the same >=50 rule (see
  // chat_detail.html's has_older) so the button never flashes visible then
  // disappears while this script loads.
  bottom();
  poll();
})();
