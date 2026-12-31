"""Quaty – carica su Cloudflare R2 (bucket quaty-flyer-images) i riquadri delle offerte messi sul ramo temporaneo "crops".
Gira solo nel repository pubblico quaty-volantini (processo "Riquadri su R2"), dove i minuti di GitHub Actions sono gratis.

  python3 crops_upload.py <cartella con catena/chiave.webp>

Carica solo ciò che manca o è diverso, poi rilegge l'elenco del bucket: esce con errore se manca anche un solo file. Non cancella nulla.
Secret: R2_ACCOUNT_ID, R2_IMAGES_ACCESS_KEY_ID, R2_IMAGES_SECRET_ACCESS_KEY (token limitato a quaty-flyer-images)."""
import hashlib, os, re, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BUCKET, FOLDER, SITE = "quaty-flyer-images", "offer-crops", "https://images.quaty.app"
NAME = re.compile(r"^[a-z0-9-]+/[0-9a-f]{12}\.webp$")
VARS = ("R2_ACCOUNT_ID", "R2_IMAGES_ACCESS_KEY_ID", "R2_IMAGES_SECRET_ACCESS_KEY")


def read(base):
    """{chiave su R2: contenuto}; si ferma se c'è un file che non è un riquadro"""
    out = {}
    for f in sorted(p for p in Path(base).rglob("*") if p.is_file() and ".git" not in p.parts):
        k, b = f.relative_to(base).as_posix(), f.read_bytes()
        if f.is_symlink() or not NAME.match(k) or b[:4] != b"RIFF" or b[8:12] != b"WEBP":
            sys.exit(f"::error::{k}: non è un riquadro, non carico nulla")
        out[f"{FOLDER}/{k}"] = b
    return out


def client():
    miss = [v for v in VARS if not os.environ.get(v, "").strip()]
    if miss:
        sys.exit("::error::Mancano questi Secret in quaty-volantini → Settings → Secrets and variables → Actions: " + ", ".join(miss))
    account = re.search(r"[0-9a-f]{32}", os.environ["R2_ACCOUNT_ID"])       # va bene anche l'indirizzo S3 intero
    if not account:
        sys.exit("::error::R2_ACCOUNT_ID non valido: sono 32 caratteri tra cifre e lettere a-f")
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=f"https://{account[0]}.r2.cloudflarestorage.com", region_name="auto",
                        aws_access_key_id=os.environ[VARS[1]].strip(), aws_secret_access_key=os.environ[VARS[2]].strip(),
                        config=Config(max_pool_connections=24, retries={"max_attempts": 5}))


def stored(s3):
    """{chiave: impronta MD5} dei riquadri già nel bucket"""
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=FOLDER + "/")
    return {o["Key"]: o["ETag"].strip('"') for p in pages for o in p.get("Contents", [])}


def upload(files, s3):
    """carica ciò che manca; restituisce (caricati, ancora mancanti o diversi)"""
    md5 = {k: hashlib.md5(b).hexdigest() for k, b in files.items()}
    have = stored(s3)
    todo = [k for k in files if have.get(k) != md5[k]]
    with ThreadPoolExecutor(16) as ex:
        list(ex.map(lambda k: s3.put_object(Bucket=BUCKET, Key=k, Body=files[k], ContentType="image/webp"), todo))
    have = stored(s3)
    return len(todo), [k for k in files if have.get(k) != md5[k]]


def main(base):
    s3, files = client(), read(base)
    if not files:
        sys.exit("::error::Nessun riquadro sul ramo crops")
    n, miss = upload(files, s3)
    print(f"riquadri: {len(files)}, caricati ora: {n}, già presenti: {len(files) - n}, mancanti: {len(miss)}")
    if miss:
        sys.exit("::error::Mancano su R2: " + ", ".join(miss[:10]))
    for k in list(files)[:: max(1, len(files) // 5)][:5]:                      # e si vedono davvero dal sito
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{SITE}/{k}", headers={"User-Agent": "quaty-crops"}), timeout=30) as r:
                ok = r.read() == files[k]
        except Exception as e:
            ok = False
            print(f"{k}: {e}")
        if not ok:
            print(f"::warning::{SITE}/{k}: controllo dal web non riuscito (il file nel bucket c'è)")


if __name__ == "__main__":
    main(sys.argv[1]) if len(sys.argv) == 2 else sys.exit(__doc__)
