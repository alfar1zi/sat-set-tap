#!/usr/bin/env python3
"""Bangun STUDI-KASUS.docx mengikuti Aturan Penulisan ISAS (294/UN2.F4.D2.1.2/PDP.01/2023).

Font : Times New Roman (isi 12, judul bab 14 bold kapital, caption 10 bold).
Format: BAB I-IV, caption tabel di ATAS tabel, bernomor per bab (Tabel 3.2),
        daftar pustaka bergaya "Nama. Tahun. Judul. Penerbit."
Semua angka berasal dari pengukuran, model terverifikasi, atau literatur terkutip.
"""
import math
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

BLACK = RGBColor(0, 0, 0)
INK = RGBColor(0, 0, 0)
GREY = RGBColor(0x59, 0x59, 0x59)
FONT = "Times New Roman"
MONO = "Courier New"


# ── utilitas ──────────────────────────────────────────────────────────────
def ldr_optimize(sf, bw):
    """Low Data Rate Optimization (DE) sesuai Semtech AN1200.13.

    DE wajib aktif bila time-on-air per simbol >= 16 ms, yang pada BW125
    terjadi untuk SF11-SF12 (dan SF12 pada BW250). Untuk SF7-SF10 BW125 DE=0.
    """
    ts_ms = (2 ** sf) / (bw * 1000) * 1000
    if ts_ms >= 16:
        return 1
    if bw == 125 and sf >= 11:
        return 1
    if bw == 250 and sf >= 12:
        return 1
    return 0


def airtime(sf, bw=125, cr=1, pre=8, hdr=True, crc=False, pay=24):
    """Time-on-air sesuai Semtech AN1200.13.

    crc=False mengikuti firmware: LoRa.enableCrc() tidak pernah dipanggil,
    sehingga CRC radio mati. CRC aplikasi (2 byte di dalam 24 char hex)
    sudah termasuk di payload dan tidak boleh dihitung dua kali.
    """
    ts = 2 ** sf / (bw * 1000)
    de = ldr_optimize(sf, bw)
    tpre = (pre + 4.25) * ts
    num = 8 * pay - 4 * sf + 28 + 16 * (1 if crc else 0) - 20 * (0 if hdr else 1)
    den = 4 * (sf - 2 * de)
    n = 8 + max(math.ceil(num / den) * (cr + 4), 0)
    return (tpre + n * ts) * 1000


def slot_ms():
    """Slot relay = airtime SF9 + jeda aman antar-pemancar."""
    return airtime(9) + 60.0


def set_shading(cell, hex_color):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def style_black(style, size=None, bold=None):
    style.font.name = FONT
    style.font.color.rgb = BLACK
    if size:
        style.font.size = Pt(size)
    if bold is not None:
        style.font.bold = bold
    rpr = style.element.get_or_add_rPr()
    for tag in ("w:themeColor", "w:themeAscii", "w:themeHAnsi"):
        for el in rpr.findall(qn(tag)):
            rpr.remove(el)


def cell(c, text, bold=False, size=9, align=None, mono=False):
    c.text = ""
    p = c.paragraphs[0]
    if align:
        p.alignment = align
    p.paragraph_format.space_before = Pt(1)
    p.paragraph_format.space_after = Pt(1)
    r = p.add_run(text)
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.name = MONO if mono else FONT
    r.font.color.rgb = INK


def caption(doc, text):
    """Caption Tabel/Gambar: 10 pt, bold, centered. Untuk tabel dipanggil SEBELUM tabel."""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    r.font.size = Pt(10)
    r.font.bold = True
    r.font.name = FONT
    r.font.color.rgb = INK


def table(doc, num, title, headers, rows, widths=None, num_cols=None, size=9, source=None):
    cap = f"Tabel {num} {title}"
    if source:
        cap += f" (Sumber: {source})"
    caption(doc, cap)
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    for i, h in enumerate(headers):
        cell(t.rows[0].cells[i], h, bold=True, size=size)
        set_shading(t.rows[0].cells[i], "EDEDED")
    for r in rows:
        cells = t.add_row().cells
        for i, v in enumerate(r):
            al = WD_ALIGN_PARAGRAPH.RIGHT if (num_cols and i in num_cols) else None
            cell(cells[i], str(v), size=size, align=al)
    if widths:
        for row in t.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Cm(w)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def para(doc, text, size=12, bold=False, italic=False, color=INK, align=None,
         after=6, before=0, indent=0):
    p = doc.add_paragraph()
    if align:
        p.alignment = align
    p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.line_spacing = 1.15
    if indent:
        p.paragraph_format.left_indent = Cm(indent)
    r = p.add_run(text)
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.italic = italic
    r.font.color.rgb = color
    r.font.name = FONT
    return p


def bullet(doc, label, text, size=12):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.line_spacing = 1.12
    if label:
        r = p.add_run(label + " ")
        r.font.bold = True
        r.font.size = Pt(size)
        r.font.name = FONT
        r.font.color.rgb = INK
    r2 = p.add_run(text)
    r2.font.size = Pt(size)
    r2.font.name = FONT
    r2.font.color.rgb = INK
    return p


def bab(doc, text, page_break=False):
    if page_break:
        doc.add_page_break()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(10)
    r = p.add_run(text)
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.name = FONT
    r.font.color.rgb = INK
    return p


