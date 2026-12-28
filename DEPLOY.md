# Deploy BountyRadar ID ke Fly Sprite — langkah user

Deadline submit: sebelum tengah malam PST 1 Jan 2027 = 2 Jan 2027 14:59 WIB.
Syarat: agent jalan di Sprite + minimal 1 Sprites connector + post demo di X/Bluesky/LinkedIn/Reddit tag @flydotio + submit form (link kode + link demo + 1-2 kalimat). Video tidak mempengaruhi skor. Indonesia eligible.

## Langkah lu (satu per satu, foto tiap langkah)
1. Buat akun Fly.io gratis di fly.io (email/GitHub). Free plan menanggung compute Hack-mas. JANGAN masukkan kartu kalau tidak diminta wajib; kalau diminta kartu, berhenti dan kabari Jo dulu.
2. Screenshot dashboard setelah login.
3. Buat Sprite baru dari dashboard (nama: bountyradar). Screenshot.
4. Dashboard → organisasi → Connectors → Add connection → OpenRouter (managed, 1 klik). Buka connector-nya, aktifkan akses untuk Sprite bountyradar, Save. Screenshot.
5. Kabari Jo "sprite jadi" — Jo kasih perintah persis buat jalanin agent di dalam Sprite (clone repo, set CONNECTOR_GATEWAY_URL dari `sprite-env connectors find openrouter`, jalankan server, scan live).
6. Jo siapkan teks post demo + isi form submit; lu yang post dari akun X lu dan tekan submit.

## Langkah di dalam Sprite (dikerjakan bareng, perintah dari Jo)
```bash
git clone <repo-url> && cd fly-hackmas
python3 tests/test_agent.py
sprite-env connectors find openrouter   # ambil gateway_base_url
export CONNECTOR_GATEWAY_URL=<gateway_base_url>
python3 bountyradar/agent.py            # scan live + ringkasan connector
cd bountyradar && PORT=8080 python3 server.py
```
Simpan output scan + screenshot dashboard sebagai bukti demo.
