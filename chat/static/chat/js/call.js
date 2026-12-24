'use strict';
/* WebRTC 1-ga-1 audio/video qo'ng'iroq. Signalizatsiya: Django Channels WebSocket (chat.js orqali).
 * Ishonchlilik: STUN + TURN (vaqtinchalik login serverdan olinadi), ICE nomzodlari navbati, ICE restart,
 * ulanish turi ko'rsatiladi, 15 soniyada ulanmasa sababi tushuntiriladi. */
(function () {
  if (!window.XC) return;
  const { el, ico, toast, initials } = window.XC;
  let cs = null;       // joriy qo'ng'iroq
  let incoming = null; // kiruvchi chaqiruv oynasi
  const send = (o) => window.XC.send(o);
  const signal = (to, data) => send({ type: 'call:signal', to, data });
  window.XC.inCall = () => !!cs || !!incoming;

  async function getMedia(video) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      toast("Kamera va mikrofon faqat HTTPS yoki localhost'da ishlaydi", true); return null;
    }
    try { return await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: video ? { width: { ideal: 1280 }, height: { ideal: 720 } } : false }); }
    catch (e) { toast('Ruxsat berilmadi yoki qurilma topilmadi', true); return null; }
  }

  window.XC.startCall = async (peer, name, video) => {
    if (cs || incoming) return toast("Siz allaqachon qo'ng'iroqdasiz");
    const stream = await getMedia(video);
    if (!stream) return;
    cs = { peer, name, video, role: 'caller', local: stream, pending: [], pc: null, screen: null, restarts: 0 };
    buildUi();
    send({ type: 'call:invite', to: peer, video });
  };

  function showIncoming(from, name, video) {
    if (cs || incoming) return;
    const box = el('div', { class: 'card incoming', attrs: { role: 'alertdialog', 'aria-label': "Kiruvchi qo'ng'iroq" } },
      el('div', { class: 'avatar', text: initials(name) }),
      el('div', { class: 'grow' }, el('b', { text: name }), el('div', { class: 'mono', text: video ? "VIDEO QO'NG'IROQ" : "AUDIO QO'NG'IROQ" })),
      el('button', { class: 'round hang', type: 'button', attrs: { 'aria-label': 'Rad etish' }, on: { click: () => { send({ type: 'call:reject', to: from }); hideIncoming(); } } }, ico('phone')),
      el('button', { class: 'round on', type: 'button', attrs: { 'aria-label': 'Qabul qilish' }, on: { click: () => accept(from, name, video) } }, ico('phone')));
    incoming = { from, box };
    document.body.appendChild(box);
  }
  const hideIncoming = () => { if (incoming) { incoming.box.remove(); incoming = null; } };

  async function accept(from, name, video) {
    hideIncoming();
    const stream = await getMedia(video);
    if (!stream) return send({ type: 'call:reject', to: from });
    cs = { peer: from, name, video, role: 'callee', local: stream, pending: [], pc: null, screen: null, restarts: 0 };
    buildUi(); setStatus('Ulanmoqda...');
    await createPc(false);
    send({ type: 'call:accept', to: from });
  }

  async function createPc(makeOffer) {
    let cfg = { iceServers: [{ urls: 'stun:stun.l.google.com:19302' }], hasTurn: false };
    try { cfg = await (await fetch('/api/ice/', { credentials: 'same-origin' })).json(); } catch (e) { /* STUN bilan davom etamiz */ }
    if (!cs) return;
    cs.hasTurn = cfg.hasTurn;
    const pc = new RTCPeerConnection({ iceServers: cfg.iceServers });
    cs.pc = pc;
    cs.local.getTracks().forEach((t) => pc.addTrack(t, cs.local));
    pc.onicecandidate = (e) => { if (e.candidate && cs) signal(cs.peer, { candidate: e.candidate.toJSON() }); };
    pc.ontrack = (e) => {
      if (cs.ui.remote.srcObject !== e.streams[0]) { cs.ui.remote.srcObject = e.streams[0]; cs.ui.remote.play().catch(() => {}); }
      if (cs.video) cs.ui.info.hidden = true;
    };
    // 15 soniyada ulanmasa sababini tushuntirish
    cs.slow = setTimeout(() => {
      if (cs && cs.pc === pc && pc.connectionState !== 'connected') {
        toast(cs.hasTurn ? "Ulanish uzoq davom etyapti. Tarmoq cheklovlari bo'lishi mumkin" : "Ulanib bo'lmayapti: serverda TURN sozlanmagan. Admin README dagi TURN bo'limini bajarishi kerak", true);
      }
    }, 15000);
    pc.onconnectionstatechange = async () => {
      if (!cs || cs.pc !== pc) return;
      const st = pc.connectionState;
      if (st === 'connected') {
        clearTimeout(cs.slow); clearTimeout(cs.dc); clearTimeout(cs.wait);
        let how = '';
        try {
          const stats = await pc.getStats(); let pair = null;
          stats.forEach((r) => { if (r.type === 'transport' && r.selectedCandidatePairId) pair = stats.get(r.selectedCandidatePairId); });
          const l = pair && stats.get(pair.localCandidateId), r2 = pair && stats.get(pair.remoteCandidateId);
          if (l && r2) how = (l.candidateType === 'relay' || r2.candidateType === 'relay') ? ' · TURN orqali' : " · to'g'ridan-to'g'ri";
        } catch (e) { /* statistika ixtiyoriy */ }
        setStatus('Ulandi' + how);
      } else if (st === 'disconnected') {
        setStatus('Aloqa susaydi...');
        clearTimeout(cs.dc);
        cs.dc = setTimeout(() => { if (cs && cs.pc === pc && pc.connectionState !== 'connected') restartIce(); }, 4000);
      } else if (st === 'failed') restartIce();
    };
    if (makeOffer) await sendOffer(false);
  }

  async function sendOffer(iceRestart) {
    const pc = cs.pc;
    const offer = await pc.createOffer(iceRestart ? { iceRestart: true } : undefined);
    await pc.setLocalDescription(offer);
    signal(cs.peer, { description: { type: offer.type, sdp: offer.sdp } });
  }

  // Aloqa uzilsa: chaqiruvchi ICE'ni qayta ishga tushiradi (2 marta), chaqirilgan tomon kutadi
  async function restartIce() {
    if (!cs) return;
    if (cs.role !== 'caller') {
      clearTimeout(cs.wait);
      cs.wait = setTimeout(() => { if (cs && cs.pc && cs.pc.connectionState !== 'connected') fail(); }, 15000);
      return;
    }
    if (cs.restarts >= 2) return fail();
    cs.restarts++; setStatus('Qayta ulanmoqda...');
    try { await sendOffer(true); } catch (e) { fail(); }
  }
  function fail() { toast(cs && cs.hasTurn ? "Ulanib bo'lmadi" : "Ulanib bo'lmadi: serverda TURN sozlanmagan", true); endCall(true); }

  async function onSignal(from, data) {
    if (!cs || cs.peer !== from || !cs.pc) return;
    const pc = cs.pc;
    try {
      if (data.description) {
        await pc.setRemoteDescription(data.description);
        for (const c of cs.pending.splice(0)) await pc.addIceCandidate(c).catch(() => {});
        if (data.description.type === 'offer') {
          const ans = await pc.createAnswer();
          await pc.setLocalDescription(ans);
          signal(from, { description: { type: ans.type, sdp: ans.sdp } });
        }
      } else if (data.candidate) {
        if (pc.remoteDescription) await pc.addIceCandidate(data.candidate).catch(() => {});
        else cs.pending.push(data.candidate);  // remoteDescription'dan oldin kelganlar navbatda
      }
    } catch (e) { toast("Qo'ng'iroqda xatolik", true); endCall(true); }
  }

  /* ---------- Qo'ng'iroq oynasi ---------- */
  function buildUi() {
    const remote = el('video', { class: 'remote', autoplay: true, playsInline: true });
    const local = el('video', { class: 'local', autoplay: true, playsInline: true });
    local.muted = true; local.srcObject = cs.local; local.hidden = !cs.video;
    const status = el('span', { class: 'mono', text: '' });
    status.style.color = '#cbd5e1';
    const info = el('div', { class: 'call-info' }, el('div', { class: 'avatar', text: initials(cs.name) }), el('b', { text: cs.name }), status);
    const track = (kind, btn, on, off) => {
      const t = cs.local.getTracks().find((x) => x.kind === kind); if (!t) return;
      t.enabled = !t.enabled; btn.classList.toggle('off', !t.enabled);
      btn.replaceChildren(ico(t.enabled ? on : off));
    };
    const mic = el('button', { class: 'round', type: 'button', attrs: { 'aria-label': "Mikrofonni o'chirish/yoqish", title: 'Mikrofon' }, on: { click: () => track('audio', mic, 'mic', 'mic-off') } }, ico('mic'));
    const bar = el('div', { class: 'call-bar' }, mic);
    if (cs.video) {
      const cam = el('button', { class: 'round', type: 'button', attrs: { 'aria-label': "Kamerani yashirish/ko'rsatish", title: 'Kamera' }, on: { click: () => track('video', cam, 'video', 'video-off') } }, ico('video'));
      const scr = el('button', { class: 'round', type: 'button', attrs: { 'aria-label': 'Ekranni uzatish', title: 'Ekranni uzatish' }, on: { click: () => toggleScreen(scr) } }, ico('monitor'));
      bar.append(cam, scr);
    }
    bar.append(el('button', { class: 'round hang', type: 'button', attrs: { 'aria-label': 'Tugatish', title: 'Tugatish' }, on: { click: () => endCall(true) } }, ico('phone')));
    const overlay = el('div', { class: 'call', attrs: { role: 'dialog', 'aria-label': "Qo'ng'iroq" } }, el('div', { class: 'call-stage' }, remote, local, info), bar);
    document.body.appendChild(overlay);
    cs.ui = { overlay, remote, local, status, info };
  }
  const setStatus = (t) => { if (cs && cs.ui) cs.ui.status.textContent = t; };

  // Ekran uzatish: video sender'dagi trek replaceTrack bilan almashtiriladi (qayta kelishuvsiz)
  async function toggleScreen(btn) {
    const sender = cs.pc && cs.pc.getSenders().find((s) => s.track && s.track.kind === 'video');
    if (!sender) return;
    if (cs.screen) return stopScreen(btn, sender);
    if (!navigator.mediaDevices.getDisplayMedia) return toast("Brauzer ekran uzatishni qo'llamaydi", true);
    let stream;
    try { stream = await navigator.mediaDevices.getDisplayMedia({ video: true }); } catch (e) { return; }
    cs.camTrack = sender.track; cs.screen = stream;
    const t = stream.getVideoTracks()[0];
    await sender.replaceTrack(t);
    cs.ui.local.srcObject = stream; btn.classList.add('on');
    t.onended = () => { if (cs && cs.screen) stopScreen(btn, cs.pc.getSenders().find((s) => s.track && s.track === t)); };
  }
  async function stopScreen(btn, sender) {
    cs.screen.getTracks().forEach((t) => t.stop()); cs.screen = null;
    if (sender && cs.camTrack) await sender.replaceTrack(cs.camTrack);
    cs.ui.local.srcObject = cs.local; btn.classList.remove('on');
  }

  function endCall(notify) {
    if (!cs) return;
    if (notify) send({ type: 'call:end', to: cs.peer });
    [cs.slow, cs.dc, cs.wait].forEach(clearTimeout);
    if (cs.screen) cs.screen.getTracks().forEach((t) => t.stop());
    cs.local.getTracks().forEach((t) => t.stop());
    if (cs.pc) { cs.pc.onconnectionstatechange = null; cs.pc.close(); }
    if (cs.ui) cs.ui.overlay.remove();
    cs = null;
  }

  /* ---------- WebSocket hodisalari ---------- */
  const H = window.XC.handlers;
  H['call:incoming'] = (d) => showIncoming(d.from, d.name, d.video);
  H['call:ringing'] = () => setStatus('Jiringlayapti...');
  H['call:accepted'] = async (d) => { if (cs && cs.peer === d.from) { setStatus('Ulanmoqda...'); await createPc(true); } };
  H['call:rejected'] = () => { toast("Qo'ng'iroq rad etildi"); endCall(false); };
  H['call:busy'] = () => { toast('Foydalanuvchi band'); endCall(false); };
  H['call:unavailable'] = () => { toast('Foydalanuvchi onlayn emas'); endCall(false); };
  H['call:ended'] = (d) => {
    if (incoming && incoming.from === d.from) hideIncoming();
    if (cs && cs.peer === d.from) { toast("Qo'ng'iroq tugadi"); endCall(false); }
  };
  H['call:signal'] = (d) => onSignal(d.from, d.data);
})();
