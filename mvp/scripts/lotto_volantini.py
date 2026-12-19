"""Cerca e scarica i volantini in UN solo lavoro di GitHub Actions (prima erano 4 fasi con un lavoro per catena e uno per volantino:
ogni lavoro è arrotondato al minuto e reinstallava il browser). Le catene vanno in parallelo qui dentro, ognuna con la propria copia di
mvp/ (così i nomi delle cartelle non si scontrano); i risultati finiscono in <uscita>/<NN>/, uno per lavoro, come gli artifact di prima.
Valori da variabili d'ambiente (URL, CHAIN, MAXP, PDF, FIND, PLACE, MODE) oppure, se vuoti, da mvp/processes/values.json.
    python3 mvp/scripts/lotto_volantini.py <uscita>
Esce con errore (a fine lotto) se uno scaricamento è fallito."""
import json, os, pathlib, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

MVP = pathlib.Path(__file__).resolve().parent.parent
PARALLELI = int(os.environ.get("PARALLELI") or 3)          # 2 CPU: oltre 3 browser insieme si rallentano a vicenda
USCITA = pathlib.Path(sys.argv[1]).resolve()
COPIE = MVP.parent / ".lavori"                             # dentro il repository: flyer_browser legge il ramo anteprime con git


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


def main():
    catene, link, mode = valori()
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
    if not all(esiti):
        sys.exit(f"{esiti.count(False)} scaricamenti non riusciti su {len(esiti)} (gli altri vengono salvati lo stesso).")


if __name__ == "__main__":
    main()
