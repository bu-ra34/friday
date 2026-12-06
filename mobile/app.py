"""FRIDAY mobil giriş noktası (Termux): yazılı konsol + PC'nin web arayüzü (ui.py ve ui/index.html, değiştirilmeden).

  python app.py               konsol + arayüz (adres ekrana yazılır, telefonun tarayıcısında açılır)
  python app.py --arayuzsuz   sadece konsol
  python app.py --ses         cevapları sesli oku (phone.speak); "sessiz ol" / "sesli konuş" ile değişir
  python app.py --aktar YOL   PC'nin memory.db'sindeki bilgileri (salt okunur) telefon hafızasına aktar
Konsolda boş Enter = bir kez dinle (phone.listen varsa), "çık" = kapat.
"""
import queue
import re
import sys
import threading
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent):  # ui.py deploy'da yanımızda, PC'de bir üst klasörde
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import core  # noqa: E402

try:
    import phone  # noqa: E402  araçlarını core.tool ile kaydeder
except Exception as e:  # PC'de ya da Termux:API eksikken telefon araçları olmadan da çalışır
    phone = None
    print(f"(Telefon katmanı yüklenemedi: {e})")
try:
    import bridge  # noqa: E402  pc_do aracı; PC köprüsü bridge_secret.txt varsa açılır
except Exception as e:
    bridge = None
    print(f"(PC köprüsü yüklenemedi: {e})")

LISTEN = getattr(phone, "listen", None)
SPEAK = getattr(phone, "speak", None)
STOP_SPEAK = getattr(phone, "stop_speaking", None)
WAIT_SPEAK = getattr(phone, "wait_speaking", None)

VOICE_OFF = re.compile(r"ses\s*çıkarma|sessiz ol|\bsus\b|sesli (konuşma|cevap verme|okuma)|"
                       r"yaz(ı|arak|ıyla)\s*(cevap|konuş)", re.I)
VOICE_ON = re.compile(r"sesli (konuş(?!ma)|cevap ver(?!me)|oku(?!ma))|konuşabilirsin|tekrar konuş(?!ma)", re.I)
BYE = ("çık", "exit", "kapat", "görüşürüz")


