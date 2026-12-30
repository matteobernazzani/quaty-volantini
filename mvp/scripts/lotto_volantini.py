"""Cerca e scarica i volantini in UN solo lavoro di GitHub Actions (prima erano 4 fasi con un lavoro per catena e uno per volantino:
ogni lavoro è arrotondato al minuto e reinstallava il browser). Le catene vanno in parallelo qui dentro, ognuna con la propria copia di
mvp/ (così i nomi delle cartelle non si scontrano); i risultati finiscono in <uscita>/<NN>/, uno per lavoro, come gli artifact di prima.
Valori da variabili d'ambiente (URL, CHAIN, MAXP, PDF, FIND, PLACE, MODE) oppure, se vuoti, da mvp/processes/values.json.
FIND = "in scadenza" (esecuzione di ogni giorno): cerca solo le catene con un volantino finito da poco o che finisce entro 3 giorni e senza il
successivo già caricato, in modalità automatica: prima l'anteprima, poi il sito della catena, altrimenti niente (regola di Matteo, 19/12/2026).
    python3 mvp/scripts/lotto_volantini.py <uscita>
    python3 mvp/scripts/lotto_volantini.py --expiring      elenca solo le catene in scadenza
Esce con errore (a fine lotto) se uno scaricamento è fallito."""
import datetime, json, os, pathlib, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

MVP = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(MVP))
import flyer_modes  # noqa: E402
PARALLELI = int(os.environ.get("PARALLELI") or 3)          # 2 CPU: oltre 3 browser insieme si rallentano a vicenda
USCITA = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
COPIE = MVP.parent / ".lavori"                             # dentro il repository: flyer_browser legge il ramo anteprime con git


EXPIRING = "in scadenza"
DAYS_BEFORE, DAYS_AFTER = 3, 10                             # finisce entro 3 giorni; finito da non più di 10 (poi si smette di cercare)


def expiring(today=None, data=None, sources=None):
    """catene da cercare oggi. Un volantino ha già il successivo se un altro della stessa catena finisce dopo e parte intorno alla sua fine:
    un catalogo lungo partito settimane prima (vini, giocattoli) non conta, altrimenti nasconderebbe la scadenza del settimanale."""
    t = today or datetime.date.today()
    if sources is None:
        sources = json.loads((MVP / "chains/flyer-sources.json").read_text())
    if data is None:
        data = [json.loads(f.read_text()) for f in sorted((MVP / "data").glob("*.json"))]
    by, day = {}, datetime.date.fromisoformat
    for d in data:
        if isinstance(d, dict) and d.get("chain") and d.get("end_date"):
            by.setdefault(d["chain"], []).append((day(d.get("start_date") or d["end_date"]), day(d["end_date"])))
    out = []
    for c, L in by.items():
        src = sources.get(c)
        if not isinstance(src, dict) or not [m for m in flyer_modes.configured(src) if m != "pdf"]:
            continue                                        # nessuna fonte da cercare da soli
        fine = [z for a, z in L if t - datetime.timedelta(days=DAYS_AFTER) <= z <= t + datetime.timedelta(days=DAYS_BEFORE)]
        aperti = [z for z in fine if not any(z2 > z and a2 >= z - datetime.timedelta(days=3) for a2, z2 in L)]
        if aperti:
            out.append((min(aperti), c))
    return [c for _, c in sorted(out)]


def valori():
    e = lambda k: (os.environ.get(k) or "").strip().replace("\n", " ")
    mode = e("MODE") or "auto"
    url, chain, pdf, find, place, maxp = e("URL"), e("CHAIN"), e("PDF"), e("FIND"), e("PLACE"), e("MAXP") or "60"
    url = " ".join(u for u in url.split() if u.startswith("http"))          # "-" o spazi = nessun link
    chain = "" if chain == "-" else chain
    if not (url or pdf or find):                           # avvio pianificato: valori salvati dall'Admin
        try:
            s = json.loads((MVP / "processes/values.json").read_text()).get("flyer-browser.yml", {})
        except Exception:
            s = {}
        url, chain, find, maxp = s.get("url", ""), s.get("chain", ""), s.get("find", ""), s.get("max_pages", maxp)
    catene = list(dict.fromkeys(x.strip() for x in re.split(r"\s*,\s*", find) if x.strip()))
    links = url.split()
    if pdf:
        L = [{"url": "", "pdf": pdf, "chain": chain, "place": place, "max": maxp, "mode": ""}]
    else:
        L = [{"url": u, "pdf": "", "chain": chain if len(links) == 1 else "", "place": place, "max": maxp,
              "mode": mode if mode in ("official", "preview") else ""} for u in links]
    return catene, L, mode if mode in ("website", "official", "preview") else ""


