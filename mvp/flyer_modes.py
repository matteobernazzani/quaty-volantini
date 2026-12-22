"""Quaty – modalità con cui si trova il volantino di una catena (processo "Carica volantino" e Admin → Processi).

  website   URL del supermercato: si cercano da soli i volantini in corso sul sito della catena
  official  link diretto al volantino ufficiale sul sito della catena
  preview   anteprima su un sito come scontrinofelice.it
  pdf       PDF caricato dal dispositivo dall'Admin (sempre disponibile, ma solo a mano)

Configurazione: campo "modes" di chains/flyer-sources.json. Ogni modalità può avere:
  urls          link fissi; {week} e {year} = settimana ISO e anno di oggi (es. Eurospin "settimana-51-2026-ita")
  one_time      true = il link cambia a ogni volantino: quando è già caricato la modalità risulta fallita (serve il link nuovo)
  from_preview  link ricavato dalle date dell'anteprima della catena: {d1}/{m1} inizio e {d2}/{m2} fine (es. Lidl)
  pagina, link_volantino, link_costruito…  ricerca in una pagina, come i campi generali della catena
"website": {} = usa i campi generali della catena (pagina, link_volantino…).

Esiti: ogni lavoro scrive anteprime/outcomes/*.json; alla fine il processo li unisce in anteprime/mode-history.json (ramo
anteprime), con l'ultima riuscita e l'ultimo errore di ogni modalità e la modalità predefinita di ogni catena.

  python3 flyer_modes.py merge <cartella degli artefatti> <mode-history.json> <flyer-sources.json>
"""
import datetime, hashlib, json, pathlib, re, sys

MODES = ["website", "official", "preview", "pdf"]        # dalla più sicura: prima le fonti della catena, poi l'anteprima
LABELS = {"website": "URL supermercato", "official": "Volantino ufficiale", "preview": "Anteprima", "pdf": "PDF del volantino"}
MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]


def configured(source):
    """modalità usabili per la catena, nell'ordine di sicurezza; il PDF dal dispositivo c'è sempre"""
    m = source.get("modes") or {}
    return [k for k in MODES if k == "pdf" or (k in m and (k != "website" or (source.get("pagina") and source.get("link_volantino"))))]


def worked(entry):
    """l'ultimo tentativo con questa modalità è riuscito"""
    return bool(entry and entry.get("last_ok")) and (entry.get("last_ok") or "") >= (entry.get("last_error") or "")


def default_mode(source, history=None):
    """la più sicura tra quelle riuscite all'ultimo tentativo; senza riuscite, la prima configurata non ancora fallita
    (poi quella con l'errore più vecchio). "default" in modes = la più sicura per quella catena, se diversa dall'ordine generale
    (es. Lidl: sul sito si trovano solo i cataloghi). Mai il PDF: richiede un file scelto a mano."""
    h = history or {}
    pref = (source.get("modes") or {}).get("default")
    auto = sorted((k for k in configured(source) if k != "pdf"), key=lambda k: k != pref)
    ok = [k for k in auto if worked(h.get(k))]
    if ok:
        return ok[0]
    auto.sort(key=lambda k: h.get(k, {}).get("last_error") or "")
    return auto[0] if auto else None


def alternatives(source, mode):
    return [k for k in configured(source) if k != mode]


def for_mode(source, mode):
    """campi della catena con cui cercare in quella modalità; None se non è configurata"""
    if mode not in configured(source) or mode == "pdf":
        return None
    base = {k: v for k, v in source.items() if k != "modes"}
    if mode == "website":
        return {**base, **source["modes"]["website"]}
    ricerca = {"pagina", "link_volantino", "link_costruito", "link_testo", "link_promozione", "id_volantino", "segui", "clicca", "luogo_ricerca", "solo_browser"}
    out = {k: v for k, v in base.items() if k not in ricerca}
    if out.get("metodo") != "browser-luogo":
        out.pop("luogo", None)
    return {**out, **source["modes"][mode]}


def fill(url, today=None):
    y, w, _ = (today or datetime.date.today()).isocalendar()
    return url.replace("{week}", f"{w:02d}").replace("{year}", str(y))


def preview_dates(title):
    """date dal titolo dell'anteprima: "Volantino Lidl dal 17 al 27 dicembre 2026", "dal 28 dicembre al 3 gennaio" → (g1, m1, g2, m2)"""
    mesi = "|".join(MONTHS)
    m = re.search(rf"dal\s+(\d{{1,2}})(?:\s+({mesi}))?(?:\s+\d{{4}})?\s+al\s+(\d{{1,2}})\s+({mesi})", (title or "").lower())
    if not m:
        return None
    n = lambda s: MONTHS.index(s) + 1
    return int(m[1]), n(m[2] or m[4]), int(m[3]), n(m[4])


def from_preview(template, title):
    d = preview_dates(title)
    return template.format(d1=f"{d[0]:02d}", m1=f"{d[1]:02d}", d2=f"{d[2]:02d}", m2=f"{d[3]:02d}") if d else None


def write_outcome(root, chain, mode, step, ok, detail, url=""):
    """esito di un lavoro (step: search o download)"""
    d = pathlib.Path(root) / "outcomes"; d.mkdir(parents=True, exist_ok=True)
    o = {"chain": chain, "mode": mode, "step": step, "ok": bool(ok), "detail": str(detail)[:300], "url": url,
         "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    nome = hashlib.sha1(f"{chain}|{mode}|{step}|{url}".encode()).hexdigest()[:12]
    (d / f"{nome}.json").write_text(json.dumps(o, ensure_ascii=False) + "\n")


def merge(outcomes, history, sources):
    """aggiorna lo storico: in un giro, se ci sono scaricamenti contano quelli (basta uno riuscito), altrimenti la ricerca"""
    import unicodedata
    sl = lambda s: re.sub(r"[^a-z0-9]+", "-", "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).lower()).strip("-")
    nomi = {sl(k): k for k in sources if not k.startswith("_")}
    gruppi = {}
    for o in outcomes:
        if o.get("mode") in MODES and o.get("chain"):
            gruppi.setdefault((nomi.get(sl(o["chain"]), o["chain"]), o["mode"]), []).append(o)
    for (chain, mode), os_ in gruppi.items():
        scar = [o for o in os_ if o["step"] == "download"]
        usati = scar or os_
        ok = any(o["ok"] for o in usati)
        o = next(x for x in usati if x["ok"] == ok)
        e = history.setdefault(chain, {}).setdefault(mode, {})
        e["last_ok" if ok else "last_error"] = max(x["at"] for x in usati)
        e["detail"] = o["detail"]
        if o.get("url"):
            e["url"] = o["url"]
    for chain, s in sources.items():
        if not chain.startswith("_"):
            history.setdefault(chain, {})["default"] = default_mode(s, {k: v for k, v in history.get(chain, {}).items() if k != "default"})
    return history


if __name__ == "__main__":
    if len(sys.argv) != 5 or sys.argv[1] != "merge":
        raise SystemExit(__doc__)
    cart, hist, src = map(pathlib.Path, sys.argv[2:])
    esiti = [json.loads(f.read_text()) for f in sorted(cart.glob("*/outcomes/*.json"))]
    storico = json.loads(hist.read_text()) if hist.exists() else {}
    hist.write_text(json.dumps(merge(esiti, storico, json.loads(src.read_text())), ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(f"Esiti delle modalità: {len(esiti)}")
