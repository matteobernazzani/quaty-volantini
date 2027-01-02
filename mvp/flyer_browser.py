"""Quaty – scarica un volantino da un sito che lo mostra solo nel browser (visualizzatori sfogliabili, pagine fatte con JavaScript).
Con --pdf invece del link: scarica il PDF caricato dall'Admin nello spazio privato "flyers" di Supabase e ne salva
pagine e testo (funzione da_pdf). Usato dal processo "Carica volantino" (.github/workflows/flyer-browser.yml), solo avvio manuale o pianificato dall'Admin.

  python3 flyer_browser.py --url "<link> [<link> ...]" [--chain arcaplanet] [--max 60]

Per ogni link:
  1. apre la pagina in Chromium (Playwright), accetta il banner dei cookie se c'è;
  2. raccoglie: PDF del volantino (se il sito ne scarica uno), immagini grandi delle pagine (anche dentro i riquadri incorporati),
     testo visibile (per i siti che scrivono le offerte in HTML);
  3. sfoglia il volantino (pulsante "avanti" o freccia →) finché compaiono pagine nuove, al massimo --max volte;
  4. salva in mvp/anteprime/<catena>-<AAAA-MM-GG>/: volantino.pdf, pNN.jpg (pagine), sNN.jpg (schermate, solo se mancano
     le immagini delle pagine), testo.txt, info.json.
Ricette per sito (scelte dal link finale, dopo i reindirizzamenti, anche da share.google):
  - volantinopiu.com (Ipercoop): il PDF del volantino è scritto nella pagina → scaricato direttamente, niente browser;
  - kimbino.it (Penny): immagini delle pagine, scorrendo verso il basso; pubblicità di altre catene esclusa;
  - scontrinofelice.it (anteprime del cartaceo, es. Esselunga): script previews.py;
  - siti che chiedono il luogo (Lidl): --luogo, o il luogo della catena in chains/flyer-sources.json, scritto nel campo
    di ricerca del punto vendita, poi primo risultato; il PDF viene preso anche dalle risposte JSON del visualizzatore (pdfUrl);
  - tutti gli altri: browser come sopra.
Con un PDF le pagine pNN.jpg e testo.txt vengono dal PDF (più nitide, con il testo per i controlli dei prezzi).
Con --trova "<Catena>, <Catena>" cerca da solo i volantini in corso dalla pagina della catena in chains/flyer-sources.json
e scarica solo quelli nuovi: salta i link già presenti sul ramo anteprime (info.json) o già caricati in data/*.json (campo source).
Prima prova a leggere la pagina della catena senza browser (molto più veloce); il browser serve solo se lì non trova link.
Il riepilogo di ogni ricerca va in mvp/anteprime/trova-<AAAA-MM-GG>/<catena>.json (trovati, nuovi, già noti, scaricati).
Con --solo-cerca cerca soltanto (il processo poi scarica ogni volantino nuovo in un lavoro parallelo a parte).
Con --fino <secondi> non inizia nuovi scaricamenti dopo quel tempo (il processo li segna come "rimandati").
Con --mode website|official|preview sceglie come trovare il volantino (vedi flyer_modes.py); senza --mode usa per ogni catena la
modalità predefinita: la più sicura tra quelle riuscite all'ultimo tentativo (mode-history.json sul ramo anteprime).
Le immagini servono solo a leggere i prezzi: non vengono pubblicate su quaty.app.
"""
import argparse, hashlib, io, json, os, re, shutil, subprocess, time, urllib.parse, unicodedata
from datetime import date, timedelta
from pathlib import Path

import flyer_modes as FM

ROOT = Path(__file__).parent / "anteprime"
FONTI = Path(__file__).parent / "chains" / "flyer-sources.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
LUOGO_IN = ["input[placeholder*='CAP' i]", "input[placeholder*='citt' i]", "input[placeholder*='indirizzo' i]", "input[placeholder*='punto vendita' i]",
            "input[placeholder*='negozio' i]", "input[placeholder*='filial' i]", "input[aria-label*='cerca' i]", "input[type='search']",
            "input[aria-label*='indirizzo' i]", "input[name*='address' i]", "input[name*='search' i]", "input[type='text']"]
LUOGO_APRI = ["button:has-text('punto vendita')", "a:has-text('punto vendita')", "button:has-text('Scegli il negozio')", "button:has-text('Seleziona')",
              "button:has-text('Cambia')", "a:has-text('Seleziona')"]
LUOGO_SCELTA = [".pac-item", "[role='option']", "[class*='suggest' i] li", "[class*='autocomplete' i] li", "[class*='result' i] li", "ul[class*='store' i] li",
                "[class*='store' i] [class*='item' i]"]
LUOGO_OK = ["button:has-text('Seleziona questo')", "button:has-text('Scegli')", "button:has-text('Seleziona')", "button:has-text('Conferma')",
            "button:has-text('Vai al volantino')", "button:has-text('Imposta')", "a:has-text('Sfoglia')"]


# siti da cui non si scarica nulla: i loro Termini vietano la copia automatica (decisioni di Matteo del 22, 29 e 30/12/2026)
BLOCKED_SITES = ("confrontavolantini.com", "anteprimavolantino.it", "centrovolantini.it", "doveconviene.it", "shopfully.cloud",
                 "euronics.it", "unieuro.it", "leroymerlin.it")   # ShopFully: Termini 2.1, solo uso personale e non commerciale


def blocked(u):
    h = urllib.parse.urlsplit(u if "://" in u else "https://" + u).netloc.lower().split(":")[0]
    return any(h == x or h.endswith("." + x) for x in BLOCKED_SITES)

INIZIO = time.time()
SFOGLIO_MAX = 300    # secondi al massimo per sfogliare un volantino nel browser
FINO = None          # secondi dall'inizio dopo i quali non si iniziano nuovi scaricamenti (--fino)


def chiave_link(u):
    """stesso volantino anche con parametri diversi (?shem=…, #pagina): dominio senza www + percorso"""
    s = urllib.parse.urlsplit((u or "").strip())
    path = re.sub(r"(?:/view/flyer)?/page/\d+/?$", "", s.path).rstrip("/")     # Lidl: …/view/flyer/page/1 = stesso volantino
    path = re.sub(r"(/promozioni/[^/]+)/pdf$", r"\1", path)                    # Famila: …/promozioni/<nome>/pdf = stesso volantino
    # VolantinoPiù: lo stesso volantino è volantino3007300pv9.html (pagina) o redirect30073.html (scheda del negozio), in ogni negozio
    m = re.match(r"^/(?:redirect(\d+)|volantino(\d+)00(?:pv\d+)?)\.html$", s.path) if "volantinopiu" in s.netloc else None
    if m:
        return f"volantinopiu/volantino{m.group(1) or m.group(2)}"
    q = urllib.parse.parse_qs(s.query)                                         # id del volantino nei parametri (es. Il Gigante: ?flyer-id=…)
    ids = "".join(f"?{k}={q[k][0]}" for k in ("flyer-id", "flyerId", "flyer_id") if k in q)
    return (s.netloc.lower().removeprefix("www.") + path + ids).lower()


def now_utc():
    """data e ora esatta dello scaricamento, per l'archivio delle prove (flyer_archive.py)"""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def noti():
    """link dei volantini già scaricati (ramo anteprime: info.json) o già caricati (data/*.json: source)"""
    k = set()
    for f in (Path(__file__).parent / "data").glob("*.json"):
        try:
            d = json.loads(f.read_text())                 # "sources": altri link quando un file unisce più promozioni
            for u in [d.get("source")] + list(d.get("sources") or []):
                k.add(chiave_link(u or ""))
        except Exception:
            pass
    gia = Path(__file__).parent / "chains" / "noti.txt"   # solo nel repository pubblico: riferimenti esportati da esporta_pubblico.py
    if gia.exists():
        k |= set(gia.read_text().split("\n"))
    for f in ROOT.glob("*/info.json"):                    # anteprime già presenti nella cartella
        try:
            k |= chiavi_info(json.loads(f.read_text()))
        except Exception:
            pass
    try:                                                  # anteprime sul ramo (git fetch origin anteprime:refs/remotes/origin/anteprime)
        radice = str(Path(__file__).resolve().parent.parent)
        ls = subprocess.run(["git", "ls-tree", "-r", "--full-tree", "--name-only", "origin/anteprime", "mvp/anteprime"],
                            capture_output=True, text=True, timeout=60, cwd=radice).stdout.split()
        for n in [x for x in ls if x.endswith("/info.json")]:
            k |= chiavi_info(json.loads(subprocess.run(["git", "show", f"origin/anteprime:{n}"], capture_output=True, text=True, timeout=60, cwd=radice).stdout or "{}"))
    except Exception as e:
        print("  ramo anteprime non letto:", e)
    k.discard("")
    return k


