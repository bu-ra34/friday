---
name: Toplantı Özeti ve Aksiyon
description: Toplantı metnini veya ses dökümünü kararlar, sorumlu kişiler ve aksiyon maddelerine ayırır.
triggers: toplantı, toplanti, tutanak, aksiyon, kararlar, ses dökümü
workspace: genel
---

# Toplantı Özeti ve Aksiyon Çıkarımı

1. Metni üç net başlık altında düzenle: **Kararlar**, **Aksiyon Maddeleri (Sorumlu + Tarih)** ve **Tutarlar / Vergi Kimlikleri**.
2. Somut takip tarihleri varsa kullanıcıya `set_reminder` veya takvim kaydı öner.
3. Toplantı çıktısını daha sonra aranabilmesi için ilgili çalışma alanında `rag_index` ile bilgi bankasına ekle.
