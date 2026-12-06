# FRIDAY mobile (Termux)

## Telefonda bir kez
```
pkg install python llama-cpp termux-api openssh curl
termux-setup-storage        # isteğe bağlı
sshd                        # PC'den kopyalama için (port 8022)
```
Termux:API uygulaması yüklü olmalı. Alarm/uygulama açma için Termux'a **"Diğer uygulamaların üzerinde göster"** izni verin
(Android arka plandan etkinlik başlatmayı engeller). Sesli yazma dili: Google sesli yazma → Türkçe.

## PC'den kopyalama
```
python deploy.py --key C:\yol\anahtar --dry-run      # ne gideceğini gör
python deploy.py --key C:\yol\anahtar                # kodlar + ui
python deploy.py --key C:\yol\anahtar --tokens       # + Spotify/Google tokenları (bilerek)
python deploy.py --key C:\yol\anahtar --facts        # + memory.db'deki bilgiler -> ~/friday/pc_facts.db
```
Varsayılan hedef `192.168.1.184:8022`; `--host`, `--port`, `--user` ya da `FRIDAY_PHONE_*` ortam değişkenleri.

## Beyin (llama-server)
```
cd ~/friday
sh brain.sh            # başlat, "Beyin hazır" bekle
sh brain.sh bench      # istem ve üretim hızı (tok/s) — ayar karşılaştırmak için
sh brain.sh stop
CTX=4096 KV=f16 THREADS=3 sh brain.sh     # ayar denemesi
```
Log: `~/friday/brain.log`. Algılanan büyük çekirdeklere sabitlenir (elle: `MASK=F0 THREADS=4`); mmap açık, KV önbelleği q8_0.

## Telefon araçları
Alarm (birden çok saat), zamanlayıcı, bildirim, pil, fener, ses seviyesi, link/uygulama açma, pano.
SMS, arama, rehber, konum ve fotoğraf çekme bilerek yok.

## Otomatik başlatma (Termux:Boot)
1. Telefona F-Droid üzerinden **Termux:Boot** uygulamasını kurun (Termux ile aynı kaynaktan) ve bir kez açın.
2. Xiaomi/Redmi (HyperOS/MIUI) ayarlarında hem **Termux** hem **Termux:Boot** için *Otomatik başlatma* ve *Pil kısıtlaması yok* izinlerini, Termux için ayrıca *Diğer uygulamaların üzerinde göster* iznini açın.
3. PC'den `python deploy.py --key C:\yol\anahtar --bridge --boot` çalıştırın (`bridge_daemon.py`, `bridge_secret.txt` ve `~/.termux/boot/friday-bridge.sh` kurulur). Telefon yeniden açıldığında köprü arka planda otomatik başlar.