def chiave_titolo(t):
    return "titolo:" + re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def chiavi_info(d):
    """chiavi di un'anteprima: link e PDF; per scontrinofelice il link è sempre lo stesso ogni settimana, vale il titolo (con le date)"""
    k = {"sha1:" + d["sha1"]} if d.get("sha1") else set()
    if re.search(r"scontrinofelice|confrontavolantini", d.get("url") or ""):
        return k | {chiave_titolo(d.get("title") or d.get("titolo"))}
    return k | {chiave_link(d.get("url")), chiave_link(d.get("pdf"))}


def chiave_volantino(l, f):
    """chiave con cui riconoscere un link trovato: per scontrinofelice il titolo della pagina (contiene le date);
    per un PDF a indirizzo fisso (es. MD .../presente/volantini/.../volantino.pdf) l'impronta del contenuto"""
    if l in f.get("pdf_fissi", []):
        try:
            _, b = http(l, binary=True)
            return "sha1:" + hashlib.sha1(b).hexdigest()
        except Exception:
            return chiave_link(l)
    if re.search(r"scontrinofelice", l):
        try:
            _, page = http(l)
            return chiave_titolo(html_unescape((re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, ""])[1]).strip())
        except Exception:
            return chiave_link(l)
    return chiave_link(l)


def tempo_scaduto():
    return FINO is not None and time.time() - INIZIO > FINO


def fonti():
    try:
        return {k: v for k, v in json.loads(FONTI.read_text()).items() if not k.startswith("_")}
    except Exception:
        return {}


def fonte_per(url="", catena=""):
    """voce di chains/flyer-sources.json per nome della catena o per dominio del link"""
    dom = urllib.parse.urlsplit(url).netloc.lower()
    meglio, lung = (None, {}), 0
    for nome, f in fonti().items():
        if catena and slug(nome) == slug(catena):
            return nome, f
        for d in f.get("domini", []):                 # dominio più specifico (pam.volantinopiu.com prima di volantinopiu.com)
            if dom and d in dom and len(d) > lung:
                meglio, lung = (nome, f), len(d)
    return meglio


def http(url, binary=False):
    if blocked(url):
        raise RuntimeError("sito escluso: i suoi Termini vietano la copia automatica")
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9"})
    with urllib.request.urlopen(req, timeout=120) as r:
        b = r.read()
        return r.geturl(), (b if binary else b.decode("utf-8", "replace"))


def cartella(catena):
    """mvp/anteprime/<catena>-<AAAA-MM-GG>-tNN: tNN = numero del volantino scaricato quel giorno per la catena (t01, t02…)"""
    n = 1
    while (cart := ROOT / f"{slug(catena)}-{date.today().isoformat()}-t{n:02d}").exists() and any(cart.iterdir()):
        n += 1
    cart.mkdir(parents=True, exist_ok=True)
    return cart


def salva_pdf(b, cart):
    """PDF → pNN.jpg (110 dpi) e testo.txt nella cartella; restituisce il numero di pagine e di caratteri"""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    doc = fitz.open(stream=b, filetype="pdf")             # se il PDF non si apre le immagini già salvate restano
    for f in cart.glob("p[0-9]*.jpg"):
        f.unlink()
    testi = []
    for i, pg in enumerate(doc, 1):
        pg.get_pixmap(dpi=110).save(str(cart / f"p{i:02d}.jpg"), jpg_quality=85)
        testi.append(f"--- pagina {i} ---\n" + pg.get_text())
    (cart / "testo.txt").write_text("\n".join(testi)[:600_000] + "\n")
    return len(doc), sum(len(x) for x in testi)


def da_volantinopiu(url, page, catena, conosciuti=None):
    """VolantinoPiù (es. ipercoop.volantinopiu.com/volantino30073pv9.html): il PDF è scritto nella pagina"""
    m = re.search(r"""https?://resources(?:piu)?\.volantinopiu\.it/flyer/[\d/]+/[0-9a-f]{16,}\.pdf[^"'\s<>]*""", page)
    if not m:
        return None
    pdf_url = html_unescape(m.group(0))
    if conosciuti and chiave_link(pdf_url) in conosciuti:
        print(f"{url}: PDF già caricato ({pdf_url.split('?')[0]}), salto"); return {"gia": True}
    catena = catena or urllib.parse.urlsplit(url).netloc.split(".")[0]
    meta = lambda k: html_unescape((re.search(r'<meta[^>]+property="og:%s"[^>]+content="([^"]*)"' % k, page) or [None, ""])[1])
    titolo = " – ".join(x for x in (meta("title"), meta("description")) if x)
    d = re.search(r"[Dd]al\s+(\d{2})/(\d{2})/(\d{4})\s+al\s+(\d{2})/(\d{2})/(\d{4})", page)
    _, b = http(pdf_url, binary=True)
    cart = cartella(catena)
    (cart / "volantino.pdf").write_bytes(b)
    n, car = salva_pdf(b, cart)
    info = {"url": url, "title": titolo, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": pdf_url, "pages": n,
            "text_chars": car, "recipe": "volantinopiu",
            "from": f"{d[3]}-{d[2]}-{d[1]}" if d else None, "to": f"{d[6]}-{d[5]}-{d[4]}" if d else None}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: VolantinoPiù, PDF {len(b) // 1024} KB, {n} pagine, {car} caratteri · {titolo} · {info['from']} → {info['to']}")
    return info


def html_unescape(s):
    import html
    return html.unescape(s or "")


def imposta_luogo(pg, luogo, cart):
    """scrive il luogo nel campo di ricerca del punto vendita e sceglie il primo risultato (Lidl, Ipercoop…)"""
    def primo(sel_list, azione):
        for fr in [pg] + [f for f in pg.frames if f != pg.main_frame]:
            for s in sel_list:
                try:
                    el = fr.locator(s).first
                    if el.is_visible(timeout=400):
                        azione(el); return True
                except Exception:
                    pass
        return False
    trovato = primo(LUOGO_IN, lambda el: None)
    if not trovato:
        primo(LUOGO_APRI, lambda el: el.click(timeout=3000)); time.sleep(2.5)
    ok = primo(LUOGO_IN, lambda el: (el.click(timeout=2000), el.fill(luogo, timeout=3000)))
    if ok:
        time.sleep(3.5)
        if not primo(LUOGO_SCELTA, lambda el: el.click(timeout=3000)):
            try:
                pg.keyboard.press("ArrowDown"); pg.keyboard.press("Enter")
            except Exception:
                pass
        time.sleep(3)
        primo(LUOGO_OK, lambda el: el.click(timeout=3000)); time.sleep(4)
    try:
        pg.screenshot(path=str(cart / "luogo.jpg"), type="jpeg", quality=70)
    except Exception:
        pass
    print(f"  luogo «{luogo}»: {'impostato' if ok else 'campo di ricerca non trovato (vedi luogo.jpg)'}")
    return ok
COOKIE = ["#onetrust-accept-btn-handler", "#didomi-notice-agree-button", "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
          "button:has-text('Accetta tutti')", "button:has-text('Accetta tutto')", "button:has-text('Accetto')", "button:has-text('Accetta')",
          "button:has-text('Consenti tutti')", "button:has-text('Accept all')", "button:has-text('Accept')", "a:has-text('Accetta')"]
AVANTI = ["[aria-label*='next' i]", "[aria-label*='successiv' i]", "[aria-label*='avanti' i]", "[title*='next' i]", "[title*='successiv' i]",
          "[title*='avanti' i]", "[class*='next' i]:visible", "[class*='arrow-right' i]:visible", "button:has-text('›')", "button:has-text('>')"]


def premi(pg, ctx, testo, pdf):
    """preme il pulsante con quel testo, anche dentro i riquadri; un PDF scaricato come file finisce in pdf (quelli aperti nel browser li vede on_resp)"""
    scaricati = []
    pg.on("download", scaricati.append)
    ctx.on("page", lambda nuova: nuova.on("download", scaricati.append))
    premuto = False
    for fr in pg.frames:
        for s in (f"text=/^\\s*{re.escape(testo)}\\s*$/", f"[title='{testo}' i]", f"[aria-label='{testo}' i]"):
            try:
                for el in fr.locator(s).all():
                    if el.is_visible():
                        el.click(timeout=3000); premuto = True; break
            except Exception as e:
                print(f"  «{testo}» non premuto: {str(e).splitlines()[0]}")
            if premuto:
                break
        if premuto:
            print(f"  premuto «{testo}» in {fr.url[:120]}"); break
    if not premuto:
        print(f"  pulsante «{testo}» non trovato; riquadri: {[x.url[:120] for x in pg.frames]}"); return
    for _ in range(30):
        pg.wait_for_timeout(1500)                       # time.sleep fermerebbe gli eventi del browser
        if pdf or scaricati:
            break
    for d in scaricati:
        try:
            b = Path(d.path()).read_bytes()
            if b[:5] == b"%PDF-" and len(b) > 100_000:
                pdf["url"], pdf["b"] = d.url, b; return
        except Exception as e:
            print("  file non scaricato:", e)
    print(f"  dopo il clic: PDF {'sì' if pdf else 'no'}, schede aperte {[x.url[:150] for x in ctx.pages]}")


def slug(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))   # Tigotà → tigota, NaturaSì → naturasi
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "volantino"


