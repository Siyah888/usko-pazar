import sys
import re
import math
import time
import sqlite3
import threading
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox

import numpy as np
import cv2
import mss
import easyocr
from playwright.sync_api import sync_playwright

# ==============================================================================
# 1. VERİTABANI YÖNETİMİ
# ==============================================================================
DB_FILE = "ko_pazar_gecmisi.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS pazar_kayitlari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kaynak TEXT,
            server TEXT,
            kanal TEXT,
            item_adi TEXT,
            fiyat INTEGER,
            satici TEXT,
            x_koord INTEGER,
            y_koord INTEGER,
            tarih TEXT
        )
    """)
    conn.commit()
    conn.close()

def kayit_ekle(kayitlar):
    if not kayitlar:
        return
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    simdi = datetime.now().strftime("%Y-%m-%d %H:%M")
    for k in kayitlar:
        cur.execute("""
            INSERT INTO pazar_kayitlari (kaynak, server, kanal, item_adi, fiyat, satici, x_koord, y_koord, tarih)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            k["kaynak"], k["server"], k["kanal"], k["item_adi"],
            k["fiyat"], k["satici"], k["x"], k["y"], simdi
        ))
    conn.commit()
    conn.close()

def gecmis_istatistik_getir(server, item_arama):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("""
        SELECT MIN(fiyat), AVG(fiyat), MAX(fiyat), COUNT(*)
        FROM pazar_kayitlari
        WHERE server = ? AND LOWER(item_adi) LIKE ?
    """, (server, f"%{item_arama.lower()}%"))
    sonuc = cur.fetchone()
    conn.close()
    return sonuc

def gecmis_liste_getir(server, item_arama):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute("""
        SELECT tarih, kaynak, kanal, item_adi, fiyat, satici, x_koord, y_koord
        FROM pazar_kayitlari
        WHERE server = ? AND LOWER(item_adi) LIKE ?
        ORDER BY id DESC LIMIT 100
    """, (server, f"%{item_arama.lower()}%"))
    rows = cur.fetchall()
    conn.close()
    return rows

# ==============================================================================
# 2. WEB SCRAPER MOTORU (Sistemdeki Chrome/Edge Kullanır)
# ==============================================================================
def fiyat_temizle(metin):
    rakamlar = re.sub(r"[^\d]", "", str(metin))
    return int(rakamlar) if rakamlar else 0

def koordinat_ayikla(metin):
    eslesme = re.search(r"(\d{2,4})\s*[,/\-\s]\s*(\d{2,4})", str(metin))
    if eslesme:
        return int(eslesme.group(1)), int(eslesme.group(2))
    return 0, 0

def tarayici_ac(p):
    # Bilgisayarda Chrome varsa onu, yoksa Edge'i kullanır
    for kanal in ["chrome", "msedge"]:
        try:
            return p.chromium.launch(channel=kanal, headless=True)
        except Exception:
            continue
    return p.chromium.launch(headless=True)