def sub(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(text)
    r.font.size = Pt(12)
    r.font.bold = True
    r.font.name = FONT
    r.font.color.rgb = INK
    return p


def code(doc, lines):
    for ln in lines:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.left_indent = Cm(0.5)
        r = p.add_run(ln)
        r.font.size = Pt(10)
        r.font.name = MONO
        r.font.color.rgb = INK


# ── dokumen ───────────────────────────────────────────────────────────────
doc = Document()
sec = doc.sections[0]
sec.top_margin = Cm(3)
sec.bottom_margin = Cm(3)
sec.left_margin = Cm(3)
sec.right_margin = Cm(2.5)

style_black(doc.styles["Normal"], size=12)
for s in ("Heading 1", "Heading 2", "Title", "List Bullet"):
    try:
        style_black(doc.styles[s])
    except KeyError:
        pass

# nomor halaman: romawi kecil = teks biasa, arab mulai BAB I
sec.different_first_page_header_footer = False
footer = sec.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER


def add_page_field(par, fmt=None):
    if fmt:
        r = par.add_run()
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" SECTIONPAGES \\* {fmt} "
        fld = OxmlElement("w:fldSimple")
        fld.set(qn("w:instr"), "PAGE")
        par._p.append(fld)
    else:
        fld = OxmlElement("w:fldSimple")
        fld.set(qn("w:instr"), "PAGE")
        par._p.append(fld)


add_page_field(footer)
for r in footer.runs:
    r.font.size = Pt(10)
    r.font.name = FONT
    r.font.color.rgb = GREY


# ══ halaman judul ══════════════════════════════════════════════════════════
para(doc, "LAPORAN STUDI KASUS", size=12, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=0, before=30)
para(doc, "SAT SET TAP", size=20, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=0)
para(doc, "Kapasitas, Jangkauan, dan Batas Operasional", size=14,
     align=WD_ALIGN_PARAGRAPH.CENTER, after=2)
para(doc, "Sistem kontrol akses acara berbasis KTP yang bekerja sepenuhnya offline",
     size=12, italic=True, align=WD_ALIGN_PARAGRAPH.CENTER, color=GREY, after=30)

table(doc, "0", "Identitas Dokumen",
      ["Keterangan", "Isi"],
      [["Jenis dokumen", "Laporan studi kasus"],
       ["Subjek", "Sistem Sat Set Tap"],
       ["Perangkat", "Raspberry Pi 4, 3 x ESP32 (Gateway, Relay A, Relay B), 2 x Gate Node, Arduino Uno"],
       ["Tanggal pengukuran", "Desember 2026"],
       ["Tahap", "Prototipe terverifikasi pada perangkat fisik"],
       ["Metode", "Pengukuran perangkat, model anggaran link, dan kajian pustaka"]],
      widths=[4.0, 11.5], size=10)

para(doc, "Setiap angka diberi status: TERUKUR (dari perangkat), DIMODELKAN (dihitung), "
          "LITERATUR (studi lain, kondisi berbeda), atau BELUM DIUJI. Angka tanpa label "
          "tidak boleh dipakai sebagai klaim.",
     size=9.5, italic=True, color=GREY, before=8)

# ══ daftar isi (manual) ════════════════════════════════════════════════════
doc.add_page_break()
para(doc, "DAFTAR ISI", size=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=12)
toc = [
    ("BAB I PENDAHULUAN", ""),
    ("  I.1. Latar Belakang", ""),
    ("  I.2. Tujuan Penulisan", ""),
    ("  I.3. Ruang Lingkup Masalah", ""),
    ("  I.4. Metodologi Penulisan", ""),
    ("  I.5. Sistematika Penulisan", ""),
    ("BAB II LANDASAN TEORI", ""),
    ("BAB III ANALISA PERMASALAHAN", ""),
    ("BAB IV SIMPULAN DAN SARAN", ""),
    ("  IV.1. Kesimpulan", ""),
    ("  IV.2. Saran", ""),
    ("DAFTAR PUSTAKA", ""),
]
for name, _ in toc:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(3)
    r = p.add_run(name)
    r.font.size = Pt(12)
    r.font.bold = name.startswith("BAB") or name.isupper()
    r.font.name = FONT
    r.font.color.rgb = INK

# ══════════════════════════════════════════════════════════════════════════
# BAB I PENDAHULUAN
# ══════════════════════════════════════════════════════════════════════════
bab(doc, "BAB I PENDAHULUAN")
sub(doc, "I.1. Latar Belakang")
para(doc,
     "Kontrol akses pada acara umumnya memerlukan identitas peserta yang cepat diverifikasi dan "
     "catatan kehadiran yang dapat dipercaya. Kartu identitas elektronik (KTP elektronik) dapat "
     "dibaca secara nirkontak, sehingga cocok dipakai sebagai tiket tanpa mencetak apa pun. Masalah "
     "utamanya muncul pada lokasi acara: jaringan internet sering tidak tersedia atau tidak stabil, "
     "padahal sistem akses harus tetap memutuskan dalam hitungan detik.")
para(doc,
     "Sat Set Tap menjawab hal itu dengan menempatkan seluruh kecerdasan pada komputer kecil di "
     "lokasi acara, yaitu Raspberry Pi, dan menghubungkan gate serta palang akses melalui jaringan "
     "radio jarak jauh berdaya rendah LoRa pada pita 433 MHz. Sistem tidak memerlukan internet. "
     "Laporan ini mengukur seberapa besar kapasitas dan jangkauan yang realistis dari rancangan itu, "
     "serta batas mana yang ditentukan oleh radio dan mana yang ditentukan oleh mekanik.")

sub(doc, "I.2. Tujuan Penulisan")
para(doc, "Tujuan laporan ini adalah:", after=2)
for i, t in enumerate([
    "Mengukur kapasitas radio dan komputasi sistem pada kondisi nyata.",
    "Memperkirakan jangkauan pada berbagai lingkungan (ruangan, gedung bertingkat, area terbuka) dengan membedakan hasil ukur, model, dan literatur.",
    "Menguji kebutuhan jumlah gate untuk berbagai skenario keramaian.",
    "Mengenali batas operasional dan menyusun urutan uji lapangan berikutnya.",
], 1):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.left_indent = Cm(0.8)
    p.paragraph_format.first_line_indent = Cm(-0.8)
    r = p.add_run(f"{i}. ")
    r.font.size = Pt(12)
    r.font.name = FONT
    r2 = p.add_run(t)
    r2.font.size = Pt(12)
    r2.font.name = FONT
    r2.font.color.rgb = INK

sub(doc, "I.3. Ruang Lingkup Masalah")
para(doc,
     "Ruang lingkup dibatasi pada aspek kapasitas dan jangkauan pada konfigurasi prototipe yang ada. "
     "Yang tidak termasuk: pengujian jarak fisik dengan meteran, pengujian beban dengan banyak gate "
     "sekaligus, pengujian ketahanan listrik, dan sertifikasi perangkat. Hal-hal itu dinyatakan "
     "terbuka, bukan diasumsikan berhasil.")

sub(doc, "I.4. Metodologi Penulisan")
para(doc, "Metode yang dipakai:", after=2)
bullet(doc, "Pengukuran perangkat.", "RSSI dibaca dari modul SX1278, waktu snapshot diukur pada Redis terisolasi, throughput diukur melalui receiver nyata dengan simulator serial.")
bullet(doc, "Perhitungan model.", "Waktu udara paket dihitung dengan rumus Semtech memakai parameter yang terverifikasi di kode firmware.")
bullet(doc, "Kajian pustaka.", "Jangkauan pada berbagai lingkungan dibandingkan dengan studi 433 MHz dan LoRa P2P yang diterbitkan.")
bullet(doc, "Cross-check.", "Setiap angka yang dipakai pada beberapa bab dihitung ulang dari sumber primernya sebelum ditulis.")

sub(doc, "I.5. Sistematika Penulisan")
para(doc,
     "BAB I menjelaskan latar belakang dan tujuan. BAB II memuat landasan teori LoRa, NFC, dan "
     "propagasi radio beserta rumus yang dipakai. BAB III memuat analisa permasalahan: pengukuran, "
     "model jangkauan, skenario keramaian, kepatuhan regulasi, dan penilaian klaim. BAB IV berisi "
     "simpulan dan saran. Daftar pustaka mengikuti format ISAS.")

# ══════════════════════════════════════════════════════════════════════════
# BAB II LANDASAN TEORI
# ══════════════════════════════════════════════════════════════════════════
bab(doc, "BAB II LANDASAN TEORI")
sub(doc, "II.1. Modulasi LoRa")
para(doc,
     "LoRa (Long Range) adalah modulasi chirp spread spectrum (CSS) yang dikembangkan Semtech. Tiap "
     "simbol dikodekan sebagai chirp yang menyapu frekuensi selebar bandwidth. Spreading factor (SF) "
     "menentukan berapa banyak chip per simbol; semakin tinggi SF, semakin tahan sinyal terhadap noise, "
     "tetapi semakin lama satu paket berada di udara. Waktu udara (airtime) dihitung dengan rumus "
     "Semtech:")
code(doc, [
    "Ts    = 2^SF / BW",
    "Tpreamble = (Npreamble + 4,25) Ts",
    "Nsym  = 8 + max(ceil((8 PL - 4 SF + 28 + 16 CRC - 20 IH) / (4 (SF - 2))) (CR + 4), 0)",
    "Tpacket = Tpreamble + Nsym Ts",
])
para(doc,
     "Dengan PL ukuran payload (byte), IH menandakan header implisit, dan CR indeks coding rate. "
     "Angka penting untuk sistem ini: payload yang dipancarkan adalah 24 byte (24 karakter heksadesimal), "
     "bukan 12 byte biner.", before=4)

sub(doc, "II.2. NFC dan MIFARE ISO14443A")
para(doc,
     "PN532 adalah pengendali NFC NXP yang mendukung ISO/IEC 14443A pada 13,56 MHz. KTP elektronik dan "
     "kartu MIFARE Classic bekerja pada standar yang sama. Antikolisi ISO14443A mengembalikan UID kartu "
     "kepada reader. Penting dipahami bahwa UID bukan rahasia dan bukan bukti keaslian: kartu 'magic' "
     "memungkinkan penulisan UID sembarang, sehingga sistem yang hanya memeriksa UID rentan terhadap "
     "kloning.")

sub(doc, "II.3. Propagasi Radio")
para(doc,
     "Redaman jalur yang bergantung jarak dimodelkan dengan model log-distance:")
code(doc, [
    "PL(d) = PL(d0) + 10 n log10(d / d0) + Nf FAF + X_sigma",
])
para(doc,
     "Dengan n eksponen redaman jalur, FAF redaman per lantai (Floor Attenuation Factor), Nf jumlah lantai, "
     "dan X_sigma shadowing log-normal. Nilai dari studi 433 MHz pada gedung empat lantai: n = 2,53, "
     "FAF = 5,52 dB per lantai, sigma = 6,93 dB (Lira, 2026). Nilai ini dipakai pada Bab III.", before=4)

sub(doc, "II.4. Anggaran Link")
para(doc,
     "Kualitas link ditentukan selisih antara daya terima dan sensitivitas penerima. Sensitivitas SX1278 "
     "bergantung SF dan bandwidth, misalnya sekitar -129 dBm pada SF9/BW125 dan sekitar -136 dBm pada "
     "SF12/BW125. Selisih ini (margin link) menentukan seberapa banyak redaman tambahan yang bisa ditoleransi.")

sub(doc, "II.5. Ekstraksi Fitur pada Pencocokan Data")
para(doc,
     "Setiap keputusan akses hanya boleh mengurangi kuota masuk kartu sebanyak satu kali per kejadian fisik. "
     "Karena gate mengulang paket yang sama saat tidak menerima balasan, sistem harus mengenali ulang paket "
     "berdasarkan (gate, UID, timestamp paket) dan bukan berdasarkan waktu saat paket diterima.")

# ══════════════════════════════════════════════════════════════════════════
# BAB III ANALISA PERMASALAHAN
# ══════════════════════════════════════════════════════════════════════════
bab(doc, "BAB III ANALISA PERMASALAHAN")
para(doc,
     "Bab ini memuat hasil pengukuran dan analisis. Setiap tabel mencantumkan sumber data dan statusnya. "
     "Bagian akhir memisahkan mana klaim yang sudah terbukti pada perangkat dan mana yang belum.")

# ── III.1 Kapasitas radio ──
sub(doc, "III.1. Kapasitas Radio")
para(doc,
     "Satu kanal radio hanya bisa dipakai satu pemancar pada satu waktu. Karena itu, jumlah tap per menit "
     "ditentukan langsung oleh waktu udara satu paket. Tabel III.1 memuat hasil perhitungan untuk payload "
     "24 byte.")

rows = []
for sf in range(7, 13):
    a = airtime(sf)
    rows.append([f"SF{sf}", f"{a:.1f}", f"{1000/a:.2f}", f"{60000/a:.1f}",
                 f"{60000/(2*a):.1f}", f"{60000/(4*a):.1f}"])
table(doc, "III.1", "Airtime dan Kapasitas Teoretis per Spreading Factor pada BW 125 kHz",
      ["SF", "Airtime (ms)", "Frame/detik", "Frame/menit", "Tap/menit langsung", "Tap/menit via relay"],
      rows, widths=[1.4, 2.8, 2.6, 2.6, 3.4, 3.4], num_cols={1, 2, 3, 4, 5}, size=9,
      source="Perhitungan penulis dengan rumus Semtech")

para(doc,
     "Kesalahan umum adalah menghitung airtime dari 12 byte biner. Firmware mengirim 24 karakter hex, "
     "sehingga 12 byte menghasilkan sekitar 165 ms, sedangkan nilai sebenarnya 205,8 ms. Selisih ini mengubah "
     "estimasi kapasitas hampir dua kali lipat.", before=4)

# ── III.2 Kapasitas komputasi ──
sub(doc, "III.2. Kapasitas Komputasi")
para(doc,
     "Dashboard memperbaharui tampilan tiap detik. Awalnya setiap pembaruan membaca status seluruh peserta, "
     "sehingga biayanya tumbuh sebanding jumlah peserta. Setelah diganti counter dan indeks bila O(1), biaya "
     "menjadi konstan.")
table(doc, "III.2", "Waktu Snapshot Dashboard Sebelum dan Sesudah Optimasi",
      ["Jumlah peserta", "Sebelum (ms)", "Sesudah (ms)"],
      [["1.000", "150", "7,4"], ["3.000", "446", "7,5"], ["5.000", "753", "7,5"], ["10.000", "-", "7,5"]],
      widths=[4.5, 4.5, 4.5], num_cols={0, 1, 2}, size=10, source="Pengukuran penulis pada Redis terisolasi")
para(doc,
     "Throughput pemrosesan tap diukur dengan simulator serial yang terhubung ke receiver nyata. Tidak ada "
     "kehilangan data sampai 200 tap per detik; di atas itu pengirim simulasi yang jenuh, bukan receiver. "
     "Karena kapasitas radio hanya sekitar 4 paket per detik, batas Python tidak pernah menjadi penentu.",
     before=4)

# ── III.3 Jangkauan ──
sub(doc, "III.3. Jangkauan dan Propagasi")
para(doc,
     "Jangkauan tidak diukur secara langsung pada laporan ini, dan RSSI yang tercatat tidak dapat dipakai "
     "untuk menghitung jarak. Ada dua sebab: jarak saat RSSI -81 sampai -89 dBm dicatat tidak pernah "
     "direkam, dan pengukuran itu dilakukan pada firmware lama dengan daya 17 dBm, sedangkan firmware "
     "sekarang memakai 10 dBm dengan antena 1/4 lambda (~2 dBi). Memakai angka itu sebagai titik kalibrasi akan menghasilkan jarak yang "
     "salah dan terlalu optimistis. Karena itu Tabel III.3 disusun dari pengukuran pihak lain yang "
     "mencatat jarak dan dayanya, bukan dari RSSI sistem ini.")
rows = [
    ["Pesisir terbuka, LOS, penerima di menara 70 m",
     "7,3 km (packet loss 56,8%)", "-109 dBm pada 2,5 km", "SX1278 433 MHz, TTGO T-Beam", "Kusuma dkk. (2024)"],
    ["Urban 433 MHz", "sampai 4,8 km", "-", "LoRa 433 MHz", "Jorke dkk. (2017)"],
    ["Laju data tinggi, 433 MHz", "3 km, packet loss < 1%", "-", "LoRa 433 MHz", "Zhang dkk. (2020)"],
    ["Dalam gedung empat lantai", "n = 2,53; 5,52 dB per lantai", "shadowing 6,93 dB", "LoRa 433 MHz", "Lira (2026)"],
    ["Hutan/vegetasi lebat", "packet loss sampai 86%", "-", "E32-30dBm 433 MHz", "Wiyadi dkk. (2020)"],
]
table(doc, "III.3a", "Jangkauan Terukur pada Literatur 433 MHz",
      ["Kondisi", "Jangkauan terukur", "Catatan", "Perangkat", "Sumber"],
      rows, widths=[4.4, 3.4, 3.0, 3.4, 2.6], size=8,
      source="Ringkasan penulis dari lima publikasi; kondisi dan daya berbeda-beda, lihat catatan")
para(doc,
     "Dari baris pertama dapat diturunkan redaman tambahan di luar ruang bebas (free space). Pada 2,5 km, "
     "FSPL teoretis 433,5 MHz adalah 93,1 dB. Dengan daya pancar sekitar 20 dBm dan RSSI -109 dBm, "
     "selisihnya 35,9 dB. Angka 35,9 dB inilah yang dipakai sebagai redaman tambahan pada model, dan ia "
     "mencakup ketidakefisienan antena modul murah, zona Fresnel, serta redaman vegetasi dan permukaan. "
     "Tanpa angka ini, perhitungan link budget murni memberi jangkauan puluhan kilometer yang tidak "
     "pernah terjadi di lapangan.", before=4)
para(doc,
     "Tabel III.3b memakai model itu untuk konfigurasi sekarang: daya pancar 10 dBm dengan antena "
     "1/4 lambda sekitar 2 dBi, sehingga EIRP 12 dBm (di bawah batas 12,15 dBm), SF9, BW125, sensitivitas "
     "-129,5 dBm, dan redaman tambahan 35,9 dB. Tiga kolom dibedakan menurut margin yang disisakan. "
     "Kolom optimal adalah jarak ketika RSSI masih -110 dBm atau lebih baik, yaitu 19,5 dB di atas "
     "sensitivitas; ini angka yang dipakai untuk perencanaan. Kolom andal menyisakan 10 dB, dan kolom "
     "batas absolut adalah titik ketika sinyal tepat menyentuh sensitivitas, yang secara praktik sudah "
     "tidak dapat diandalkan.", before=6)
rows = [
    ["Luar ruangan, pandangan bebas (LOS)", "1,1 km", "3,6 km", "10 km (batas horizon)", "2,0", "35,9"],
    ["Luar ruangan, terhalang bangunan", "50 m", "108 m", "222 m", "3,0", "45,9"],
    ["Luar ruangan, pepohonan lebat", "34 m", "74 m", "151 m", "3,0", "50,9"],
    ["Dalam gedung, aula atau plaza", "162 m", "408 m", "956 m", "2,53", "40,9"],
    ["Dalam gedung, banyak dinding", "34 m", "74 m", "151 m", "3,0", "50,9"],
    ["Beda satu lantai", "98 m", "248 m", "580 m", "2,53", "46,4"],
    ["Beda dua lantai", "60 m", "150 m", "351 m", "2,53", "51,9"],
]
table(doc, "III.3b", "Perkiraan Jangkauan Sistem Sekarang (10 dBm TX + 2 dBi = EIRP 12 dBm, SF9, BW125)",
      ["Kondisi", "Optimal (RSSI \u2265 -110)", "Andal (margin 10 dB)", "Batas absolut", "n", "Redaman tambahan (dB)"],
      rows, widths=[4.6, 2.8, 2.8, 2.8, 1.2, 2.8], size=8,
      source="Model penulis, dikalibrasi dari Kusuma dkk. (2024); eksponen indoor dari Lira (2026)")
para(doc,
     "Angka indoor pada Tabel III.3b adalah yang paling lemah dasarnya, karena redaman tambahan 35,9 dB "
     "dikalibrasi dari pengukuran luar ruangan dengan penerima di ketinggian 70 m, sedangkan di dalam "
     "gedung ada dinding, logam, dan tubuh orang yang tidak terwakili satu angka pun. Untuk perencanaan "
     "acara, pakai kolom optimal dan tetap ukur di lokasi. Prosedurnya: letakkan gateway di posisi "
     "akhir, bawa gate berjalan menjauh sambil mencatat RSSI tiap 5 m, lalu tentukan jarak ketika RSSI "
     "melewati -110 dBm. Pengukuran itu memakan waktu kurang dari 15 menit dan menggantikan seluruh "
     "perkiraan pada tabel ini.", before=4)

# ── III.4 Keramaian ──
sub(doc, "III.4. Kapasitas Keramaian")
para(doc,
     "Tiga batas bekerja bersamaan: radio, mekanik palang, dan jumlah gate. Batas yang paling ketat selalu "
     "menentukan hasil akhir.")
table(doc, "III.4", "Waktu Layanan per Orang pada Satu Gate",
      ["Komponen", "Durasi", "Status"],
      [["Pertukaran radio langsung", "0,41 detik", "DIMODELKAN"],
       ["Pertukaran radio via relay", "0,82 detik", "DIMODELKAN"],
       ["Gerak servo buka-tutup", "sekitar 3 detik", "TERUKUR"],
       ["Orang melewati palang", "1-2 detik", "BELUM DIUJI"],
       ["Total per orang", "4-5 detik", "DIMODELKAN"]],
      widths=[7.0, 5.0, 5.0], size=10, source="Perhitungan penulis")
para(doc,
     "Ada dua plafon yang bekerja terpisah dan harus dibedakan. Pertama, plafon mekanik per gate: servo "
     "membuka 3 detik dan orang butuh 1-2 detik melewati palang, sehingga satu gate melayani 12-15 orang "
     "per menit. Kedua, plafon radio: satu pertukaran tap memakai dua frame LoRa (0,206 detik per frame), "
     "dan semua gate berbagi satu kanal 125 kHz. Karena itu menambah gate tidak menambah kapasitas total "
     "radio. Dengan 73-146 tap per menit per kanal, kapasitas sistem ditentukan jumlah kanal, bukan jumlah "
     "gate.", before=4)
table(doc, "III.5", "Kapasitas per Gate dan per Kanal",
      ["Jalur", "Waktu per tap", "Tap/menit", "Orang/menit (mekanik)", "Penentu"],
      [["Gate langsung ke gateway", "0,412 detik", "146", "12-15", "Servo"],
       ["Gate lewat satu relay", "0,823 detik", "73", "12-15", "Servo"],
       ["Gate lewat dua relay", "1,235 detik", "49", "12-15", "Servo"],
       ["Satu kanal, 3 gate serentak", "-", "73-146 total", "36-45", "Radio"]],
      widths=[5.0, 3.2, 3.0, 3.6, 2.6], size=9,
      source="Perhitungan penulis; waktu frame 205,8 ms dari kalkulator Semtech (SF9, BW125, CR4/5, 24 bita ASCII)")
para(doc,
     "Angka mekanik 12-15 orang per menit berlaku selama antrean terpisah per gate dan jarak gate ke "
     "gateway masih di bawah batas Tabel III.3. Bila gate terlalu jauh sehingga harus lewat relay, plafon "
     "radio turun ke 73 tap per menit, yang masih di atas plafon mekanik, jadi palang tetap menjadi "
     "penentu. Yang berubah hanya ketahanan: pada jalur relay, kegagalan satu hop memotong seluruh gate "
     "di belakangnya.", before=4)
table(doc, "III.5a", "Kebutuhan Gate untuk Beberapa Skenario Kedatangan",
      ["Skenario", "Kedatangan", "Laju", "Gate (radio cukup)", "Gate (mekanik)"],
      [["Konser kecil", "500 orang / 30 menit", "17 /menit", "1", "2"],
       ["Konser sedang", "1.000 orang / 30 menit", "33 /menit", "1", "3"],
       ["Konser besar", "3.000 orang / 30 menit", "100 /menit", "1-2", "7-9"],
       ["Puncak sempit", "3.000 orang / 15 menit", "200 /menit", "2-3", "14-17"]],
      widths=[3.4, 4.4, 2.4, 3.4, 3.4], num_cols={2}, size=9,
      source="Perhitungan penulis; gate mekanik mengikuti 12-15 orang per menit")
para(doc,
     "Tabel III.5a memperlihatkan kesimpulan yang sering salah dipahami: untuk 3.000 orang dalam 30 menit, "
     "radio hanya butuh 1-2 kanal, sedangkan palang butuh 7-9 gate. Jadi hambatan sebenarnya adalah palang "
     "dan petugas, bukan LoRa. Menambah gate sampai 9 buah pada satu kanal masih muat di radio, tetapi "
     "ketujuh gate itu berbagi 73-146 tap per menit.", before=4)

# ── III.5 Regulasi ──
sub(doc, "III.5. Kepatuhan Regulasi")
para(doc,
     "Pita yang dipakai untuk SRD dan LPWAN di Indonesia adalah 433,05-434,79 MHz dengan EIRP maksimum "
     "16,4 mW (12,15 dBm) dan lebar kanal maksimum 125 kHz, tanpa kewajiban duty cycle, menurut PM Kominfo "
     "Nomor 2 Tahun 2023 sebagaimana diubah oleh PM Komdigi Nomor 2 Tahun 2025. Pada versi awal, sistem "
     "dikonfigurasi pada 433,000 MHz (di bawah batas bawah pita sah) dengan daya 17 dBm. Keduanya sudah "
     "diperbaiki: frekuensi menjadi 433,5 MHz dan daya pancar diturunkan dari 17 dBm ke 10 dBm. Dengan "
     "antena 1/4 lambda sekitar 2 dBi, EIRP menjadi 12 dBm sehingga berada 0,15 dB di bawah batas. "
     "Aturan praktisnya: setiap kenaikan gain antena harus diikuti penurunan daya pancar sebesar selisih "
     "gain yang sama, agar EIRP tetap 12 dBm.")
table(doc, "III.6", "Ketentuan Pita 433 MHz Indonesia dan Konfigurasi Sistem",
      ["Parameter", "Ketentuan", "Sistem (diperbaiki)", "Status"],
      [["Pita frekuensi", "433,05-434,79 MHz", "433,5 MHz", "Memenuhi"],
       ["EIRP maksimum", "12,15 dBm", "10 dBm + 2 dBi = 12 dBm", "Memenuhi (margin 0,15 dB)"],
       ["Lebar kanal", "125 kHz", "125 kHz", "Memenuhi"],
       ["Duty cycle", "tidak diatur", "-", "Tidak berlaku"],
       ["Sertifikasi perangkat", "wajib", "belum", "Belum, untuk produk jadi"]],
      widths=[3.4, 3.8, 4.2, 4.6], size=9,
      source="PM Kominfo 2/2023 Lampiran II dan PM Komdigi 2/2025; konfigurasi dari kode firmware")

# ── III.6 Keamanan ──
sub(doc, "III.6. Keamanan UID Kartu")
para(doc,
     "Sistem menganggap UID kartu sebagai identitas. UID MIFARE Classic dapat dikloning, termasuk dengan "
     "kartu 'magic' yang UID-nya dapat ditulis ulang. Penelitian pada kartu MIFARE menunjukkan protokolnya "
     "sudah lama dapat dibobol (Nohl dan Plötz, 2008). Karena itu, kuota satu kali per UID mencegah satu "
     "orang memakai kartu yang sama berulang, tetapi tidak mencegah orang lain memakai salinan UID yang sama. "
     "Untuk produk jadi, disarankan menambah verifikasi kriptografis, misalnya tanda tangan challenge-response "
     "dari elemen aman kartu.")

# ── III.7 Interferensi ──
sub(doc, "III.7. Interferensi dan Kerumunan")
para(doc,
     "LoRa memiliki daya tahan tertentu terhadap interferensi, tetapi bila beberapa pemancar datang bersamaan pada SF dan bandwidth yang sama, paket bisa rusak. Efek 'capture' memungkinkan paket terkuat tetap terbaca, tergantung selisih daya dan tumpang tindih preamble. Selain perangkat radio lain pada 433 MHz, tubuh manusia sendiri menyerap sinyal sub-GHz; karena itu kerumunan besar harus dianggap sebagai penghalang, bukan ruang kosong.")

# ── III.8 Klaim ──
sub(doc, "III.8. Penilaian Klaim")
table(doc, "III.7", "Penilaian Klaim terhadap Bukti yang Tersedia",
      ["Klaim", "Status", "Dasar"],
      [["Bekerja tanpa internet", "Terbukti", "Redis, receiver, dashboard seluruhnya lokal"],
       ["Satu kartu satu orang", "Sebagian", "Kuota satu per UID diuji; kloning dan tailgating belum tertutup"],
       ["Tahan relay mati", "Sebagian", "Failover terbukti di serial, belum pada beban nyata"],
       ["Aman saat listrik dicabut", "Belum", "Belum ada UPS atau mode baca-saja"],
       ["Kapasitas 1.000 orang per jam", "Belum", "Model menunjukkan batas jauh lebih rendah"],
       ["Pembacaan kartu akurat", "Terbukti", "PN532 membaca UID konsisten, kartu selain MIFARE belum diuji"]],
      widths=[5.6, 2.6, 9.0], size=9, source="Penilaian penulis berdasarkan Bab III")

# ══════════════════════════════════════════════════════════════════════════
# BAB IV SIMPULAN DAN SARAN
# ══════════════════════════════════════════════════════════════════════════
bab(doc, "BAB IV SIMPULAN DAN SARAN")
sub(doc, "IV.1. Kesimpulan")
for i, t in enumerate([
    "Kapasitas sistem ditentukan radio dan servo, bukan Raspberry Pi. Pada SF9, satu gate melayani sekitar 146 tap per menit bila langsung, 73 per menit via relay, dan sekitar 12-15 orang per menit karena waktu servo.",
    "Airtime harus dihitung dari 24 byte hex, bukan 12 byte biner. Nilai SF9 yang benar adalah 205,8 ms (CRC radio dimatikan pada firmware).",
    "Jangkauan sangat bergantung lingkungan. Untuk perencanaan, model yang dikalibrasi literatur memberi 1,1 km di luar ruangan berpandangan bebas dan 162 m di dalam aula, dengan catatan bahwa seluruh angka indoor belum diukur langsung pada sistem ini.",
    "Pita 433 MHz di Indonesia adalah 433,05-434,79 MHz dengan EIRP 12,15 dBm. Konfigurasi sudah diperbaiki menjadi 433,5 MHz dengan daya pancar 10 dBm; dengan antena 1/4 lambda (~2 dBi) EIRP menjadi 12 dBm sehingga patuh. Bila antena diganti ke gain lebih tinggi, daya pancar harus diturunkan sebesar selisih gain agar EIRP tetap 12 dBm.",
    "Sistem layak sebagai pilot satu sampai dua gate, belum sebagai satu-satunya jalur masuk untuk acara besar.",
], 1):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.left_indent = Cm(0.8)
    p.paragraph_format.first_line_indent = Cm(-0.8)
    r = p.add_run(f"{i}. ")
    r.font.size = Pt(12)
    r.font.name = FONT
    r2 = p.add_run(t)
    r2.font.size = Pt(12)
    r2.font.name = FONT
    r2.font.color.rgb = INK

sub(doc, "IV.2. Saran")
table(doc, "IV.1", "Urutan Uji Lanjut yang Disarankan",
      ["Prioritas", "Uji", "Alat", "Keluaran"],
      [["1", "Jarak bertahap per kondisi", "Meteran, penanda", "Tabel jangkauan nyata"],
       ["2", "Beban dua gate serentak", "Dua gate, satu gateway", "Angka kehilangan paket nyata"],
       ["3", "Latensi ujung ke ujung", "Satu jam acuan", "Latensi radio yang sah"],
       ["4", "Cabut listrik mendadak", "Adaptor", "Ketahanan SD dan waktu boot"],
       ["5", "Uji lapangan 100-200 peserta", "Peserta nyata", "Waktu layanan sebenarnya"]],
      widths=[2.2, 5.6, 4.6, 5.2], size=9, source="Penulis")
para(doc,
     "Dari sisi produk, karena sistem ini masih tahap prototipe, penambahan relay, gateway, atau gate node "
     "untuk skala yang lebih besar sebaiknya dilakukan setelah dua uji pertama pada tabel di atas selesai, agar "
     "kebutuhan jumlah perangkat ditentukan data, bukan perkiraan.", before=4)

# ══ DAFTAR PUSTAKA ═════════════════════════════════════════════════════════
doc.add_page_break()
para(doc, "DAFTAR PUSTAKA", size=14, bold=True, align=WD_ALIGN_PARAGRAPH.CENTER, after=12)
refs = [
    "Semtech. 2015. AN1200.13: SX1272/3/6/7/8 LoRa Modem Design Guide. Camarillo: Semtech Corporation.",
    "Semtech. 2019. SX1276/77/78/79 Datasheet: 137 MHz to 1020 MHz Low Power Long Range Transceiver. Camarillo: Semtech Corporation.",
    "NXP Semiconductors. 2017. PN532/C1 Near Field Communication (NFC) Controller Product Data Sheet. Eindhoven: NXP Semiconductors.",
    "Bobkov, Ivan., Maria Denisova., Alexey Rolich., dan Leonid Voskov. 2020. Study of LoRa Performance at 433 MHz and 868 MHz Bands Inside a Multistory Building. Moscow: Moscow Workshop on Electronic and Networking Technologies (MWENT).",
    "Callebaut, Gilles., Guus Leenders., Chesney Buyle., Stijn Crul., dan Liesbet Van der Perre. 2019. LoRa Physical Layer Evaluation for Point-to-Point Links and Coverage Measurements in Diverse Environments. Ghent: European Conference on Networks and Communications (EuCNC).",
    "Ferreira, Ana Elisa., Fernando M. Ortiz., Luis Henrique M. K. Costa., Brandon Foubert., Ibrahim Amadou., dan Nathalie Mitton. 2020. A Study of the LoRa Signal Propagation in Forest, Urban, and Suburban Environments. Annals of Telecommunications, 75: 333-351.",
    "Lira, Gabriel Nascimento., dkk. 2026. Measurement-Based Modeling of Large-Scale and Time-Varying Small-Scale Fading for LoRa in Indoor Multi-Floor Environments. Sensors, 26(4): 1152.",
    "Nohl, Karsten., dan Starbug Plotz. 2008. Mifare Classic: Completely Broken. Berlin: Chaos Communication Congress.",
    "Kusuma, Hollanda Arief., M. Fadzil Hanafi., Tonny Suhendra., dan Nadya Oktaviani. 2024. Testing the Range and Analysis of WSN LoRa SX1278 Parameters in Coastal Areas. TELKA: Jurnal Telekomunikasi, Elektronika, Komputasi, dan Kontrol, 10(2): 168-177.",
    "Jorke, Patrick., Sebastian Bocker., Fabian Liedmann., dan Christian Wietfeld. 2017. Urban Channel Models for Smart City IoT-Networks Based on Empirical Measurements of LoRa-Links at 433 and 868 MHz. Dortmund: IEEE 28th Annual International Symposium on Personal, Indoor, and Mobile Radio Communications (PIMRC).",
    "Zhang, Zhao., Bo Zhang., dan Xin Zhang. 2020. Performance Research of LoRa at High Transmission Rate. Journal of Physics: Conference Series, 1544(1): 012177.",
    "Wiyadi, Eko., Raden Nur Setiadi., dan Lalu Umar. 2020. Effect of Vegetation Profile and Air Data Rate on Packet Loss Performance of LoRa E32-30dBm 433 MHz as a Wireless Data Transmission. Journal of Physics: Conference Series, 1655(1): 012015.",
]
for i, r in enumerate(refs, 1):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.left_indent = Cm(0.8)
    p.paragraph_format.first_line_indent = Cm(-0.8)
    run = p.add_run(f"[{i}] ")
    run.font.size = Pt(12)
    run.font.bold = True
    run.font.name = FONT
    r2 = p.add_run(r)
    r2.font.size = Pt(12)
    r2.font.name = FONT
    r2.font.color.rgb = INK

para(doc,
     "Referensi situs (tanggal akses 14 Desember 2026):",
     size=12, bold=True, before=8, after=4)
sites = [
    ("Kementerian Komunikasi dan Informatika. 2023. Peraturan Menteri Nomor 2 Tahun 2023 tentang Penggunaan Spektrum Frekuensi Radio Berdasarkan Izin Kelas.",
     "https://jdih.komdigi.go.id/produk_hukum/unduh/id/862"),
    ("Direktorat Jenderal SDPPI. 2024. Keputusan Menteri tentang Standar Teknis Perangkat LPWAN Nonseluler.",
     "https://www.postel.go.id/downloads/39/20250208100940-kepmen_2024-05_standar_teknis_perangkat_LPWAN.pdf"),
]
for name, url in sites:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.left_indent = Cm(0.8)
    p.paragraph_format.first_line_indent = Cm(-0.8)
    r = p.add_run(f"{name} {url} [14/12/2026]")
    r.font.size = Pt(12)
    r.font.name = FONT
    r.font.color.rgb = INK

doc.save("STUDI-KASUS.docx")
print("OK STUDI-KASUS.docx")