def serve_browser(u):                                      # PDF nella pagina (VolantinoPiù) o anteprime scontrinofelice: niente browser
    return bool(u) and ("iperal.volantinopiu" in u or not any(x in u for x in ("volantinopiu", "scontrinofelice")))


installato = False
def browser():
    global installato
    if not installato and not os.environ.get("SENZA_BROWSER"):
        subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"], check=True, stdout=subprocess.DEVNULL)
    installato = True


def lavoro(n, nome, argomenti, limite):
    """un processo flyer_browser.py nella propria copia di mvp/; il suo registro si stampa tutto insieme alla fine"""
    t0, copia = time.time(), COPIE / f"{n:02d}" / "mvp"
    shutil.copytree(MVP, copia, ignore=shutil.ignore_patterns("anteprime", "catalog_img", "off", "__pycache__"))
    try:
        r = subprocess.run([sys.executable, "-u", "flyer_browser.py", *argomenti], cwd=copia, timeout=limite, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        ok, testo = r.returncode == 0, r.stdout
    except subprocess.TimeoutExpired as e:
        testo = e.stdout or ""
        ok, testo = False, (testo.decode(errors="replace") if isinstance(testo, bytes) else testo) + f"\ninterrotto dopo {limite} s"
    if (copia / "anteprime").exists():
        shutil.copytree(copia / "anteprime", USCITA / f"{n:02d}", dirs_exist_ok=True)
    shutil.rmtree(copia.parent, ignore_errors=True)
    print(f"::group::{'OK' if ok else 'ERRORE'} {nome} ({time.time() - t0:.0f} s)\n{testo}\n::endgroup::", flush=True)
    return ok


def chiudi(link, esiti):
    """rosso solo se non si è scaricato nessun volantino; se ne manca qualcuno resta verde, con un avviso per ogni link mancante"""
    persi = [f"{x['chain']} {x['url'] or x['pdf']}".strip() for x, ok in zip(link, esiti) if not ok]
    for p in persi:
        print("::warning title=Volantino non scaricato::" + p.replace("%", "%25"), flush=True)
    if persi and len(persi) == len(esiti):
        sys.exit(f"Nessun volantino scaricato: {len(persi)} non riusciti su {len(esiti)}.")
    if persi:
        print(f"{len(persi)} scaricamenti non riusciti su {len(esiti)}: gli altri sono salvati.", flush=True)


def main():
    if "--expiring" in sys.argv:
        print(", ".join(expiring()) or "Nessuna catena in scadenza."); return
    catene, link, mode = valori()
    if [c.lower() for c in catene] == [EXPIRING]:
        catene, mode = expiring(), ""                      # automatico: anteprima, poi sito della catena, altrimenti niente
        print("Catene in scadenza:", ", ".join(catene) or "nessuna", flush=True)
        if not catene:
            return
    if not catene and not link:
        sys.exit("Nessuna catena, nessun link e nessun PDF.")
    USCITA.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(COPIE, ignore_errors=True)
    if catene:
        if mode != "preview":
            browser()
        with ThreadPoolExecutor(PARALLELI) as ex:
            list(ex.map(lambda x: lavoro(x[0], "cerca " + x[1], ["--trova", x[1], "--solo-cerca", "--mode", mode], 600), enumerate(catene)))
        for f in sorted(USCITA.glob("*/trova-*/*.json")):
            r = json.loads(f.read_text())
            link += [{"url": u, "pdf": "", "chain": r["catena"], "place": "", "max": "60", "mode": r.get("mode", "")} for u in r.get("da_scaricare", [])]
    print("Da scaricare:", len(link), *[x["url"] or x["pdf"] for x in link], sep="\n  ", flush=True)
    if any(serve_browser(x["url"]) for x in link):
        browser()
    with ThreadPoolExecutor(PARALLELI) as ex:
        esiti = list(ex.map(lambda x: lavoro(x[0], f"scarica {x[1]['chain']} {x[1]['url'] or x[1]['pdf']}",
                                            ["--url", x[1]["url"], "--pdf", x[1]["pdf"], "--chain", x[1]["chain"], "--max", str(x[1]["max"]),
                                             "--luogo", x[1]["place"], "--mode", x[1]["mode"]], 900), enumerate(link, len(catene))))
    shutil.rmtree(COPIE, ignore_errors=True)
    chiudi(link, esiti)


if __name__ == "__main__":
    main()