def sitelerden_veri_cek(server_adi, item_adi, durum_callback):
    sonuclar = []
    arama_kucuk = item_adi.strip().lower()

    with sync_playwright() as p:
        browser = tarayici_ac(p)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        # --- KAYNAK 1: EnUcuzGB Canlı Pazar ---
        try:
            durum_callback("EnUcuzGB taranıyor...")
            page.goto("https://www.enucuzgb.com/canlipazar", timeout=25000, wait_until="networkidle")
            page.wait_for_timeout(2000)

            try:
                server_el = page.locator(f"text=/{server_adi}/i").first
                if server_el.is_visible():
                    server_el.click()
                    page.wait_for_timeout(1000)
            except Exception:
                pass

            try:
                search_input = page.locator("input[type='text'], input[type='search']").first
                if search_input.is_visible():
                    search_input.fill(item_adi)
                    page.wait_for_timeout(1500)
            except Exception:
                pass

            satirlar = page.locator("table tbody tr").all()
            for tr in satirlar:
                hucreler = [td.inner_text().strip() for td in tr.locator("td").all()]
                satir_tam = " | ".join(hucreler)
                if arama_kucuk in satir_tam.lower():
                    fiyat, kanal, x, y, bulunan_item = 0, "-", 0, 0, item_adi
                    for h in hucreler:
                        if arama_kucuk in h.lower() and len(h) > len(bulunan_item) - 3:
                            bulunan_item = h.split("\n")[0]
                        if "coins" in h.lower() or "noah" in h.lower() or re.search(r"\d{1,3}(\.\d{3}){2,}", h):
                            f = fiyat_temizle(h)
                            if f > 1000:
                                fiyat = f
                        if re.search(r"(kanal|ch|camp|s\d|\d+)", h.lower()) and len(h) <= 12:
                            kanal = h
                        kx, ky = koordinat_ayikla(h)
                        if kx > 0 and ky > 0:
                            x, y = kx, ky

                    if fiyat > 0:
                        sonuclar.append({
                            "kaynak": "EnUcuzGB", "server": server_adi, "kanal": kanal,
                            "item_adi": bulunan_item, "fiyat": fiyat, "satici": "-", "x": x, "y": y
                        })
        except Exception as e:
            durum_callback(f"EnUcuzGB uyarı: {str(e)[:40]}")

        # --- KAYNAK 2: UskoPazar ---
        try:
            durum_callback("UskoPazar taranıyor...")
            page.goto("https://www.uskopazar.com/", timeout=25000, wait_until="networkidle")
            page.wait_for_timeout(2000)

            try:
                srv_btn = page.locator(f"text=/{server_adi}/i").first
                if srv_btn.is_visible():
                    srv_btn.click()
                    page.wait_for_timeout(1000)
            except Exception:
                pass

            try:
                inp = page.locator("input[type='text'], input[type='search']").first
                if inp.is_visible():
                    inp.fill(item_adi)
                    page.wait_for_timeout(1500)
            except Exception:
                pass

            satirlar = page.locator("table tbody tr").all()
            for tr in satirlar:
                hucreler = [td.inner_text().strip() for td in tr.locator("td").all()]
                satir_tam = " | ".join(hucreler)
                if arama_kucuk in satir_tam.lower():
                    fiyat, kanal, x, y, bulunan_item = 0, "-", 0, 0, item_adi
                    for h in hucreler:
                        if arama_kucuk in h.lower():
                            bulunan_item = h.split("\n")[0]
                        if re.search(r"\d{1,3}(\.\d{3}){2,}", h) or "coins" in h.lower():
                            f = fiyat_temizle(h)
                            if f > 1000:
                                fiyat = f
                        if len(h) <= 10 and any(c.isdigit() for c in h) and "," not in h:
                            kanal = h
                        kx, ky = koordinat_ayikla(h)
                        if kx > 0 and ky > 0:
                            x, y = kx, ky

                    if fiyat > 0:
                        sonuclar.append({
                            "kaynak": "UskoPazar", "server": server_adi, "kanal": kanal,
                            "item_adi": bulunan_item, "fiyat": fiyat, "satici": "-", "x": x, "y": y
                        })
        except Exception as e:
            durum_callback(f"UskoPazar uyarı: {str(e)[:40]}")

        browser.close()

    sonuclar.sort(key=lambda item: item["fiyat"])
    return sonuclar

