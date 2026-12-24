'use strict';
/* Chat sahifasi (minimal JavaScript): WebSocket orqali real vaqt, forma yuborishni jonlantirish.
 * JavaScript o'chiq bo'lsa ham chat oddiy formalar bilan ishlaydi.
 * Foydalanuvchi matni DOM'ga FAQAT textContent bilan qo'yiladi. Xabar HTML'i serverdan keladi
 * (Django shabloni avtomatik escape qiladi) va DOMParser orqali tugunlarga aylantiriladi. */
(function () {
  const body = document.body;
  const ME = { sid: Number(body.dataset.sid), name: body.dataset.name };
  const $ = (id) => document.getElementById(id);
  const list = $('msg-list'), box = $('messages'), form = $('composer'), ta = $('text');
  let ws = null, wasOpen = false, retry = 0, kicked = false;
  const typers = new Map();
  let online = [];

  /* ---------- umumiy yordamchilar (voice.js va call.js ham ishlatadi) ---------- */
  const el = (tag, props, ...kids) => {
    const n = document.createElement(tag);
    for (const k of Object.keys(props || {})) {
      const v = props[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') n.className = v; else if (k === 'text') n.textContent = v;
      else if (k === 'on') for (const e of Object.keys(v)) n.addEventListener(e, v[e]);
      else if (k === 'attrs') for (const a of Object.keys(v)) n.setAttribute(a, v[a]);
      else n[k] = v;
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    return n;
  };
  const ico = (name, cls) => {
    const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('class', 'ico' + (cls ? ' ' + cls : ''));
    const u = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    u.setAttribute('href', '#i-' + name); s.appendChild(u); return s;
  };
  let toastBox = null;
  const toast = (text, err) => {
    if (!toastBox) { toastBox = el('div', { class: 'toasts', attrs: { role: 'status', 'aria-live': 'polite' } }); document.body.appendChild(toastBox); }
    const t = el('div', { class: 'toast' + (err ? ' err' : ''), text, });
    t.style.pointerEvents = 'auto';
    toastBox.appendChild(t); setTimeout(() => t.remove(), err ? 5000 : 3000);
  };
  const csrf = () => { const i = document.querySelector('input[name=csrfmiddlewaretoken]'); return i ? i.value : ''; };
  const initials = (n) => { const p = String(n).trim().split(/\s+/); return ((p[0] || '?')[0] + (p.length > 1 ? p[p.length - 1][0] : '')).toUpperCase(); };

  async function postForm(url, fd) {
    fd.set('csrfmiddlewaretoken', csrf());
    let r, data = null;
    try { r = await fetch(url, { method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch', 'Accept': 'application/json' } }); }
    catch (e) { throw new Error("Server bilan aloqa yo'q"); }
    try { data = await r.json(); } catch (e) { /* JSON emas */ }
    if (r.status === 401) { location.assign('/login/'); throw new Error('Sessiya tugadi'); }
    if (!r.ok || (data && data.ok === false)) throw new Error((data && data.error) || 'Xatolik yuz berdi');
    return data;
  }

  window.XC = { me: ME, el, ico, toast, csrf, initials, postForm, handlers: {}, send: (o) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }, getOnline: () => online, inCall: () => false };

  /* ---------- JavaScript yoqilganda ko'rinadigan elementlar ---------- */
  document.querySelectorAll('.js-only').forEach((b) => { b.hidden = false; });

  /* ---------- xabarlarni DOM'ga qo'shish ---------- */
  const parse = (html) => [...new DOMParser().parseFromString('<body>' + html + '</body>', 'text/html').body.children].map((n) => document.importNode(n, true));
  const markOwn = (n) => { if (Number(n.dataset.sid) === ME.sid) n.classList.add('own'); return n; };
  const near = () => box.scrollHeight - box.scrollTop - box.clientHeight < 140;
  const toBottom = () => { box.scrollTop = box.scrollHeight; };
  toBottom();
  const lastId = () => { const n = list.lastElementChild; return n ? Number(n.dataset.id) : 0; };

  function addMessages(html) {
    const stick = near();
    for (const n of parse(html)) {
      if ($('m' + n.dataset.id)) continue;
      list.appendChild(markOwn(n));
      if (Number(n.dataset.sid) === ME.sid) toBottom();
    }
    if (stick) toBottom();
  }
  function updateMessage(id, html) {
    const old = $('m' + id), nu = parse(html)[0];
    if (old && nu) old.replaceWith(markOwn(nu));
  }

  // Oldingi xabarlar
  const older = $('older');
  if (older) older.addEventListener('click', async (e) => {
    e.preventDefault();
    const first = list.firstElementChild; if (!first) return;
    try {
      const r = await (await fetch('/history/?before=' + first.dataset.id, { credentials: 'same-origin', headers: { Accept: 'application/json' } })).json();
      const prev = box.scrollHeight;
      const frag = document.createDocumentFragment();
      parse(r.html).forEach((n) => { if (!$('m' + n.dataset.id)) frag.appendChild(markOwn(n)); });
      list.insertBefore(frag, list.firstChild);
      box.scrollTop += box.scrollHeight - prev;
      if (!r.has_more) older.replaceWith(el('div', { class: 'mono start', text: 'SUHBAT BOSHI' }));
    } catch (err) { toast("Yuklab bo'lmadi", true); }
  });

  // Xabarni o'chirish (JavaScriptsiz bo'lsa brauzer o'zi form="delform" orqali yuboradi)
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('button.del'); if (!b) return;
    e.preventDefault();
    try { await postForm(b.getAttribute('formaction'), new FormData()); } catch (err) { toast(err.message, true); }
  });

  /* ---------- yozish paneli ---------- */
  if (form) {
    const autosize = () => { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 140) + 'px'; };
    let lastTyping = 0;
    ta.addEventListener('input', () => { autosize(); const n = Date.now(); if (ta.value && n - lastTyping > 2000) { lastTyping = n; XC.send({ type: 'typing' }); } });
    ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
    // Emoji: JavaScript yoqilganda xabar sifatida emas, matnga qo'shiladi
    form.addEventListener('click', (e) => {
      const b = e.target.closest('[data-emoji]'); if (!b) return;
      e.preventDefault();
      const s = ta.selectionStart, en = ta.selectionEnd, v = b.dataset.emoji;
      ta.value = ta.value.slice(0, s) + v + ta.value.slice(en); ta.selectionStart = ta.selectionEnd = s + v.length; ta.focus();
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const sub = e.submitter, fd = new FormData();
      const fileInput = $('file-input'), file = fileInput && fileInput.files[0];
      if (sub && sub.name === 'sticker') fd.set('sticker', sub.value);
      else {
        const text = ta.value.trim();
        if (!text && !file) return;
        fd.set('text', ta.value);
        if (file) fd.set('file', file, file.name);
      }
      try {
        await postForm(form.action, fd);
        if (!(sub && sub.name === 'sticker')) { ta.value = ''; autosize(); }
        if (fileInput) fileInput.value = '';
        form.querySelectorAll('details[open]').forEach((d) => d.removeAttribute('open'));
        ta.focus();
      } catch (err) { toast(err.message, true); }
    });
  }

  /* ---------- onlayn ro'yxat va "yozmoqda" ---------- */
  function renderOnline() {
    const wrap = $('online-list'); wrap.replaceChildren();
    $('online-title').textContent = 'ONLAYN · ' + online.length;
    if (!online.length) { wrap.appendChild(el('div', { class: 'empty', text: 'Hozircha hech kim onlayn emas.' })); return; }
    for (const u of online) {
      const self = u.sid === ME.sid;
      const row = el('div', { class: 'online-item' }, el('div', { class: 'avatar sm', text: initials(u.name) }),
        el('span', { class: 'nm' }, u.name, self ? el('span', { class: 'you', text: ' (siz)' }) : null, u.muted ? el('span', { class: 'you', text: ' · ovozsiz' }) : null));
      if (!self) {
        const mk = (video) => el('button', { class: 'icon-btn accent', type: 'button', attrs: { 'aria-label': u.name + (video ? " ga video qo'ng'iroq" : " ga audio qo'ng'iroq"), title: video ? "Video qo'ng'iroq" : "Audio qo'ng'iroq" },
          on: { click: () => XC.startCall && XC.startCall(u.sid, u.name, video) } }, ico(video ? 'video' : 'phone', 'sm'));
        row.append(mk(false), mk(true));
      }
      wrap.appendChild(row);
    }
  }
  const headCall = (video) => {
    const others = online.filter((u) => u.sid !== ME.sid);
    if (others.length === 1) return XC.startCall && XC.startCall(others[0].sid, others[0].name, video);
    const mt = $('menu-toggle'); if (mt) mt.checked = true;
    toast(others.length ? "Qo'ng'iroq uchun onlayn ro'yxatdan foydalanuvchini tanlang" : 'Hozircha hech kim onlayn emas');
  };
  $('head-audio').addEventListener('click', () => headCall(false));
  $('head-video').addEventListener('click', () => headCall(true));
  const renderTyping = () => {
    const names = [...typers.values()].map((t) => t.name);
    $('typing').textContent = names.length ? (names.length > 2 ? 'Bir nechta kishi yozmoqda...' : names.join(', ') + ' yozmoqda...') : '';
  };
  const applyMuted = (muted, reason) => {
    const b = $('muted-banner'); if (!b) return;
    b.hidden = !muted; b.textContent = muted ? 'Siz ovozsiz qilingansiz' + (reason ? ': ' + reason : '') + '. Xabar yoza olmaysiz.' : '';
    if (form) form.hidden = muted;
  };

  /* ---------- WebSocket (uzilsa avtomatik qayta ulanadi) ---------- */
  function connect() {
    ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/chat/');
    ws.addEventListener('open', async () => {
      retry = 0;
      if (wasOpen) { // uzilish paytida kelgan xabarlarni olish
        try { const r = await (await fetch('/history/?after=' + lastId(), { credentials: 'same-origin', headers: { Accept: 'application/json' } })).json(); if (r.ok) addMessages(r.html); } catch (e) { /* keyingi safar */ }
      }
      wasOpen = true;
    });
    ws.addEventListener('message', (ev) => {
      let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
      switch (d.type) {
        case 'message.new': addMessages(d.html); break;
        case 'message.updated': updateMessage(d.id, d.html); break;
        case 'presence': online = d.list; renderOnline(); break;
        case 'typing': {
          const old = typers.get(d.sid); if (old) clearTimeout(old.timer);
          typers.set(d.sid, { name: d.name, timer: setTimeout(() => { typers.delete(d.sid); renderTyping(); }, 3000) }); renderTyping(); break;
        }
        case 'muted': applyMuted(d.muted, d.reason); toast(d.muted ? 'Siz ovozsiz qilindingiz' : 'Ovozsizlik bekor qilindi'); break;
        case 'kicked': kicked = true; toast(d.reason || 'Siz chatdan chiqarildingiz', true); setTimeout(() => location.assign('/login/'), 1500); break;
        case 'rate_limited': toast('Juda tez yozyapsiz. Biroz kuting', true); break;
        default: if (d.type && d.type.startsWith('call:') && XC.handlers[d.type]) XC.handlers[d.type](d);
      }
    });
    ws.addEventListener('close', (ev) => {
      if (kicked) return;
      if (ev.code === 4401 || ev.code === 4403) return location.assign('/login/');
      setTimeout(connect, Math.min(1000 * 2 ** retry++, 8000));
    });
  }
  connect();
})();