class App:
    """Konuşma geçmişi, ses ayarı ve arayüz kuyruğu. Konsol ve arayüz turları aynı kilitle sırayla işlenir."""

    def __init__(self, voice=False, use_ui=True):
        self.messages, self.voice, self.ui = [], voice and SPEAK is not None, None
        self.lock = threading.Lock()
        self.inbox = queue.Queue()  # arayüzden gelenler: ("text", metin) / ("mic", None)
        if use_ui:
            self.start_ui()

    def emit(self, event):
        if self.ui is not None:
            self.ui.emit(event)

    # --- arayüz ---------------------------------------------------------------------------------------------
    def start_ui(self):
        try:
            import ui
            link = ui.start()
        except Exception as e:  # ui.py yok ya da port dolu: konsolla devam
            print(f"(Arayüz açılamadı: {e})")
            return
        self.ui = ui
        ui.handlers.update(send=self.ui_send, mic=self.ui_mic, stop=self.ui_stop)
        threading.Thread(target=self.ui_loop, name="friday-ui-turns", daemon=True).start()
        print(f"Arayüz: {link}")

    def ui_send(self, text):
        self.inbox.put(("text", text))  # None = kabul edildi (ui.py sözleşmesi)

    def ui_mic(self):
        if LISTEN is None:
            return "Bu cihazda mikrofon yok (telefon katmanı yüklenmedi)."
        self.inbox.put(("mic", None))

    def ui_stop(self):
        core.CANCEL.set()
        if STOP_SPEAK:
            STOP_SPEAK()
        self.emit({"type": "state", "state": "spoken"})

    def ui_loop(self):
        while True:
            kind, text = self.inbox.get()
            try:
                if kind == "mic":
                    self.listen_turn()
                else:
                    print(f"Sen (arayüz): {text}")
                    self.turn(text)
            except Exception as e:  # bir arayüz turunun hatası iş parçacığını düşürmesin
                traceback.print_exc()
                self.emit({"type": "notice", "text": f"Hata: {e}"[:200]})
                self.emit({"type": "state", "state": "idle"})

    # --- turlar ---------------------------------------------------------------------------------------------
    def listen_turn(self):
        """Bir kez dinler (konuşuyorsa önce susar), duyduğunu sesli mesaj olarak işler."""
        if LISTEN is None:
            print("(Mikrofon yok.)")
            return
        if STOP_SPEAK:
            STOP_SPEAK()
        self.emit({"type": "state", "state": "listening"})
        print("  (dinliyorum...)", flush=True)
        try:
            text = LISTEN()
        finally:
            self.emit({"type": "state", "state": "idle"})
        if not text:
            print("  (bir şey duyamadım)")
            self.emit({"type": "notice", "text": "Bir şey duyamadım."})
            return
        print(f"Sen (sesli): {text}")
        self.turn(text, "voice")

    def turn(self, text, source="text"):
        """Bir mesaj: ses aç/kapa ve vedalaşma burada, gerisi core.respond. Dönüş: "bye" ya da None."""
        with self.lock:
            low = text.lower().strip(" .!")
            if low in BYE:
                self.messages.clear()
                core.STATE.update(sections=[], text="")
                core.say("Görüşürüz Efendim.", self.emit, text, source)
                return "bye"
            if len(text.split()) <= 6 and (VOICE_OFF.search(text) or VOICE_ON.search(text)):
                on = bool(VOICE_ON.search(text))
                if on and SPEAK is None:
                    reply = "Efendim, bu cihazda ses çıkışı yok."
                else:
                    self.voice = on
                    reply = "Tamam Efendim, sesli konuşuyorum." if on else "Tamam Efendim, sessize geçtim."
                core.say(reply, self.emit, text, source)
                self.speak(reply)
                return None
            reply = core.respond(text, self.messages, self.emit, source)
            self.speak(reply)
            return None

    def speak(self, text):
        if not (self.voice and SPEAK and text):
            return
        self.emit({"type": "state", "state": "speaking"})
        SPEAK(text)

        def done():  # speak hemen döner; konuşma bitince arayüz "konuşuyor" durumundan çıksın
            if WAIT_SPEAK:
                WAIT_SPEAK()
            self.emit({"type": "state", "state": "spoken"})
        threading.Thread(target=done, daemon=True).start()

    def repl(self):
        while True:
            try:
                text = input("Sen: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if not text:
                if LISTEN is not None:
                    self.listen_turn()
                continue
            if text.lower().strip(" .!") in BYE:
                return
            try:
                self.turn(text)
            except Exception as e:
                traceback.print_exc()
                print(f"(Hata: {e})")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows konsolunda Türkçe harfler
        except (AttributeError, ValueError):
            pass
    core.open_db()
    if "--aktar" in argv:
        i = argv.index("--aktar")
        if i + 1 >= len(argv):
            print("Kullanım: python app.py --aktar <memory.db yolu>")
            return 2
        print(f"{core.import_facts(argv[i + 1])} yeni bilgi aktarıldı.")
        return 0
    if bridge and bridge.start():
        print("PC köprüsü açık (LAN :%d)." % bridge.proto.PHONE_PORT)
    print(f"FRIDAY mobil. Beyin: {core.BRAIN} | hafıza: {core.DB_PATH} ({len(core.facts(10 ** 6, 10 ** 9))} bilgi) | "
          f"araçlar: {len(core.TOOLS)}")
    if core.brain_up():
        print("Beyin hazır. Kurallar ve bilgiler arka planda okunuyor (~1-2 dk); bu arada yazılan ilk mesaj bekler.")
        threading.Thread(target=lambda: core.prime() and print("\n(hazırlık bitti, cevaplar artık daha hızlı)\n"),
                         daemon=True).start()
    else:
        print("UYARI: Beyin kapalı. Başlatmak için başka bir Termux oturumunda: sh brain.sh")
    app = App(voice="--ses" in argv, use_ui="--arayuzsuz" not in argv)
    print('Yazın ("çık" = kapat' + (", boş Enter = sesli komut" if LISTEN else "") + ").\n")
    app.repl()
    if app.ui is not None:
        app.ui.stop()
    print("Görüşürüz Efendim.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