# ==============================================================================
# 3. EKRAN OKUYUCU (OCR) & ŞEFFAF PUSULA KUTUCUĞU
# ==============================================================================
class PusulaOverlay(tk.Toplevel):
    def __init__(self, master, hedef_item, hedef_kanal, hedef_x, hedef_y, ocr_bolge):
        super().__init__(master)
        self.hedef_item = hedef_item
        self.hedef_kanal = hedef_kanal
        self.hedef_x = hedef_x
        self.hedef_y = hedef_y
        self.ocr_bolge = ocr_bolge
        self.calisiyor = True

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.88)
        self.configure(bg="#121417")
        self.geometry("230x250+1650+80")

        self.bind("<Button-1>", self.surukle_basla)
        self.bind("<B1-Motion>", self.surukle_hareket)

        ust_bar = tk.Frame(self, bg="#1e2229")
        ust_bar.pack(fill="x")
        tk.Label(ust_bar, text="PAZAR PUSULASI", fg="#00e676", bg="#1e2229", font=("Segoe UI", 9, "bold")).pack(side="left", padx=8, pady=3)
        tk.Button(ust_bar, text="X", command=self.kapat, bg="#d32f2f", fg="white", bd=0, padx=6, font=("Segoe UI", 8, "bold")).pack(side="right")

        self.lbl_hedef = tk.Label(
            self,
            text=f"{hedef_item[:24]}\nKanal: {hedef_kanal} | Hedef: ({hedef_x}, {hedef_y})",
            fg="#e0e0e0", bg="#121417", font=("Segoe UI", 8)
        )
        self.lbl_hedef.pack(pady=(4, 0))

        self.canvas = tk.Canvas(self, width=140, height=140, bg="#121417", highlightthickness=0)
        self.canvas.pack()

        self.lbl_durum = tk.Label(
            self, text="Sol üst koordinat okunuyor...",
            fg="#ffca28", bg="#121417", font=("Segoe UI", 9, "bold")
        )
        self.lbl_durum.pack(pady=(0, 6))

        self.ok_ciz(0)
        self.reader = None
        threading.Thread(target=self.ocr_dongusu, daemon=True).start()

    def surukle_basla(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def surukle_hareket(self, event):
        x = self.winfo_x() - self._drag_x + event.x
        y = self.winfo_y() - self._drag_y + event.y
        self.geometry(f"+{x}+{y}")

    def ok_ciz(self, aci_derece):
        self.canvas.delete("all")
        cx, cy, r = 70, 70, 55
        self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#37474f", width=2)
        self.canvas.create_text(cx, cy - r + 10, text="K", fill="#78909c", font=("Segoe UI", 7, "bold"))

        rad = math.radians(aci_derece)
        ux = cx + (r - 12) * math.cos(rad)
        uy = cy - (r - 12) * math.sin(rad)

        self.canvas.create_line(cx, cy, ux, uy, fill="#00e676", width=4, arrow=tk.LAST, arrowshape=(14, 16, 6))
        self.canvas.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill="#ffffff", outline="")

    def ocr_dongusu(self):
        try:
            self.reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        except Exception as e:
            self.lbl_durum.config(text=f"OCR Hatası: {e}")
            return

        with mss.mss() as sct:
            while self.calisiyor:
                try:
                    ekran = np.array(sct.grab(self.ocr_bolge))
                    gri = cv2.cvtColor(ekran, cv2.COLOR_BGRA2GRAY)
                    buyuk = cv2.resize(gri, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                    _, thresh = cv2.threshold(buyuk, 150, 255, cv2.THRESH_BINARY)

                    sonuc = self.reader.readtext(thresh, detail=0, allowlist="0123456789, ")
                    tam_metin = " ".join(sonuc)
                    mx, my = koordinat_ayikla(tam_metin)

                    if mx > 0 and my > 0:
                        dx = self.hedef_x - mx
                        dy = self.hedef_y - my
                        mesafe = round(math.hypot(dx, dy), 1)
                        aci = math.degrees(math.atan2(dy, dx))

                        if mesafe <= 5:
                            self.after(0, lambda: self.lbl_durum.config(
                                text=f"HEDEFE ULAŞTIN! ({mx}, {my})", fg="#00e676"
                            ))
                        else:
                            self.after(0, lambda m=mx, n=my, d=mesafe, a=aci: (
                                self.ok_ciz(a),
                                self.lbl_durum.config(text=f"Konum: ({m}, {n}) | {d}m", fg="#ffca28")
                            ))
                    else:
                        self.after(0, lambda: self.lbl_durum.config(
                            text="Koordinat bekleniyor...", fg="#90a4ae"
                        ))
                except Exception:
                    pass
                time.sleep(0.6)

    def kapat(self):
        self.calisiyor = False
        self.destroy()

# ==============================================================================
# 4. ANA UYGULAMA ARAYÜZÜ
# ==============================================================================
class PazarTakipUygulamasi:
    def __init__(self, root):
        self.root = root
        self.root.title("USKO Canlı Pazar Takip & Pusula Botu")
        self.root.geometry("920x620")
        self.root.configure(bg="#181a1f")

        init_db()
        self.overlay_pencere = None
        self.arayuz_kur()

    def arayuz_kur(self):
        stil = ttk.Style()
        stil.theme_use("clam")
        stil.configure("Treeview", background="#21252b", foreground="#abb2bf", fieldbackground="#21252b", rowheight=26)
        stil.configure("Treeview.Heading", background="#282c34", foreground="#61afef", font=("Segoe UI", 9, "bold"))

        ust_panel = tk.Frame(self.root, bg="#21252b", pady=10, padx=12)
        ust_panel.pack(fill="x")

        tk.Label(ust_panel, text="Sunucu:", fg="white", bg="#21252b", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, padx=4)
        self.server_var = tk.StringVar(value="Agartha")
        servers = ["Agartha", "Pandora", "Felis", "Zero", "Dryads", "Destan", "Minark", "Oreads"]
        ttk.Combobox(ust_panel, textvariable=self.server_var, values=servers, width=12, state="readonly").grid(row=0, column=1, padx=4)

        tk.Label(ust_panel, text="Item Adı:", fg="white", bg="#21252b", font=("Segoe UI", 9, "bold")).grid(row=0, column=2, padx=4)
        self.item_entry = tk.Entry(ust_panel, width=28, bg="#2c313a", fg="white", insertbackground="white", font=("Segoe UI", 10))
        self.item_entry.insert(0, "Raptor")
        self.item_entry.grid(row=0, column=3, padx=4)

        self.ara_btn = tk.Button(
            ust_panel, text="En Ucuzları Ara & Kaydet", command=self.arama_baslat,
            bg="#2e7d32", fg="white", font=("Segoe UI", 9, "bold"), padx=12, pady=4, bd=0
        )
        self.ara_btn.grid(row=0, column=4, padx=6)

        self.pusula_btn = tk.Button(
            ust_panel, text="Seçili Pazara Pusula Aç", command=self.pusula_ac,
            bg="#1565c0", fg="white", font=("Segoe UI", 9, "bold"), padx=12, pady=4, bd=0
        )
        self.pusula_btn.grid(row=0, column=5, padx=6)

        ocr_bar = tk.Frame(self.root, bg="#181a1f", pady=6, padx=12)
        ocr_bar.pack(fill="x")
        tk.Label(ocr_bar, text="Sol Üst Koordinat Okuma Alanı (Piksel) ->", fg="#90a4ae", bg="#181a1f", font=("Segoe UI", 8)).pack(side="left")

        self.ocr_x = self._kucuk_input(ocr_bar, "Sol:", "15")
        self.ocr_y = self._kucuk_input(ocr_bar, "Üst:", "35")
        self.ocr_w = self._kucuk_input(ocr_bar, "Genişlik:", "140")
        self.ocr_h = self._kucuk_input(ocr_bar, "Yükseklik:", "35")

        self.istatistik_lbl = tk.Label(
            self.root, text="Geçmiş Fiyat Analizi: Arama bekleniyor...",
            fg="#e5c07b", bg="#181a1f", font=("Segoe UI", 9, "bold"), anchor="w", padx=12
        )
        self.istatistik_lbl.pack(fill="x", pady=(2, 6))

        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        tab_canli = tk.Frame(notebook, bg="#181a1f")
        notebook.add(tab_canli, text="Canlı En Ucuz Pazarlar")

        kolonlar = ("kaynak", "server", "kanal", "item", "fiyat", "koordinat")
        self.tree_canli = ttk.Treeview(tab_canli, columns=kolonlar, show="headings")
        for k, baslik, w in zip(kolonlar, ["Site", "Server", "Kanal / Camp", "Item Adı", "Fiyat (Coins)", "Koordinat (X, Y)"], [95, 90, 110, 260, 150, 130]):
            self.tree_canli.heading(k, text=baslik)
            self.tree_canli.column(k, width=w, anchor="center" if k != "item" else "w")
        self.tree_canli.pack(fill="both", expand=True)

        tab_gecmis = tk.Frame(notebook, bg="#181a1f")
        notebook.add(tab_gecmis, text="Geçmiş Fiyat Arşivi (SQLite)")

        g_kolonlar = ("tarih", "kaynak", "kanal", "item", "fiyat", "koordinat")
        self.tree_gecmis = ttk.Treeview(tab_gecmis, columns=g_kolonlar, show="headings")
        for k, baslik in zip(g_kolonlar, ["Tarih", "Site", "Kanal", "Item Adı", "Fiyat", "Koordinat"]):
            self.tree_gecmis.heading(k, text=baslik)
        self.tree_gecmis.pack(fill="both", expand=True)

        self.durum_lbl = tk.Label(self.root, text="Hazır.", fg="#98c379", bg="#21252b", anchor="w", padx=12, pady=4)
        self.durum_lbl.pack(fill="x")

    def _kucuk_input(self, parent, etiket, varsayilan):
        tk.Label(parent, text=etiket, fg="#abb2bf", bg="#181a1f", font=("Segoe UI", 8)).pack(side="left", padx=(8, 2))
        ent = tk.Entry(parent, width=5, bg="#2c313a", fg="white", bd=1)
        ent.insert(0, varsayilan)
        ent.pack(side="left")
        return ent

    def durum_guncelle(self, mesaj):
        self.root.after(0, lambda: self.durum_lbl.config(text=mesaj))

    def arama_baslat(self):
        server = self.server_var.get()
        item = self.item_entry.get().strip()
        if not item:
            messagebox.showwarning("Eksik Bilgi", "Lütfen aranacak item adını yazın.")
            return

        self.ara_btn.config(state="disabled")
        threading.Thread(target=self._arama_arkaplan, args=(server, item), daemon=True).start()

    def _arama_arkaplan(self, server, item):
        try:
            veriler = sitelerden_veri_cek(server, item, self.durum_guncelle)
            kayit_ekle(veriler)
            istatistik = gecmis_istatistik_getir(server, item)
            gecmis_satirlar = gecmis_liste_getir(server, item)

            self.root.after(0, lambda: self._sonuclari_yaz(veriler, istatistik, gecmis_satirlar))
        finally:
            self.root.after(0, lambda: self.ara_btn.config(state="normal"))

    def _sonuclari_yaz(self, veriler, istatistik, gecmis_satirlar):
        for i in self.tree_canli.get_children():
            self.tree_canli.delete(i)

        for v in veriler:
            fiyat_str = f"{v['fiyat']:,}".replace(",", ".")
            koord_str = f"{v['x']}, {v['y']}" if v['x'] > 0 else "Belirtilmemiş"
            self.tree_canli.insert("", "end", values=(
                v["kaynak"], v["server"], v["kanal"], v["item_adi"], fiyat_str, koord_str
            ))

        for i in self.tree_gecmis.get_children():
            self.tree_gecmis.delete(i)

        for g in gecmis_satirlar:
            f_str = f"{g[4]:,}".replace(",", ".")
            k_str = f"{g[6]}, {g[7]}"
            self.tree_gecmis.insert("", "end", values=(g[0], g[1], g[2], g[3], f_str, k_str))

        if istatistik and istatistik[0]:
            en_dusuk, ort, en_yuksek, adet = istatistik
            self.istatistik_lbl.config(
                text=f"Geçmiş ({adet} kayıt) -> En Düşük: {en_dusuk:,.0f} | Ortalama: {ort:,.0f} | En Yüksek: {en_yuksek:,.0f} Coins".replace(",", ".")
            )
        self.durum_guncelle(f"Tamamlandı: {len(veriler)} canlı ilan listelendi ve veritabanına kaydedildi.")

    def pusula_ac(self):
        secili = self.tree_canli.selection()
        if not secili:
            messagebox.showinfo("Seçim Yok", "Lütfen listeden gitmek istediğiniz pazara tıklayın.")
            return

        degerler = self.tree_canli.item(secili[0], "values")
        kanal, item_adi, koord_metin = degerler[2], degerler[3], degerler[5]

        hx, hy = koordinat_ayikla(koord_metin)
        if hx == 0 or hy == 0:
            messagebox.showwarning("Koordinat Yok", "Bu ilanda geçerli X, Y koordinatı bulunamadı.")
            return

        ocr_bolge = {
            "left": int(self.ocr_x.get()),
            "top": int(self.ocr_y.get()),
            "width": int(self.ocr_w.get()),
            "height": int(self.ocr_h.get())
        }

        if self.overlay_pencere and self.overlay_pencere.winfo_exists():
            self.overlay_pencere.kapat()

        self.overlay_pencere = PusulaOverlay(self.root, item_adi, kanal, hx, hy, ocr_bolge)

if __name__ == "__main__":
    root = tk.Tk()
    app = PazarTakipUygulamasi(root)
    root.mainloop()