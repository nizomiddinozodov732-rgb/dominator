# Xabar (Django) — parol bilan kiriladigan xavfsiz umumiy chat

Django + HTML + WebRTC. JavaScript faqat brauzer API talab qilgan joyda: real vaqtli chat (WebSocket), ovozli xabar (MediaRecorder), audio/video qo'ng'iroq va ekran uzatish (WebRTC). Kirish, admin panel, tema, fayl yuborish, stiker, xabar o'chirish JavaScriptsiz, oddiy Django formalari bilan ishlaydi. JavaScript o'chiq bo'lsa ham chat ishlaydi (faqat jonli yangilanish va qo'ng'iroq bo'lmaydi).

**Talab:** Python 3.12+ (`python --version`).

## Ishga tushirish (Windows PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(60))"
notepad .env
```
`notepad .env` ichida: `DJANGO_SECRET_KEY=` ga yuqoridagi chiqqan matnni (50+ belgi), `ADMIN_PASSWORD=` ga kamida 12 belgili admin parolini yozing, `DEBUG=True` qoldiring (mahalliy sinov) va saqlang. `KEY=qiymat` qatorlari terminalga emas, **.env fayl ichiga** yoziladi. `DJANGO_SECRET_KEY` ni keyin o'zgartirmang: parol qidiruv kaliti shundan olinadi, o'zgarsa hamma parollar yaroqsiz bo'ladi.
```powershell
python manage.py migrate
python manage.py runserver
```
Brauzerda http://localhost:8000. (Birinchi `migrate` admin parolini `ADMIN_PASSWORD` dan yaratadi.)

## Kirish qoidasi
- **Admin** faqat parol bilan kiradi (ism ixtiyoriy, bo'sh bo'lsa "Admin") va boshqaruv paneliga o'tadi.
- **Oddiy foydalanuvchi** ism (2–32 belgi) + parol bilan kiradi. Ism bo'sh bo'lsa sessiya yaratilmaydi.
- Parol rolni belgilaydi, parollar takrorlanmaydi. Oddiy parol ≥ 8, admin paroli ≥ 12 belgi.
- Panelda "Rol parollari" bo'limidan admin parolini almashtirish va barcha oddiy foydalanuvchilar uchun bitta umumiy parol belgilash mumkin. "Parollar" bo'limidan esa har bir odamga alohida parol ham berish mumkin.

## Boshqa qurilmadan Wi-Fi orqali sinash
`.env` da `ALLOWED_HOSTS=localhost,127.0.0.1,192.168.1.17` (o'z IP'ingiz, `ipconfig`), so'ng:
```powershell
python manage.py runserver 0.0.0.0:8000
```
`netsh advfirewall firewall add rule name="Xabar" dir=in action=allow protocol=TCP localport=8000` (administrator PowerShell). Telefonda `http://192.168.1.17:8000`. **Kamera, mikrofon va ekran uzatish faqat `localhost` yoki HTTPS'da ishlaydi**; HTTP'dagi IP manzilda matn, fayl va stikerlar ishlaydi, qo'ng'iroq va ovoz yozish ishlamaydi. HTTPS uchun hostingga joylang yoki `cloudflared tunnel --url http://localhost:8000` ishlating (`TRUST_PROXY=1` va `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` ga tunnel domenini qo'shing).

## Qo'ng'iroq ishonchliligi: TURN
STUN faqat to'g'ridan-to'g'ri ulanish mumkin bo'lganda yetadi. Turli tarmoqlar (telefon + Wi-Fi) orasida **TURN server kerak**. Django vaqtinchalik TURN login/parolni (1 soat) o'zi yaratadi:
1. VPS'da coturn: `/etc/turnserver.conf`
```
listening-port=3478
realm=chat.domen.uz
fingerprint
use-auth-secret
static-auth-secret=KUCHLI_SIR
no-multicast-peers
min-port=49152
max-port=65535
```
`sudo systemctl enable --now coturn`; portlar: 3478 (TCP/UDP) va 49152–65535 (UDP).
2. `.env`: `TURN_URL=turn:chat.domen.uz:3478,turn:chat.domen.uz:3478?transport=tcp`, `TURN_SECRET=KUCHLI_SIR`.
(Boshqa TURN provayder uchun `TURN_URL`, `TURN_USER`, `TURN_PASS`.) Qo'ng'iroq oynasida "Ulandi · TURN orqali" chiqsa, TURN ishlayapti. Render/Railway'da UDP portlar yo'q, shuning uchun TURN alohida VPS yoki provayderda bo'lishi kerak.

## Production (HTTPS) — VPS
```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env && nano .env      # DEBUG=False, TRUST_PROXY=1, ALLOWED_HOSTS=chat.domen.uz, CSRF_TRUSTED_ORIGINS=https://chat.domen.uz, DATA_DIR=/var/lib/xabar
python manage.py migrate
daphne -b 127.0.0.1 -p 8000 config.asgi:application
```
Nginx (WebSocket `Upgrade` majburiy) + `certbot --nginx -d chat.domen.uz`:
```nginx
server {
  server_name chat.domen.uz;
  client_max_body_size 55m;
  location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 3600s;
  }
}
```
Daphne'ni systemd yoki pm2 bilan doimiy ishlating. **Faqat BITTA jarayon** ishga tushiring (onlayn ro'yxat va qo'ng'iroq holati xotirada saqlanadi).

## Render / Railway
Build: `pip install -r requirements.txt` · Start: `python manage.py migrate && daphne -b 0.0.0.0 -p $PORT config.asgi:application`. Environment: `DEBUG=False`, `DJANGO_SECRET_KEY`, `ADMIN_PASSWORD`, `DATA_DIR=/data`, `TURN_*`. (Render'ning o'z domeni va proksi sozlamalari `RENDER_EXTERNAL_HOSTNAME` orqali avtomatik taniladi; o'z domeningizni ulasangiz `ALLOWED_HOSTS` va `CSRF_TRUSTED_ORIGINS` ga qo'shing.) Repo'da `.env` fayli bo'lmasin. **Doimiy disk (Disk/Volume) ni `/data` ga ulang**, aks holda har deploy'dan keyin baza va fayllar yo'qoladi.

## Xavfsizlik qisqacha
Qattiq CSP (faqat 'self', inline script/style yo'q), CSRF (token + Origin == Host), HttpOnly + SameSite=Strict sessiya cookie, PBKDF2 + HMAC qidiruv kaliti, login rate limit (15 daqiqada 10), WebSocket'da Origin va sessiya tekshiruvi hamda hodisalar tezlik chegarasi (10 soniyada 30), foydalanuvchi matni avtomatik escape, istalgan turdagi fayl yuklash mumkin lekin: tasodifiy nom, ma'lum turlar ichki baytlari bilan tekshiriladi, noma'lum turlar `.bin` bo'lib saqlanadi, fayllar faqat kirganlarga va attachment + nosniff + sandbox bilan beriladi. Audit jurnali faqat o'qiladi.

## Testlar
`python manage.py test chat` (36 ta: kirish, rollar, admin CRUD, fayllar, xavfsizlik, WebSocket, qo'ng'iroq signalizatsiyasi).

## Hali kiritilmagan
Guruhli qo'ng'iroq, admin uchun TOTP 2FA, ClamAV fayl skaneri, xabarga javob berish.
