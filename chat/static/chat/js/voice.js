'use strict';
/* Ovozli xabar (MediaRecorder): brauzerga qarab webm/ogg/m4a. Faqat shu qism JavaScript talab qiladi. */
(function () {
  const $ = (id) => document.getElementById(id);
  const mic = $('mic-btn'), bar = $('rec-bar'), form = $('composer');
  if (!mic || !window.XC) return;
  const { toast, postForm } = window.XC;
  let rec = null;

  const setUi = (on) => { form.querySelector('.composer').hidden = on; bar.hidden = !on; };

  mic.addEventListener('click', async () => {
    if (!navigator.mediaDevices || !window.MediaRecorder) return toast("Ovoz yozish faqat HTTPS yoki localhost'da, yangi brauzerda ishlaydi", true);
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { return toast('Mikrofonga ruxsat berilmadi', true); }
    const types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'];  // Safari: audio/mp4 (m4a)
    const mime = types.find((t) => MediaRecorder.isTypeSupported(t)) || '';
    const mr = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    rec = { mr, stream, chunks: [], cancel: false, started: Date.now(), mime: mr.mimeType || mime };
    mr.ondataavailable = (e) => { if (e.data && e.data.size) rec.chunks.push(e.data); };
    mr.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      clearInterval(rec.timer);
      const r = rec; rec = null; setUi(false);
      if (r.cancel || !r.chunks.length) return;
      const type = (r.mime || 'audio/webm').split(';')[0];
      const ext = type.includes('mp4') || type.includes('aac') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm';
      const fd = new FormData();
      fd.set('file', new File([new Blob(r.chunks, { type })], 'voice.' + ext, { type }));
      try { await postForm('/send/?kind=voice', fd); } catch (e) { toast(e.message, true); }
    };
    mr.start();
    setUi(true);
    const t = $('rec-time');
    rec.timer = setInterval(() => {
      const s = Math.floor((Date.now() - rec.started) / 1000);
      t.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
      if (s >= 300) rec.mr.stop();
    }, 500);
  });
  $('rec-send').addEventListener('click', () => { if (rec) rec.mr.stop(); });
  $('rec-cancel').addEventListener('click', () => { if (rec) { rec.cancel = true; rec.mr.stop(); } });
})();