def chiave_img(u):
    """stessa immagine in dimensioni diverse → stessa chiave (toglie parametri e suffissi di dimensione)"""
    p = urllib.parse.urlsplit(u)
    path = re.sub(r"[-_@](\d{2,4})x(\d{2,4})(?=\.\w+$)", "", p.path)
    path = re.sub(r"/(w|h|s|width|size)[_=]?\d{2,4}/", "/", path)
    return p.netloc + path


def scarica(url, catena, massimo, luogo="", ignora_pdf=False):
    from playwright.sync_api import sync_playwright
    from PIL import Image
    catena = catena or slug(urllib.parse.urlsplit(url).netloc.replace("www.", "").split(".")[0])
    cart = cartella(catena)

    imgs, ordine, pdf, pdf_json = {}, [], {}, []

    def on_resp(r):
        try:
            ct = (r.headers.get("content-type") or "").lower()
            if ignora_pdf and ("pdf" in ct or "json" in ct):  # es. Sigma: il PDF del sito è solo la copertina, valgono le pagine sfogliate
                return
            if "pdf" in ct and r.status == 206:           # PDF servito a pezzi (Famila): si riscarica intero più sotto
                if not pdf_json:
                    pdf_json.append(r.url)
                return
            if "pdf" in ct and not pdf and not re.search(r"privacy|cookie|regolament|condizion|termini", r.url, re.I):
                b = r.body()
                if len(b) > 100_000:
                    pdf["url"], pdf["b"] = r.url, b
            elif "json" in ct and not pdf_json:          # visualizzatori che danno il PDF in un JSON (Lidl: pdfUrl)
                m = re.search(r'"(?:pdfUrl|pdf_url|downloadUrl|pdf)"\s*:\s*"(https?:[^"]+?\.pdf[^"]*)"', r.text())
                if m:
                    pdf_json.append(m.group(1).replace("\\/", "/"))
            elif ct.startswith("image/") and not ct.endswith(("svg+xml", "gif", "x-icon")):
                b = r.body()
                if len(b) < 40_000:
                    return
                k = chiave_img(r.url)
                if k not in imgs:
                    ordine.append(k)
                if k not in imgs or len(b) > len(imgs[k][1]):
                    imgs[k] = (r.url, b)
        except Exception:
            pass

    shots, testi = [], []
    with sync_playwright() as p:
        br = p.chromium.launch()
        ctx = br.new_context(viewport={"width": 1400, "height": 1800}, locale="it-IT", device_scale_factor=1,
                             user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
        ctx.on("response", on_resp)
        pg = ctx.new_page()
        pg.goto(url, wait_until="domcontentloaded", timeout=90_000)
        try:
            pg.wait_for_load_state("networkidle", timeout=30_000)
        except Exception:
            pass
        for fr in [pg] + list(pg.frames):          # banner dei cookie, anche dentro i riquadri
            for s in COOKIE:
                try:
                    el = fr.locator(s).first
                    if el.is_visible(timeout=500):
                        el.click(timeout=2000); time.sleep(1.5); break
                except Exception:
                    pass
        time.sleep(4)
        if luogo:
            imposta_luogo(pg, luogo, cart)
            try:
                pg.wait_for_load_state("networkidle", timeout=20_000)
            except Exception:
                pass
        # pulsanti del visualizzatore da premere per avere PDF o pagine ("clic": testi dei pulsanti, es. L'Isola dei Tesori: "PDF")
        for testo in fonte_per(url, catena)[1].get("clic") or []:
            if pdf:
                break
            premi(pg, ctx, testo, pdf)
        # link a PDF scritti nella pagina
        if not pdf and not ignora_pdf:
            for fr in pg.frames:
                try:
                    hs = [h for h in fr.eval_on_selector_all("a[href*='.pdf' i]", "els => els.map(e => e.href)")
                          if re.search(r"volantin|flyer|promo|offert|catalog", h, re.I) and not re.search(r"privacy|cookie|regolament", h, re.I)]
                    for h in hs[:3]:
                        r = ctx.request.get(h, timeout=60_000)
                        if r.ok and len(r.body()) > 100_000:
                            pdf["url"], pdf["b"] = h, r.body(); break
                except Exception:
                    pass
        if not pdf and pdf_json:
            try:
                r = ctx.request.get(pdf_json[0], timeout=120_000)
                if r.ok and len(r.body()) > 100_000:
                    pdf["url"], pdf["b"] = pdf_json[0], r.body()
            except Exception as e:
                print("  PDF del visualizzatore non scaricato:", e)
        # sfoglia (non serve se il PDF del volantino è già arrivato: pagine e testo vengono dal PDF)
        # si ferma quando la schermata non cambia più, oppure (siti con le immagini delle pagine) quando per 4 passi
        # non arrivano immagini nuove, e comunque dopo SFOGLIO_MAX secondi per volantino
        uguali, prima, n_img, ferme, t_sfoglio = 0, None, len(imgs), 0, time.time()
        solo_schermate = fonte_per(url, catena)[1].get("solo_schermate")   # es. Issuu: le immagini della pagina non sono le pagine del volantino
        for passo in range(0 if pdf else massimo + 1):
            png = pg.screenshot(full_page=False)
            h = hashlib.md5(png).hexdigest()
            if h != prima:
                shots.append(png)
            uguali = uguali + 1 if (h == prima) else 0
            prima = h
            ferme = ferme + 1 if len(imgs) == n_img else 0
            n_img = len(imgs)
            if uguali >= 2 or passo == massimo or (not solo_schermate and len(imgs) >= 3 and ferme >= 4) or time.time() - t_sfoglio > SFOGLIO_MAX:
                print(f"  sfogliate {passo} volte in {round(time.time() - t_sfoglio)} s, {len(imgs)} immagini")
                break
            mosso = False
            for fr in [pg] + [f for f in pg.frames if f != pg.main_frame]:
                for s in AVANTI:
                    try:
                        el = fr.locator(s).last
                        if el.is_visible(timeout=300) and el.is_enabled(timeout=300):
                            el.click(timeout=2000); mosso = True; break
                    except Exception:
                        pass
                if mosso:
                    break
            if not mosso:
                try:
                    pg.mouse.click(700, 900); pg.keyboard.press("ArrowRight")
                except Exception:
                    pass
            time.sleep(1.5)
            try:
                pg.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:
                pass
        for fr in pg.frames:
            try:
                t = fr.inner_text("body", timeout=5000).strip()
                if t:
                    testi.append(t)
            except Exception:
                pass
        titolo = pg.title()
        br.close()

    # pagine del volantino: immagini grandi con proporzioni da pagina
    pagine = []
    for k in ordine:
        u, b = imgs[k]
        try:
            im = Image.open(io.BytesIO(b)).convert("RGB")
        except Exception:
            continue
        if min(im.size) < 500 or not (0.45 <= im.width / im.height <= 2.2):
            continue
        pagine.append((u, im))
    # ordine delle pagine: numero nel nome del file (…/15893/7.webp) se c'è per tutte, altrimenti ordine di arrivo
    num = lambda u: (re.search(r"(?:^|[/_-])(\d{1,3})\.(?:webp|jpe?g|png|avif)$", urllib.parse.urlsplit(u).path, re.I) or [None, None])[1]
    if pagine and all(num(u) is not None for u, _ in pagine) and len({num(u) for u, _ in pagine}) == len(pagine):
        pagine.sort(key=lambda x: int(num(x[0])))
    salvate = []
    for i, (u, im) in enumerate(pagine, 1):
        if im.width > 1600:
            im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
        im.save(cart / f"p{i:02d}.jpg", quality=85, optimize=True)
        salvate.append(u)
    car_pdf = None
    if pdf:
        (cart / "volantino.pdf").write_bytes(pdf["b"])
        try:
            n_pdf, car_pdf = salva_pdf(pdf["b"], cart)      # pagine e testo dal PDF: più nitide delle immagini
            salvate = [pdf["url"]] * n_pdf
        except Exception as e:
            print("  PDF non leggibile:", e)
    sch = 0
    if len(salvate) < 3 and not pdf:                # niente immagini delle pagine: tengo le schermate
        for i, png in enumerate(shots, 1):
            Image.open(io.BytesIO(png)).convert("RGB").save(cart / f"s{i:02d}.jpg", quality=80, optimize=True)
            sch += 1
    if car_pdf is None:
        (cart / "testo.txt").write_text("\n\n----\n\n".join(testi)[:400_000] + "\n")
    info = {"url": url, "title": titolo, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": pdf.get("url"),
            "pages": len(salvate), "screenshots": sch, "images": salvate if not pdf else [], "luogo": luogo or None}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: PDF {'sì' if pdf else 'no'}, {len(salvate)} pagine, {sch} schermate, {sum(len(t) for t in testi)} caratteri di testo")
    return info


def da_pdf(percorso, catena):
    """PDF caricato dall'Admin nello spazio privato "flyers" di Supabase → pagine pNN.jpg (110 dpi) e testo.txt.
    Il PDF non entra nel repository e il processo lo cancella da Supabase a fine esecuzione."""
    import os, urllib.request
    cfg = json.loads((Path(__file__).parent / "public-config.json").read_text())
    base = cfg["waitlist"]["url"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_KEY"]
    req = urllib.request.Request(f"{base}/storage/v1/object/flyers/{urllib.parse.quote(percorso)}",
                                 headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        b = r.read()
    catena = catena or slug(Path(percorso).stem.split("_")[0])   # nome file: <catena>_<data>_<codice>.pdf
    cart = cartella(catena)
    n, car = salva_pdf(b, cart)
    info = {"pdf_supabase": f"flyers/{percorso}", "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pages": n,
            "byte_pdf": len(b), "text_chars": car}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"PDF {percorso} ({len(b) // 1024} KB) → {cart}: {n} pagine, {car} caratteri di testo")


def da_pdf_link(url, b, catena):
    """link che porta direttamente a un PDF (es. MD): pagine, testo e impronta del contenuto (sha1, per riconoscerlo dopo)"""
    cart = cartella(catena or "volantino")
    (cart / "volantino.pdf").write_bytes(b)
    n, car = salva_pdf(b, cart)
    info = {"url": url, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": url, "pages": n, "text_chars": car,
            "sha1": hashlib.sha1(b).hexdigest(), "recipe": "pdf"}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: PDF {len(b) // 1024} KB, {n} pagine, {car} caratteri")
    return info


def kimbino_interattivo(pg, url, catena):
    """volantino interattivo di Kimbino (es. speciali Euronics): niente immagini delle pagine, le offerte sono schede nella pagina, divise in
    ?category=pagina-N. Per ognuna si salvano il testo (testo.txt, "--- pagina N ---") e una schermata intera fino ai volantini consigliati."""
    from PIL import Image
    nomi = list(dict.fromkeys(re.findall(r"[?&]category=([\w-]+)", html_unescape(pg.content()))))
    titolo, testi, foto = pg.title(), [], []
    for k in nomi or [""]:
        pg.goto(url + (f"?category={k}" if k else ""), wait_until="domcontentloaded", timeout=90_000)
        time.sleep(3)
        for _ in range(60):                                # le schede arrivano scorrendo
            pg.mouse.wheel(0, 900); time.sleep(0.3)
            if pg.evaluate("window.scrollY + window.innerHeight >= document.body.scrollHeight - 50"):
                break
        for _ in range(30):                                # "Carica altro": 17 schede alla volta
            prima = pg.inner_text("body").count("€")
            try:
                pg.get_by_text("Carica altro", exact=True).first.click(timeout=2000)
            except Exception:
                break
            for _ in range(10):
                time.sleep(0.5)
                if pg.inner_text("body").count("€") > prima:
                    break
            else:
                break
        fine = pg.evaluate("""() => { const e = [...document.querySelectorAll('h2,h3,h4,div,p,span')].find(x => /^Potrebbero interessar/.test(x.textContent.trim()));
            return Math.round(e ? e.getBoundingClientRect().top + scrollY : document.body.scrollHeight) }""")
        for y in range(0, int(fine), 900):                 # le foto si caricano quando entrano nello schermo
            pg.evaluate(f"window.scrollTo(0, {y})"); time.sleep(0.3)
        pg.evaluate("window.scrollTo(0, 0)"); time.sleep(1)
        img = Image.open(io.BytesIO(pg.screenshot(full_page=True, timeout=60_000))).convert("RGB")
        foto.append(img.crop((0, 0, img.width, min(img.height, fine if fine > 600 else img.height))))
        testi.append(pg.inner_text("body").split("Potrebbero interessar")[0])
    if not any("€" in x for x in testi):
        return None
    cart = cartella(catena)
    for n, img in enumerate(foto, 1):
        img.save(cart / f"p{n:02d}.jpg", quality=88)
    (cart / "testo.txt").write_text("\n".join(f"--- pagina {n} ---\n{x}" for n, x in enumerate(testi, 1))[:200_000] + "\n")
    d = re.search(r"(\d{2})/(\d{2})/(\d{4}) - (\d{2})/(\d{2})/(\d{4})", testi[0])
    info = {"url": url, "title": titolo, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": None, "pages": len(foto),
            "missing": [], "images": [], "recipe": "kimbino-interattivo",
            "from": f"{d[3]}-{d[2]}-{d[1]}" if d else None, "to": f"{d[6]}-{d[5]}-{d[4]}" if d else None}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: Kimbino interattivo, {len(foto)} pagine, {sum(x.count('€') for x in testi)} prezzi")
    return info


def da_kimbino(url, catena, conosciuti=None):
    """kimbino.it/<catena>/<titolo>-6<id>/ (es. Penny): le pagine sono immagini …/data/<n>/<id>/<N>.jpg che si caricano scorrendo
    verso il basso. Si tengono solo quelle del volantino (id con più pagine): nella pagina ci sono anche volantini di altre catene (pubblicità).
    Formato pieno = "/0x0/" nell'indirizzo; le altre misure sono miniature."""
    from PIL import Image
    from playwright.sync_api import sync_playwright
    url = url.split("?")[0].split("#")[0]
    m = re.search(r"-6?(\d{5,})/?$", url)
    if not m:
        return None
    if conosciuti and chiave_link(url) in conosciuti:
        print(f"{url}: già scaricato, salto"); return {"gia": True}
    catena = catena or urllib.parse.urlsplit(url).path.strip("/").split("/")[0]
    rx = re.compile(r"/data/\d+/(\d+)/(\d+)\.jpg")
    tutte, trovate, attese = {}, {}, set()      # tutte: {id volantino: {pagina: (indirizzo, immagine)}}

    def on_resp(r):
        k = rx.search(r.url)
        if k and "/0x0/" in r.url:
            try:
                tutte.setdefault(k.group(1), {})[int(k.group(2))] = (r.url, r.body())
            except Exception:
                pass

    with sync_playwright() as p:
        br = p.chromium.launch()
        ctx = br.new_context(viewport={"width": 1400, "height": 1400}, locale="it-IT", user_agent=UA)
        ctx.on("response", on_resp)
        pg = ctx.new_page()
        pg.goto(url, wait_until="domcontentloaded", timeout=90_000)
        time.sleep(4)
        for s in COOKIE:
            try:
                el = pg.locator(s).first
                if el.is_visible(timeout=300):
                    el.click(timeout=2000); break
            except Exception:
                pass
        if "/interactive-promo/" in pg.content():
            r = kimbino_interattivo(pg, url, catena)
            if r:
                br.close(); return r
        # l'id delle immagini non è sempre quello dell'indirizzo: è quello con più pagine (la pubblicità ha solo copertine)
        per_id = {}
        for i, n in rx.findall(html_unescape(pg.content())):
            per_id.setdefault(i, set()).add(int(n))
        if not per_id:
            br.close(); return None
        ident = m.group(1) if len(per_id.get(m.group(1), ())) > 1 else max(per_id, key=lambda i: len(per_id[i]))
        attese, trovate = per_id[ident], tutte.setdefault(ident, {})
        for _ in range(150):
            pg.mouse.wheel(0, 900); time.sleep(0.6)
            if attese and attese <= set(trovate):
                break
            if pg.evaluate("window.scrollY + window.innerHeight >= document.body.scrollHeight - 50"):
                time.sleep(2); break
        # pagine non arrivate scorrendo: indirizzo a formato pieno scritto nella pagina, se c'è
        for u in set(re.findall(r"https://[^\s\"'<>]+?/0x0/[^\s\"'<>]+", html_unescape(pg.content()))):
            k = rx.search(u)
            if k and k.group(1) == ident and int(k.group(2)) not in trovate:
                try:
                    r = ctx.request.get(u, timeout=60_000)
                    if r.ok:
                        trovate[int(k.group(2))] = (u, r.body())
                except Exception:
                    pass
        titolo, testo = pg.title(), pg.inner_text("body")
        br.close()
    cart = cartella(catena)
    for n, (u, b) in sorted(trovate.items()):
        Image.open(io.BytesIO(b)).convert("RGB").save(cart / f"p{n + 1:02d}.jpg", quality=88)
    mancanti = sorted(n + 1 for n in attese - set(trovate))
    (cart / "testo.txt").write_text(testo[:100_000] + "\n")
    d = re.search(r"(\d{2})/(\d{2})/(\d{4}) - (\d{2})/(\d{2})/(\d{4})", testo.split("Potrebbero interessarvi")[0])
    info = {"url": url, "title": titolo, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": None, "pages": len(trovate),
            "missing": mancanti, "images": [trovate[n][0] for n in sorted(trovate)], "recipe": "kimbino",
            "from": f"{d[3]}-{d[2]}-{d[1]}" if d else None, "to": f"{d[6]}-{d[5]}-{d[4]}" if d else None}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: Kimbino, {len(trovate)} pagine su {len(attese)}, mancanti {mancanti}")
    return info


def un_link(u, catena, massimo, luogo, conosciuti=None):
    """sceglie la ricetta dal link finale (dopo i reindirizzamenti, es. share.google)"""
    if blocked(u):
        raise RuntimeError("sito escluso: i suoi Termini vietano la copia automatica")
    try:
        finale, raw = http(u, binary=True)
        page = raw.decode("utf-8", "replace") if raw[:5] != b"%PDF-" else ""
    except Exception as e:
        print(f"{u}: pagina non letta senza browser ({e}), uso il browser"); finale, raw, page = u, b"", ""
    if finale != u:
        print(f"{u} → {finale}")
    if blocked(finale):
        raise RuntimeError("sito escluso: i suoi Termini vietano la copia automatica")
    dom = urllib.parse.urlsplit(finale).netloc.lower()
    nome, f = fonte_per(finale, catena)
    catena = catena or (slug(nome) if nome else "")
    if raw[:5] == b"%PDF-":                                # il link è direttamente il PDF del volantino
        if conosciuti and "sha1:" + hashlib.sha1(raw).hexdigest() in conosciuti:
            print(f"{finale}: PDF già scaricato, salto"); return {"gia": True}
        return da_pdf_link(finale.split("?shem=")[0], raw, catena)
    if "volantinopiu" in dom and page:
        r = da_volantinopiu(finale, page, catena, conosciuti)
        if r:
            return r
    if "kimbino" in dom:
        r = da_kimbino(finale, catena, conosciuti)
        if r:
            return r
    if "scontrinofelice" in dom:
        import previews
        pulito = finale.split("?")[0].split("#")[0]        # senza ?shem=… : il nome della catena si legge dalla fine del link
        return previews.scarica(pulito, catena or None)
    if f.get("pdf_da_link") and not finale.split("?")[0].endswith(f["pdf_da_link"]):   # es. Iper: …/promozioni/<nome>/volantino.pdf
        pdf = finale.split("?")[0].rstrip("/") + f["pdf_da_link"]
        try:
            _, raw = http(pdf, binary=True)
            if raw[:5] == b"%PDF-":
                if conosciuti and "sha1:" + hashlib.sha1(raw).hexdigest() in conosciuti:
                    print(f"{pdf}: PDF già scaricato, salto"); return {"gia": True}
                return da_pdf_link(pdf, raw, catena)
        except Exception as e:
            print(f"  PDF {pdf} non scaricato ({e}), uso la pagina")
    if f.get("immagini_pagine"):                           # Tigotà: ogni pagina è un file immagine
        r = da_immagini(u, catena, f)
        if r:
            return r
    if f.get("pagina_pdf") and "/promozioni/" in finale and not finale.split("?")[0].rstrip("/").endswith(f["pagina_pdf"]):   # es. Famila: …/pdf mostra il PDF
        finale = finale.split("?")[0].split("#")[0].rstrip("/") + f["pagina_pdf"]
    if f.get("parametro_pdf") and f["parametro_pdf"] not in finale:          # es. Eurospin: showPdf=true fa scaricare il PDF
        finale += ("&" if "?" in finale else "?") + f["parametro_pdf"]
    return scarica(finale, catena, massimo, luogo or (f.get("luogo") if f.get("metodo") == "browser-luogo" else "") or "", f.get("ignora_pdf", False))


def scarica_link(u, catena, massimo, luogo, conosciuti=None, mode=""):
    """un_link con il controllo del risultato e l'esito per la modalità; True se il volantino è stato scaricato.
    Una pagina d'errore del sito (nessuna pagina e una sola schermata) non è un volantino: la cartella si toglie, altrimenti
    quel link risulterebbe "già noto" e non verrebbe più scaricato."""
    nome = fonte_per(u, catena)[0] or catena
    mode = mode or ("preview" if "scontrinofelice" in u else "official")
    prima = {p.name for p in ROOT.glob("*")} if ROOT.exists() else set()
    try:
        r = un_link(u, catena, massimo, luogo, conosciuti)
        if not (isinstance(r, dict) and r.get("gia")) and not ((r or {}).get("pages") or (r or {}).get("screenshots", 0) > 1):
            raise RuntimeError("la pagina non mostra nessun volantino (link sbagliato, scaduto o non ancora pubblicato)")
        ok, perche = True, "già scaricato" if r.get("gia") else f"{r.get('pages') or r.get('screenshots')} pagine scaricate"
    except (Exception, SystemExit) as e:
        ok, perche = False, e
        for p in list(ROOT.glob("*")) if ROOT.exists() else []:
            if p.is_dir() and p.name not in prima and p.name != "outcomes" and not p.name.startswith("trova-"):
                shutil.rmtree(p)
        print(f"Non scaricato: {u}: {e}")
    if nome:
        FM.write_outcome(ROOT, nome, mode, "download", ok, perche, u)
    return ok


def storico_modi():
    """storico delle modalità dal ramo anteprime ({} se non c'è ancora)"""
    try:
        radice = str(Path(__file__).resolve().parent.parent)
        return json.loads(subprocess.run(["git", "show", "origin/anteprime:mvp/anteprime/mode-history.json"], capture_output=True, text=True,
                                         timeout=60, cwd=radice).stdout or "{}")
    except Exception:
        return {}


def titolo_anteprima(f):
    """titolo (con le date) dell'anteprima più recente della catena, per ricavare il link ufficiale"""
    a = FM.for_mode(f, "preview")
    for l in (link_senza_browser(a) if a and a.get("link_volantino") else []) + list((a or {}).get("urls", [])):
        _, page = http(l)
        t = html_unescape((re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, ""])[1]).strip()
        if FM.preview_dates(t):
            return t
    return ""


def link_dal_codice(f, html):
    """link scritti nel codice della pagina: "link_testo" (regex del link intero, es. Unes downloadFlyer('…pdf'))
    o "link_costruito" ({"regex": …, "url": "…{0}…"}: es. IN's data-edition-one="26/asdfgh" → …/volantino/26/asdfgh/A/)"""
    out = re.findall(f["link_testo"], html) if f.get("link_testo") else []
    c = f.get("link_costruito")
    if c:
        out += [c["url"].format(*(m if isinstance(m, tuple) else (m,))) for m in re.findall(c["regex"], html)]
    return out


def link_senza_browser(f):
    """link dei volantini dalla pagina della catena letta senza browser (veloce); [] se la pagina li crea con JavaScript"""
    try:
        base, page = http(f["pagina"])
    except Exception as e:
        print("  pagina non letta senza browser:", e); return []
    hs = re.findall(r"""href=["']([^"'#]+)""", html_unescape(page))
    hs += link_dal_codice(f, html_unescape(page))
    return sorted({urllib.parse.urljoin(base, h).replace(" ", "%20") for h in hs if re.search(f["link_volantino"], urllib.parse.urljoin(base, h))})


def da_immagini(url, catena, f):
    """sfogliabili che pubblicano ogni pagina come file (FlipHTML5, es. Tigotà: files/page/<N>.jpg, elencate in javascript/config.js).
    "immagini_pagine" = {"pagina": dove sono elencate, "regex": …, "url": "…{0}"}"""
    from PIL import Image
    c = f["immagini_pagine"]
    _, elenco = http(c["pagina"])
    us = list(dict.fromkeys(c["url"].format(x) for x in re.findall(c["regex"], elenco)))
    if not us:
        return None
    cart, prese = cartella(catena), []
    for n, u in enumerate(us, 1):
        try:
            _, b = http(u, binary=True)
            im = Image.open(io.BytesIO(b)).convert("RGB")
            if im.width > 1600:
                im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
            im.save(cart / f"p{n:02d}.jpg", quality=88, optimize=True); prese.append(u)
        except Exception as e:
            print(f"  pagina {n} non scaricata: {e}")
    (cart / "testo.txt").write_text("\n")
    m = re.search(c["titolo"], elenco) if c.get("titolo") else None
    info = {"url": url, "title": m.group(1) if m else None, "chain": catena, "downloaded": date.today().isoformat(), "downloaded_at": now_utc(), "pdf": None,
            "pages": len(prese), "missing": len(us) - len(prese), "images": prese, "recipe": "immagini"}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{url}\n  → {cart}: {len(prese)} pagine su {len(us)} (immagini)")
    return info


def link_con_browser(f, nome=""):
    """link dei volantini dalla pagina della catena nel browser: scrive il luogo se serve (e sceglie il primo suggerimento),
    poi, se la pagina mostra solo le schede dei negozi, apre le prime schede (campo "segui") e ne raccoglie i volantini"""
    from playwright.sync_api import sync_playwright
    cart = ROOT / f"trova-{date.today().isoformat()}"; cart.mkdir(parents=True, exist_ok=True)
    foto = lambda pg, n: pg.screenshot(path=str(cart / f"{slug(nome)}-{n}.jpg"), type="jpeg", quality=55)

    def raccogli(pg):
        hs = []
        for fr in pg.frames:
            try:                                          # link veri e schede cliccabili con data-href / data-url
                hs += fr.eval_on_selector_all("a[href], [data-href], [data-url]",
                                              "els => els.map(e => e.href || e.dataset.href || e.dataset.url).filter(Boolean)")
            except Exception:
                pass
        visti, out = set(), []
        for h in hs:                                      # ordine della pagina (il primo negozio è il più vicino al luogo)
            h = urllib.parse.urljoin(pg.url, h).split("#")[0]
            if h not in visti:
                visti.add(h); out.append(h)
        return out

    def attesa(pg, s=15):
        try:
            pg.wait_for_load_state("networkidle", timeout=s * 1000)
        except Exception:
            pass

    risposte = []                                         # dati JSON caricati dalla pagina (per trovare i volantini o capire il sito)

    tutte = []                                            # indirizzi di tutte le risorse caricate (per "id_volantino")

    def on_resp(r):
        if len(tutte) < 3000:
            tutte.append(r.url)
        try:
            if "json" in (r.headers.get("content-type") or "") and len(risposte) < 60:
                risposte.append((r.url, r.text()[:200_000]))
        except Exception:
            pass

    def da_json():
        out = []
        for _, txt in risposte:
            for h in re.findall(r"https?:\\?/\\?/[^\s\"'<>]+", txt):
                h = h.replace("\\/", "/")
                if re.search(f["link_volantino"], h):
                    out.append(h)
        return out

    def clicca(pg):
        """schede del volantino che si aprono solo con un clic (es. VolantinoPiù "SFOGLIA"): clic su ognuna e link raggiunto"""
        out = []
        n = pg.locator(f["clicca"]).count()
        print(f"  clic su «{f['clicca']}»: {n} elementi")
        for k in range(min(n, 12)):
            try:
                prima = pg.url
                with ctx.expect_page(timeout=8000) as nuova:
                    pg.locator(f["clicca"]).nth(k).click(timeout=5000)
                q = nuova.value; q.wait_for_load_state("domcontentloaded", timeout=20_000); out.append(q.url); q.close()
            except Exception:
                try:
                    if pg.url != prima:
                        out.append(pg.url); pg.go_back(wait_until="domcontentloaded", timeout=30_000); time.sleep(2)
                except Exception:
                    pass
        return out

    with sync_playwright() as p:
        br = p.chromium.launch(); ctx = br.new_context(locale="it-IT", user_agent=UA, viewport={"width": 1400, "height": 1800})
        ctx.on("response", on_resp)
        pg = ctx.new_page()
        for _ in range(f.get("visite", 1)):               # Despar: la prima visita porta alla homepage e ricorda il negozio
            pg.goto(f["pagina"], wait_until="domcontentloaded", timeout=90_000); time.sleep(3)
        for s in COOKIE:
            try:
                el = pg.locator(s).first
                if el.is_visible(timeout=500):
                    el.click(timeout=2000); time.sleep(1.5); break
            except Exception:
                pass
        luogo = f.get("luogo_ricerca") or (f.get("luogo") if f.get("metodo") == "browser-luogo" else "")
        if luogo:                                         # negli altri casi "luogo" è solo una descrizione
            imposta_luogo(pg, luogo, cart)
            attesa(pg)
            if (cart / "luogo.jpg").exists():
                (cart / "luogo.jpg").replace(cart / f"{slug(nome)}-luogo.jpg")
        try:
            foto(pg, "pagina"); (cart / f"{slug(nome)}-pagina.html").write_text(pg.content()[:3_000_000])
        except Exception:
            pass
        hs = [pg.url.split("#")[0]] + raccogli(pg)          # anche la pagina stessa, se il sito porta direttamente a un volantino
        try:
            hs += link_dal_codice(f, html_unescape(pg.content()))
        except Exception:
            pass
        links = [h for h in hs + da_json() if re.search(f["link_volantino"], h)]
        if not links and f.get("link_promozione"):       # piattaforma "digitalflyer" (Iper, Sigma): elenco promozioni che la pagina stessa carica
            oggi = date.today().strftime("%Y%m%d")
            for u, txt in risposte:
                if not re.search(r"/promotions(?:\?|$)", u):
                    continue
                try:
                    for p in json.loads(txt):
                        if p.get("alias") and not p.get("hidden") and (p.get("endDate") or "99999999")[:8] >= oggi:
                            links.append(f["link_promozione"].format(alias=p["alias"]))
                except Exception:
                    pass
            print(f"  promozioni lette dalla pagina: {len(links)} in corso o future")
        if not links and f.get("id_volantino"):           # pagina fissa (es. Arcaplanet): il volantino si riconosce dall'id nelle immagini caricate
            ids = sorted({m.group(1) for m in (re.search(f["id_volantino"], u) for u in tutte + [fr.url for fr in pg.frames]) if m})
            links = [f"{f['pagina']}?flyer-id={i}" for i in ids]
            print(f"  id dei volantini nelle risorse della pagina: {ids}")
        if not links and f.get("segui"):                  # schede dei negozi: si aprono nel browser le prime, nell'ordine della pagina
            schede = [h for h in hs if re.search(f["segui"], h)][: f.get("segui_max", 3)]
            for k, s in enumerate(schede, 1):
                try:
                    pg.goto(s, wait_until="domcontentloaded", timeout=60_000); attesa(pg); time.sleep(2)
                    foto(pg, f"scheda{k}")
                    if k == 1:                            # HTML della prima scheda, per capire come il sito mostra i volantini
                        (cart / f"{slug(nome)}-scheda1.html").write_text(pg.content()[:3_000_000])
                    trovati = [h for h in raccogli(pg) + da_json() if re.search(f["link_volantino"], h)]
                    if not trovati and f.get("clicca"):
                        trovati = [h for h in clicca(pg) if re.search(f["link_volantino"], h)]
                except Exception as e:
                    print("  scheda non aperta:", s, e); continue
                print(f"  scheda {s}: {len(trovati)} volantini")
                if trovati:
                    links = trovati; break
        br.close()
    links = sorted(set(links))
    if links and not f.get("diagnosi"):                                           # HTML salvati solo per la diagnosi quando non si trova nulla
        for h in cart.glob(f"{slug(nome)}-*.html"):
            h.unlink()
    if not links:                                         # per correggere pagina/link_volantino in chains/flyer-sources.json
        print("  nessun link che corrisponde a link_volantino; link della pagina:", hs[:300])
        print("  dati JSON caricati dalla pagina:", [u for u, _ in risposte][:60])
    if f.get("diagnosi"):                                 # dati JSON delle promozioni, per capire come il sito elenca i volantini
        for k, (u, txt) in enumerate(r for r in risposte if re.search(r"promo|flyer|volantin", r[0], re.I)):
            (cart / f"{slug(nome)}-json{k + 1}.txt").write_text(json.dumps({"url": u, "dati": txt[:500_000]}, ensure_ascii=False))
    return links


def volantini_di_linea(nome):
    """(inizio, fine) della copertura dei volantini principali già caricati in data/ (cataloghi a tema esclusi); (None, None) se non c'è"""
    base, date_ = re.sub(r"-", "", slug(nome)), []
    for p in (Path(__file__).parent / "data").glob("*.json"):
        m = re.match(r"^([a-z-]+?)(?:-\d{4}-\d{2}-\d{2})?\.json$", p.name)
        if not m:
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        # nome del file = solo la catena (es. ins, acquaesapone): con altre parole è un catalogo a tema
        if d.get("chain") == nome and re.sub(r"-", "", m.group(1)) == base and d.get("end_date"):
            date_.append((d["start_date"], d["end_date"]))
    # copertura senza buchi: un volantino futuro che lascia giorni scoperti non conta (es. Eurospin 4-10/1 con fine il 24/12)
    oggi, fatti = date.today().isoformat(), sorted(date_)
    iniziati = [x for x in fatti if x[0] <= oggi]
    if not iniziati:
        return fatti[0] if fatti else (None, None)
    inizio, fine = max(iniziati)[0], max(b for _, b in iniziati)
    for a, b in fatti:
        if a > oggi and a <= (date.fromisoformat(max(fine, oggi)) + timedelta(days=1)).isoformat():
            inizio, fine = max(inizio, a), max(fine, b)
    return inizio, fine


def cerca_anteprime(nome, src):
    """Regola di Matteo del 19/12/2026: prima i siti di anteprima, poi il sito ufficiale, altrimenti stop.
    Restituisce [(inizio, link)] dei soli volantini che iniziano dopo quello già caricato: scontrinofelice.it (se configurato per la
    catena), poi kimbino.it/<catena>/ ("kimbino" in flyer-sources.json se il nome è diverso; false = non usarlo)."""
    inizio, fine = volantini_di_linea(nome)
    oggi = date.today().isoformat()
    # deve proseguire la copertura: un volantino iniziato a metà di quella già caricata è un tematico (es. Ipercoop Expert), non il successivo
    minimo = (date.fromisoformat(fine) - timedelta(days=1)).isoformat() if fine else ""
    buono = lambda da: da > inizio and da >= minimo if inizio else da >= oggi[:8] + "01"
    a = FM.for_mode(src, "preview")
    try:
        for l in link_senza_browser(a) if a and a.get("link_volantino") else []:
            _, page = http(l)
            t = html_unescape((re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, ""])[1])
            d = FM.preview_dates(t)
            if d:
                anno = date.today().year + (1 if d[1] < date.today().month - 6 else 0)
                da = f"{anno}-{d[1]:02d}-{d[0]:02d}"
                print(f"  scontrinofelice: {t.strip()} → {'nuovo' if buono(da) else 'già coperto'}")
                if buono(da):
                    return [(da, l)]
    except Exception as e:
        print("  scontrinofelice non letto:", e)
    trovati = []
    k = src.get("kimbino", slug(nome))
    if not k:
        return sorted(trovati)[:src.get("massimo_anteprime", 3)]
    for l in link_senza_browser({"pagina": f"https://www.kimbino.it/{k}/", "link_volantino": rf"kimbino\.it/{re.escape(k)}/[a-z0-9-]*volantino[a-z0-9-]*-\d{{5,}}/?$"}):
        m = re.search(r"-(\d{2})-(\d{2})-(\d{4})-\d{5,}/?$", l)
        if not m or re.search(src.get("escludi") or r"viaggi", l, re.I) or re.search(r"viaggi|-wow-", l):   # wow = soli buoni sconto
            continue
        da = f"{m[3]}-{m[2]}-{m[1]}"
        if buono(da):
            trovati.append((da, l))
    print(f"  kimbino.it/{k}: {len(trovati)} volantini successivi a quello caricato ({inizio or 'nessuno'})")
    return sorted(trovati)[:src.get("massimo_anteprime", 3)]


def riserva_kimbino(nome, src, conosciuti):
    """Quando il sito della catena non risponde o blocca i server di GitHub (es. Carrefour, Esselunga): i volantini recenti su
    kimbino.it/<catena>/ che non abbiamo, anche se iniziano durante quello già caricato (es. Carrefour "Offerte extra").
    Il link di kimbino è diverso da quello ufficiale: un volantino con la stessa data di inizio di uno già caricato è lo stesso."""
    k = src.get("kimbino", slug(nome))
    if not k:
        return []
    inizi = set()
    for p in (Path(__file__).parent / "data").glob("*.json"):
        try:
            d = json.loads(p.read_text())
            if d.get("chain") == nome:
                inizi.add(d.get("start_date"))
        except Exception:
            pass
    oggi, out = date.today(), []
    for l in link_senza_browser({"pagina": f"https://www.kimbino.it/{k}/", "link_volantino": rf"kimbino\.it/{re.escape(k)}/[a-z0-9-]*volantino[a-z0-9-]*-\d{{5,}}/?$"}):
        m = re.search(r"-(\d{2})-(\d{2})-(\d{4})-\d{5,}/?$", l)
        if not m or re.search(src.get("escludi") or r"viaggi", l, re.I) or re.search(r"viaggi|-wow-", l):
            continue
        da = f"{m[3]}-{m[2]}-{m[1]}"
        if da >= (oggi - timedelta(days=14)).isoformat() and da not in inizi and chiave_link(l) not in conosciuti:
            out.append((da, l))
    print(f"  riserva kimbino.it/{k}: {len(out)} volantini recenti non ancora caricati")
    return [l for _, l in sorted(out)]


def trova(nome, conosciuti=None, solo_cerca=False, mode=""):
    """cerca i volantini in corso dalla pagina della catena in chains/flyer-sources.json e scarica solo quelli nuovi"""
    t0 = time.time()
    cercato = nome
    nome, src = fonte_per("", nome)
    if not src:
        print(f"{cercato}: catena non presente in chains/flyer-sources.json"); return
    if FM.configured(src) == ["pdf"]:                      # nessuna fonte da cercare: non è un errore, il volantino arriva dal PDF caricato nell'Admin
        print(f"{nome}: solo PDF, saltata (Admin → Processi → Ricerca volantini → «PDF del volantino»)"); return
    if not mode:                                           # automatico: anteprima → sito ufficiale → stop
        ant = [(d, l) for d, l in cerca_anteprime(nome, src) if chiave_volantino(l, {}) not in (conosciuti or noti())]
        _, fine = volantini_di_linea(nome)
        # l'anteprima basta se continua la copertura; se lascia giorni scoperti si guarda anche il sito ufficiale
        if ant and (not fine or ant[0][0] <= (date.fromisoformat(max(fine, date.today().isoformat())) + timedelta(days=1)).isoformat()):
            l = [x for _, x in ant]
            print(f"{nome}: trovata l'anteprima, il sito ufficiale non serve"); [print("  - nuovo:", x) for x in l]
            return riepilogo(nome, src, "preview", t0, "anteprima", l, l, da_scaricare=l, solo_cerca=True) if solo_cerca else \
                [scarica_link(x, slug(nome), 60, "", conosciuti, "preview") for x in l]
        extra = [x for _, x in ant]
        if extra:
            print(f"  anteprima dal {ant[0][0]}, ma la copertura finisce il {fine}: si cerca anche sul sito ufficiale")
    else:
        extra = []
    mode = mode or FM.default_mode(src, storico_modi().get(nome))
    f = FM.for_mode(src, mode) if mode else None
    if f is None:                                         # modalità non prevista per la catena: errore con le alternative
        return riepilogo(nome, src, mode or "website", t0, "", error=f"«{FM.LABELS.get(mode, 'Ricerca automatica')}» non è configurata per questa catena",
                         solo_cerca=solo_cerca)
    print(f"{nome}: modalità {mode} ({FM.LABELS[mode]})")
    conosciuti = noti() if conosciuti is None else conosciuti
    links, modo, error = [], "link diretto", ""
    if f.get("link_volantino") and f.get("pagina"):
        # senza browser se basta (molto più veloce); col browser se il sito mostra i volantini solo dopo aver scelto il punto vendita
        links, modo = ([], "") if f.get("metodo") == "browser-luogo" or f.get("luogo_ricerca") or f.get("solo_browser") else (link_senza_browser(f), "senza browser")
        if not links and mode != "preview":
            try:
                links, modo = link_con_browser(f, nome), "con browser"
            except Exception as e:
                error = f"la pagina non si apre: {str(e).splitlines()[0]}"
    links += [u for u in map(FM.fill, f.get("urls", [])) if u not in links]      # link fissi (il contenuto può cambiare: MD)
    if f.get("from_preview"):                             # link ufficiale ricavato dalle date dell'anteprima (Lidl)
        try:
            t = titolo_anteprima(src)
            l = FM.from_preview(f["from_preview"], t)
            print(f"  date dall'anteprima «{t}» → {l}")
            links += [l] if l else []
            error = "" if l else "nessuna anteprima con le date da cui ricavare il link"
        except Exception as e:
            error = f"anteprima non letta: {e}"
    if f.get("escludi"):                                  # es. Lidl: riviste e viaggi, senza offerte da confrontare
        links = [l for l in links if not re.search(f["escludi"], l, re.I)]
    chiavi = {l: chiave_volantino(l, f) for l in links}
    uno = {}                                              # stesso volantino con link diversi: uno solo
    for l in links:
        uno.setdefault(chiavi[l], l)
    links = list(uno.values())
    nuovi = [l for l in links if chiavi[l] not in conosciuti]
    gia = [l for l in links if chiavi[l] in conosciuti]
    if f.get("one_time") and links and not nuovi:
        error = "il link salvato è di un volantino già caricato: serve il link di quello nuovo"
    print(f"{nome}: {len(links)} volantini trovati ({modo}), {len(nuovi)} nuovi, {len(gia)} già scaricati o caricati")
    [print("  - nuovo:", l) for l in nuovi]; [print("  - già noto:", l) for l in gia]
    # il sito ufficiale non ha dato nulla di utile: si guarda su kimbino.it prima di dire "errore"
    if mode != "preview" and (error or not links):
        motivo = error or "nessun volantino leggibile (di solito un blocco del sito)"
        extra += [l for l in riserva_kimbino(nome, src, conosciuti) if l not in extra]
        if extra:
            modo, error = "da kimbino.it, sito ufficiale non utilizzabile", ""
            print(f"  sito ufficiale: {motivo}; volantini presi da kimbino.it")
    if extra:
        links += extra; nuovi = extra + nuovi
    massimo = f.get("massimo", 8)
    scaricati, rimandati, errori = [], [], []
    if solo_cerca:                                        # il processo scarica poi ogni volantino nuovo in un lavoro a parte
        rimandati = nuovi[massimo:]
    for l in ([] if solo_cerca else nuovi):
        if len(scaricati) >= massimo or tempo_scaduto():
            rimandati.append(l); continue
        try:
            (scaricati if scarica_link(l, slug(nome), 60, "", conosciuti, mode) else errori).append(l); conosciuti.add(chiavi[l])
        except (Exception, SystemExit) as e:
            print("  non scaricato:", l, e); errori.append(l)
    if rimandati:
        print(f"  rimandati (tempo o massimo di {massimo} raggiunto): {len(rimandati)}")
    return riepilogo(nome, src, mode, t0, modo, links, nuovi, gia, scaricati, rimandati, errori, nuovi[:massimo] if solo_cerca else None, error, solo_cerca)


def riepilogo(nome, src, mode, t0, modo, links=(), nuovi=(), gia=(), scaricati=(), rimandati=(), errori=(), da_scaricare=None, error="", solo_cerca=False):
    """scrive il riepilogo della ricerca e l'esito della modalità; se non ha trovato nulla, l'errore dice quali altre provare"""
    if not links:
        error = error or "nessun volantino trovato"
    altre = FM.alternatives(src, mode)
    if error:
        print(f"{nome}: «{FM.LABELS[mode]}» non ha funzionato: {error}. Altre modalità da provare: {', '.join(FM.LABELS[k] for k in altre)}")
    FM.write_outcome(ROOT, nome, mode, "search", bool(links) and not error, error or f"{len(links)} volantini trovati, {len(nuovi)} nuovi", links[0] if len(links) == 1 else "")
    rie = {"catena": nome, "data": date.today().isoformat(), "secondi": round(time.time() - t0), "modo": modo, "mode": mode, "error": error, "alternatives": altre,
           "trovati": list(links), "nuovi": list(nuovi), "gia_noti": list(gia), "scaricati": list(scaricati), "rimandati": list(rimandati), "errori": list(errori),
           **({"da_scaricare": list(da_scaricare or [])} if solo_cerca else {})}
    cart = ROOT / f"trova-{date.today().isoformat()}"; cart.mkdir(parents=True, exist_ok=True)
    (cart / f"{slug(nome)}.json").write_text(json.dumps(rie, ensure_ascii=False, indent=1) + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as s:
            s.write(f"**{nome}** ({FM.LABELS[mode]}, {modo}, {rie['secondi']} s): {len(links)} trovati, {len(nuovi)} nuovi"
                    + (f", {len(rimandati)} rimandati" if rimandati else "") + (f", {len(errori)} errori" if errori else "")
                    + (f" – ❌ {error}. Provare: {', '.join(FM.LABELS[k] for k in altre)}" if error else "") + "\n\n")
    return rie


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="", help="uno o più link separati da spazio o a capo")
    ap.add_argument("--pdf", default="", help="percorso del PDF nello spazio \"flyers\" di Supabase (caricato dall'Admin)")
    ap.add_argument("--chain", default="")
    ap.add_argument("--max", type=int, default=60)
    ap.add_argument("--luogo", default="", help="luogo per i siti che lo chiedono (es. Milano)")
    ap.add_argument("--trova", default="", help="catene di cui cercare da soli i volantini in corso (chains/flyer-sources.json)")
    ap.add_argument("--fino", type=int, default=0, help="secondi dopo i quali non iniziare nuovi scaricamenti (0 = nessun limite)")
    ap.add_argument("--solo-cerca", action="store_true", help="con --trova: cerca e scrive il riepilogo, senza scaricare")
    ap.add_argument("--mode", default="", choices=["", "auto", *FM.MODES], help="come trovare il volantino (vuoto o auto = predefinita della catena)")
    a = ap.parse_args()
    mode = "" if a.mode == "auto" else a.mode
    FINO = a.fino or None
    links = [u for u in re.split(r"\s+", a.url.strip()) if u.startswith(("http://", "https://"))]
    if a.pdf.strip():
        nome = fonte_per("", a.chain or a.pdf.split("_")[0])[0] or a.chain
        try:
            da_pdf(a.pdf.strip(), a.chain)
            FM.write_outcome(ROOT, nome, "pdf", "download", True, "PDF letto")
        except Exception as e:
            FM.write_outcome(ROOT, nome, "pdf", "download", False, f"PDF non leggibile: {e}"); raise
    elif not links and not a.trova.strip():
        raise SystemExit("Nessun link valido, nessun PDF e nessuna catena da cercare.")
    fatti = [scarica_link(u, a.chain if len(links) == 1 else "", a.max, a.luogo, mode=mode) for u in links]
    catene = [x.strip() for x in re.split(r"\s*,\s*", a.trova.strip()) if x.strip()]
    if catene:
        conosciuti = noti()
        for c in catene:
            try:
                trova(c, conosciuti, a.solo_cerca, mode)
            except Exception as e:
                print(f"{c}: ricerca non riuscita:", e)
    if links and not any(fatti):                          # il lavoro risulta fallito anche nell'Admin
        raise SystemExit("Nessun volantino scaricato.")
