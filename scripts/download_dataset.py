"""Fetch the official dataset and extract safely into the project."""
from pathlib import Path
import urllib.request
import zipfile
import hashlib

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
URL = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
EXPECTED = {"README.md", "restaurants.json", "restaurants.csv", "dishes.json", "dishes.csv", "intents.json"}

def main():
    RAW.mkdir(parents=True, exist_ok=True)
    archive = RAW / "twiggy_genie_v1.zip"
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=60) as response:
            archive.write_bytes(response.read(5_000_000))
    with zipfile.ZipFile(archive) as z:
        names = {x.filename for x in z.infolist() if not x.is_dir()}
        if names != {"twiggy_genie_v1/" + n for n in EXPECTED}:
            raise ValueError("Unexpected archive contents")
        if sum(x.file_size for x in z.infolist()) > 10_000_000:
            raise ValueError("Unexpected dataset size")
        for name in sorted(names):
            target = RAW / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
    print("Dataset extracted:", RAW)
    print("SHA-256:", hashlib.sha256(archive.read_bytes()).hexdigest())

if __name__ == "__main__":
    main()
