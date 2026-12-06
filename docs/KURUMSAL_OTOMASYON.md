# FRIDAY Kurumsal Otomasyon ve MCP Bağlayıcı Rehberi

Bu rehber, şirketlerin FRIDAY'i kendi yerel ortamlarında kurup **sipariş/belge okuma → cari/stok sorgulama → deterministik fatura taslağı → insan onaylı arşivleme** akışını güvenli biçimde çalıştırması içindir.

---

## 1. 5 Dakikada Demo ERP / Cari MCP Kurulumu

Hiçbir harici muhasebe API'sine bağlanmadan tüm otomasyon akışını test etmek için yerleşik demo ERP sunucusunu ([plugins/erp_demo_mcp.py](../plugins/erp_demo_mcp.py)) etkinleştirebilirsiniz:

```powershell
# Paketler zaten kuruluysa:
powershell -ExecutionPolicy Bypass -File setup_friday.ps1 -WithDemoMcp -SkipPip

# Veya sadece örnek yapılandırmayı kopyalayın:
Copy-Item mcp_servers.example.json mcp_servers.json
```

Etkinleştiğinde Komut Merkezi → **Otomasyon & Eklenti** sekmesinden sunucu durumunu görebilir veya arayüzden **"Yenile"** diyebilirsiniz.

### Demo ERP İçindeki Araçlar
- `cari_ara(q)`: Örnek şirketler (`ABC Teknoloji A.Ş.`, `Anadolu Lojistik Ltd. Şti.`, `Yıldız Makine Sanayi A.Ş.`) içinde VKN / ünvan / vergi dairesi arar.
- `stok_sorgula(q)`: Örnek SKU'ları (`YAZ-001`, `SUN-002`, `DAN-003`, `LIS-004`), birim fiyatları ve KDV oranlarını getirir.
- `cari_ekle(name, tax_id, ...)`: 10 haneli VKN ve 11 haneli TCKN **GİB kontrol hanesi** doğrulaması yaparak yeni cari kaydeder.
- `siparis_ozet(customer, items_json)`: `Decimal` (`ROUND_HALF_UP`) hassasiyetiyle kalem toplamı ve KDV hesaplar.

---

## 2. Uçtan Uca Fatura Taslağı Akışı

1. **Belgeyi Sürükle-Bırak ile Yükleyin:** Müşteriden gelen sipariş PDF/DOCX/CSV/TXT dosyasını FRIDAY sohbet penceresine sürükleyip bırakın (`/api/upload`). FRIDAY gizli bilgi taramasından geçirip yerel RAG bilgi bankasına (`rag_index`) ekler.
2. **Bilgi ve Cari Çekme:** FRIDAY `rag_search` ile sipariş kalemlerini, MCP üzerinden `cari_ara` ile müşterinin 10 haneli VKN'sini ve `stok_sorgula` ile birim fiyatları çeker.
3. **Taslak Oluşturma (`draft_invoice`):** LLM matematik yapmaz; `workflows.py` içindeki `Decimal` motoru kalem tutarlarını, KDV'yi ve genel toplamı deterministik hesaplar ve taslağı **`draft`** durumunda kaydeder.
4. **İnsan Onay Kapısı (`approve_invoice`):** Hiçbir fatura kullanıcı onayı olmadan resmîleşmez. Arayüzde çıkan onay kartından (veya Komut Merkezi → `Otomasyon & Eklenti` → Fatura Taslakları bölümünden) onayladığınızda durum **`approved`** olur.
5. **Arşiv ve Denetim Günlüğü (`exports/invoices/` + `audit_recent`):** Onaylanan fatura `exports/invoices/<taslak_id>.html` ve `.json` olarak arşivlenir; her MCP çağrısı, taslak açma ve onay adımı değiştirilemez denetim günlüğüne (`audit_log`) yazılır.

---

## 3. Kendi Şirket Bağlayıcınızı Yazma (Paraşüt / Logo / Mikro / PostgreSQL / Excel)

[plugins/erp_demo_mcp.py](../plugins/erp_demo_mcp.py) dosyası sıfır bağımlılıklı JSON-RPC 2.0 `stdio` MCP şablonudur. Kendi şirket sisteminize bağlamak için:

1. `plugins/sirket_erp_mcp.py` adında yeni bir dosya oluşturun ve `TOOL_DEFS` ile `_handle_request` içindeki araçları şirket veritabanınıza (ör. SQLite, PostgreSQL, MSSQL, Excel veya şirket içi REST API) bağlayın.
2. `mcp_servers.json` dosyasına ekleyin:

```json
{
  "servers": {
    "sirket_erp": {
      "transport": "stdio",
      "command": "python",
      "args": ["plugins/sirket_erp_mcp.py"],
      "trust": "ask",
      "enabled": true
    }
  }
}
```

> Yerel bir HTTP MCP sunucunuz varsa `"transport": "http"`, `"url": "http://127.0.0.1:9100/mcp"` biçiminde de ekleyebilirsiniz. Uzak adresler (`127.0.0.1` / `localhost` dışı) varsayılan olarak SSRF korumasıyla reddedilir.

---

## 4. Kurumsal Güvenlik Kontrol Listesi

- **Varsayılan `trust="ask"`:** Para transferi, fatura gönderimi veya cari güncelleme yapan MCP sunucularında mutlaka `trust="ask"` bırakın. Yalnızca salt-okunur dahili sorgularda bilinçli olarak `trust="allow"` kullanın.
- **Zamanlanmış İş Akışlarında Onay:** `workflow_create(..., require_approval=True)` açık olduğunda, arka plan zamanlayıcısı kullanıcı etkileşimi olmadan otomatik çalıştırma yapmaz; onaylı iş akışları etkileşimli onay kartıyla yürütülür.
- **Veri ve Gizlilik Hijyeni:** `memory.db`, `uploads/`, `exports/`, `data/` ve `mcp_servers.json` `.gitignore` ile korunur; şirket makineleri arasında kod paylaşılırken bu klasörler Git deposuna girmez.
- **Düzenli Sağlık Kontrolü:** Güncellemeler sonrası `python doctor.py` çalıştırarak bağımlılıkları ve gizlilik kurallarını doğrulayın.
