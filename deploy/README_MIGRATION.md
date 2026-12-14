# Railwayʼdan Doimiy Linux VPS Serverga Köçiş Qöllanmasi

Uşbu qöllanma `telegram-assistant-bot` loyihasini Railwayʼdan Oracle Cloud Always Free (yoki boşqa Ubuntu/Linux VPS) serveriga maʼlumotlarni yöqotmasdan va dublikat post çiqarmasdan köçiriş ketma-ketligini körsatadi.

## 1. Railwayʼdan joriy SQLite bazani eksport qiliş
1. Telegramʼda bot bilan şaxsiy çatda `/export_db` buyruğini yuboring.
2. Yuborilgan `.db` faylini kompyuteringizga saqlang (`content_queue`, `scheduled_special_posts`, `weekly_digests`, `channel_polls`, `repo_spotlights` jadvallari bir faylga töliq yoziladi).
3. Captionʼdagi sonlarni (`#19+` navbat, `23:00` sanalar, dayjest, poll, repo) yozib qöying — tiklangandan söng soliştiriş uçun kerak böladi.

## 2. Yangi Linux VPS serverni tayyorlaş
Serverga SSH orqali kiring:

```bash
sudo mkdir -p /opt/telegram-assistant-bot
sudo chown -R "$USER:$USER" /opt/telegram-assistant-bot
git clone https://github.com/jumanazarov-coder/telegram-assistant-bot.git /opt/telegram-assistant-bot
cd /opt/telegram-assistant-bot
sudo bash deploy/vps_setup.sh
```

> Eslatma: Debian yoki boşqa foydalanuvçi nomi işlatsangiz, `deploy/telegram-assistant-bot.service` içidagi `User=` va `Group=` qatorlarini moslaştiring (Oracle Cloud Ubuntuʼda standart `ubuntu`).

## 3. `.env` faylini xavfsiz töldiriş
1. `/opt/telegram-assistant-bot/.env` faylini oçib, Railway Variablesʼdagi real qiymatlarni kiriting (heç qaçon token yoki API kalitni GitHubʼga yuklamang!):
   - `TELEGRAM_BOT_TOKEN`
   - `OWNER_ID`
   - `GEMINI_API_KEY`
   - `GEMINI_MODEL`
   - `AUTO_SEND`
   - `CHANNEL_ID`
   - `DATA_DIR=/opt/telegram-assistant-bot/data`
   - `DB_PATH=/opt/telegram-assistant-bot/data/content_queue.db`
2. Ruxsatni tekşiring:

```bash
chmod 600 /opt/telegram-assistant-bot/.env
```

## 4. `.db` bazani VPSʼga köçiriş
Mahalliy kompyuterdan `scp` orqali eksport qilingan faylni yangi serverga yuboring:

```bash
scp backup_content_queue_YYYY-MM-DD_HH-MM.db ubuntu@<VPS_IP>:/opt/telegram-assistant-bot/data/content_queue.db
```

Serverda egasini va ruxsatini tekşiring:

```bash
sudo chown ubuntu:ubuntu /opt/telegram-assistant-bot/data/content_queue.db
sudo chmod 600 /opt/telegram-assistant-bot/data/content_queue.db
sqlite3 /opt/telegram-assistant-bot/data/content_queue.db "PRAGMA integrity_check;"
```

*(Muqobil usul: bot VPSʼda yongandan keyin `.db` faylni Telegramʼda `/import_db` izohi bilan yuborib ham tiklaş mumkin.)*

## 5. Dublikat post çiqmasligi uçun AVVAL Railwayʼni töxtating
- Railway paneliga kiring va `telegram-assistant-bot` servisini **Pause / Stop** (yoki `Replica = 0`) qiling.
- Bir vaqtning özida Railway va VPS ikkalasi ham işlasa, Telegram polling ziddiyati (`Conflict`) hamda dublikat kanal postlari yuzaga keladi!

## 6. `systemd` servisni 24/7 işga tuşiriş
```bash
sudo systemctl enable --now telegram-assistant-bot.service
sudo systemctl status telegram-assistant-bot.service
sudo journalctl -u telegram-assistant-bot.service -f
```

## 7. Köçişdan söng tekşiriş
Telegramʼda botga şu buyruqlarni yuboring:
- `/channel` — barça 6 ta jadval holati (`20:00`, `23:00`, Juma `19:00`, Çor/Şan `19:00`, Yakşanba `21:00`) va progressini köring.
- `/queue` — `20:00` navbati `#19` (yoki oxirgi töxtagan kun) dan davom etayotganini tasdiqlang.
- `/poll_results` — Şanba sörovnomasi saqlanganini tekşiring.

## 8. Keyingi yangilanişlar
```bash
cd /opt/telegram-assistant-bot
git pull origin main
sudo systemctl restart telegram-assistant-bot.service
```
