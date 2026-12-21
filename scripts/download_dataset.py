"""Fetch the official dataset and extract safely into the project."""
from pathlib import Path
import urllib.request
import zipfile
import hashlib

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
URL = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
EXPECTED = {"README.md", "restaurants.json", "restaurants.csv", "dishes.json", "dishes.csv", "intents.json"}
EXPECTED_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"

def main():
    RAW.mkdir(parents=True, exist_ok=True)
    archive = RAW / "twiggy_genie_v1.zip"
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=60) as response:
            content = response.read(5_000_000)
        if hashlib.sha256(content).hexdigest() != EXPECTED_SHA256:
            raise ValueError("Downloaded archive does not match the official dataset checksum")
        archive.write_bytes(content)
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    if checksum != EXPECTED_SHA256:
        raise ValueError("Existing archive does not match the official dataset checksum")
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
    print("SHA-256:", checksum)

if __name__ == "__main__":
    main()
