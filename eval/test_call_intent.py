"""Arama niyetleri modele bırakılmadan yönlenir; ekrandan arama dokunuşu engellenir."""
import pytest

import bridge


@pytest.fixture
def calls(monkeypatch):
    log = []
    monkeypatch.setattr(bridge, "phone_do", lambda a, g="": log.append((a, g)) or "ok")
    monkeypatch.setattr(bridge, "_last_caller", lambda: "Ayşe Teyzem")
    return log


@pytest.mark.parametrize("text", ["Arayanı açsana konuş yerime", "aramaları yanıtla yerime olm",
                                  "aradığında aç", "meşgulüm aramalara sen bak"])
def test_answer_on(calls, text):
    assert bridge.call_intent(text) and calls == [("busy", "on")]


@pytest.mark.parametrize("text", ["aramaları cevaplama artık", "artık ben bakarım"])
def test_answer_off(calls, text):
    assert bridge.call_intent(text) and calls == [("busy", "off")]


def test_call_with_message(calls):
    bridge.call_intent("annemi ara uyuduğumu söyle")
    assert calls == [("call", "annem|uyuduğumu söyle")]


def test_call_back_last_caller(calls):
    bridge.call_intent("geri ara uyuyacağımı söyle")
    assert calls == [("call", "Ayşe Teyzem|uyuyacağımı söyle")]


@pytest.mark.parametrize("text", ["dosyayı ara", "hava durumunu ara söyle", "google'da kediyi ara",
                                  "aramaları kur", "WhatsApp aramaları hazır mı",
                                  "yapılan aramada konuşmama sebebin nedir"])
def test_not_call_intent(calls, text):
    assert bridge.call_intent(text) is None and calls == []


def test_call_tap_blocked(monkeypatch):
    monkeypatch.setitem(bridge.STATE, "screen", 'Uygulama: com.whatsapp\n6. desc="Sesli arama" id=voice_call [tıklanır]\n'
                                                '11. "Ayşe Teyzem" [tıklanır]\n12. "Aramalar" [tıklanır]')
    assert bridge._call_tap_blocked("6")
    assert not any(bridge._call_tap_blocked(x) for x in ("11", "12", "Aramalar"))
    assert bridge.phone_do("tap", "6") == bridge.CALL_TAP_BLOCK


@pytest.mark.parametrize("text", ["açmazsam arayanlara mesaj at", "ben açmayınca mesaj gönder",
                                  "açmadığım aramalara sms at", "cevapsız aramalara mesaj gönder"])
def test_missed_on(calls, text):
    assert bridge.call_intent(text) and calls == [("busy", "missed on")]


@pytest.mark.parametrize("text", ["açmadığım aramalara mesaj atma", "cevapsız aramalara mesaj atmayı bırak"])
def test_missed_off(calls, text):
    assert bridge.call_intent(text) and calls == [("busy", "missed off")]


@pytest.mark.parametrize("text", ["cevapsız aramaları göster", "cevapsız aramaları oku", "kim aradı"])
def test_missed_reads_are_not_switches(calls, text):
    assert bridge.call_intent(text) is None and calls == []
