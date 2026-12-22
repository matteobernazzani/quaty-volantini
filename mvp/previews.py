"""Quaty – anteprime dei volantini cartacei da scontrinofelice.it (ricetta usata dal workflow "Carica volantino", flyer_browser.py).

  python3 previews.py elenco                 → mvp/anteprime/list.json: anteprime disponibili (title, url, chain)
  python3 previews.py scarica <URL> [catena] → mvp/anteprime/<catena>-<AAAA-MM-GG>/:
        pNN.jpg     pagine del volantino (immagine più grande disponibile, JPEG larghezza max 1400 px)
        testo.txt   testo dell'articolo (elenco delle offerte scritto dal sito, utile per i controlli)
        info.json   link, titolo, data dello scaricamento, file delle immagini originali

Le immagini servono solo per leggere i prezzi: non vengono pubblicate sul sito (public/ non le contiene).
"""
import html, io, json, re, sys, time, urllib.parse, urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent / "anteprime"
UA = "Mozilla/5.0 (compatible; Quaty/1.0; +https://quaty.app; info@quaty.app)"
INDICI = ["https://www.scontrinofelice.it/volantini/", "https://www.scontrinofelice.it/"]
IMG = re.compile(r"""https?://[^"'\s<>(),]+?/wp-content/uploads/[^"'\s<>(),]+?\.(?:webp|jpe?g|png)""", re.I)
SIZE = re.compile(r"-(\d+)x(\d+)(?=\.\w+$)")


def get(url, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                b = r.read()
                return b if binary else b.decode("utf-8", "replace")
        except Exception as e:
            print("  riprovo:", url, e)
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"impossibile scaricare {url}")


def slug(s):
    import unicodedata
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))   # Tigotà → tigota
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def testo(page):
    m = re.search(r'<div[^>]+class="[^"]*entry-content[^"]*"[^>]*>(.*?)<footer|<article[^>]*>(.*?)</article>', page, re.S | re.I)
    t = (m.group(1) or m.group(2)) if m else page
    t = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<(br|/p|/li|/h\d|/tr)[^>]*>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return "\n".join(l.strip() for l in t.splitlines() if l.strip())


def elenco():
    voci = {}
    for idx in INDICI:
        try:
            page = get(idx)
        except Exception as e:
            print(e); continue
        for href, label in re.findall(r'<a[^>]+href="([^"]*anteprima[^"]*)"[^>]*>(.*?)</a>', page, re.S | re.I):
            url = urllib.parse.urljoin(idx, href.split("#")[0])
            titolo = html.unescape(re.sub(r"<[^>]+>|\s+", " ", label)).strip()
            m = re.search(r"anteprima-(?:nuovo-)?volantino-([a-z0-9-]+?)/?$", url)
            if url not in voci or len(titolo) > len(voci[url]["title"]):
                voci[url] = {"url": url, "title": titolo, "chain": m.group(1) if m else None}
    ROOT.mkdir(exist_ok=True)
    out = sorted(voci.values(), key=lambda v: v["url"])
    (ROOT / "list.json").write_text(json.dumps({"updated": date.today().isoformat(), "previews": out}, ensure_ascii=False, indent=1) + "\n")
    for v in out:
        print(f"- {v['chain']}: {v['title']} → {v['url']}")
    print(f"{len(out)} anteprime trovate")


def scarica(url, catena=None):
    from PIL import Image
    page = get(url)
    catena = catena or (re.search(r"volantino-([a-z0-9-]+?)/?$", url) or [None, "volantino"])[1]
    titolo = html.unescape((re.search(r"<title>(.*?)</title>", page, re.S | re.I) or [None, ""])[1]).strip()
    # tutte le immagini di uploads, raggruppate per immagine originale (senza il suffisso -LARGHEZZAxALTEZZA)
    gruppi, ordine = {}, []
    for u in IMG.findall(page):
        u = html.unescape(u)
        base = SIZE.sub("", u)
        name = base.rsplit("/", 1)[-1].lower()
        if "volantino" not in name or slug(catena).split("-")[0] not in name:
            continue                                   # loghi, banner, copertine di volantini di altre catene
        if base not in gruppi:
            gruppi[base] = set(); ordine.append(base)
        gruppi[base].add(u)
    if not ordine:
        raise SystemExit("Nessuna immagine del volantino trovata nella pagina: controlla il link.")

    def num(b):  # numero di pagina nel nome del file, se c'è (…-2026-7.webp)
        m = re.search(r"-(\d{1,3})(?:-scaled)?\.\w+$", b)
        return int(m.group(1)) if m else None
    nums = [num(b) for b in ordine if num(b) is not None]
    if len(set(nums)) == len(nums):
        ordine.sort(key=lambda b: num(b) or 0)          # l'immagine senza numero è la prima pagina
    n = 1                                              # <catena>-<AAAA-MM-GG>-tNN, come in flyer_browser.py
    while (cart := ROOT / f"{slug(catena)}-{date.today().isoformat()}-t{n:02d}").exists() and any(cart.iterdir()):
        n += 1
    cart.mkdir(parents=True, exist_ok=True)
    fonti = []
    for i, base in enumerate(ordine, 1):
        candidati = [base] + sorted(gruppi[base] - {base}, key=lambda u: -int((SIZE.search(u) or [0, 0])[1] or 0))
        for u in candidati:                            # prima l'originale, poi la variante più grande
            try:
                im = Image.open(io.BytesIO(get(u, binary=True))).convert("RGB")
                break
            except Exception as e:
                print("  salto:", u, e)
        else:
            print("  pagina non scaricata:", base); continue
        if im.width > 1400:
            im = im.resize((1400, round(im.height * 1400 / im.width)), Image.LANCZOS)
        im.save(cart / f"p{i:02d}.jpg", quality=85, optimize=True)
        fonti.append(u)
        print(f"p{i:02d}: {u} ({im.width}x{im.height})")
        time.sleep(0.5)
    (cart / "testo.txt").write_text(testo(page) + "\n")
    info = {"url": url, "title": titolo, "chain": catena, "downloaded": date.today().isoformat(), "pages": len(fonti), "images": fonti}
    (cart / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(fonti)} pagine in {cart}")
    return info


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "elenco":
        elenco()
    elif len(sys.argv) >= 3 and sys.argv[1] == "scarica":
        scarica(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None)
    else:
        print(__doc__)
