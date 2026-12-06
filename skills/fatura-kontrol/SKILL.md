---
name: Fatura Kontrol ve Taslak
description: Fatura taslağı açmadan önce cari, VKN/TCKN ve KDV kalemlerini doğrular.
triggers: fatura, vkn, tckn, kdv, irsaliye, taslak fatura
workspace: muhasebe
---

# Fatura Kontrol Prosedürü

1. Önce `rag_search` ile ilgili cari/müşteri veya fiyat listesi kaydını ara.
2. VKN'nin 10 hane veya TCKN'nin 11 hane sayısal değer olduğunu doğrula; eksikse kullanıcıdan iste, uydurma.
3. Birim fiyat, miktar ve KDV oranını kendin çarpıp toplama; her zaman `draft_invoice` aracını çağır.
4. Taslak oluştuktan sonra kullanıcıya özeti sun; kullanıcı açıkça onaylamadan `approve_invoice` çalıştırma.
