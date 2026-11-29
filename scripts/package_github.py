"""Build the public repository ZIP without copying local runs or dependencies."""
import argparse
import csv
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "backend": {".py"},
    "docs": {".md"},
    "scripts": {".py"},
    "static": {".html", ".css", ".js"},
    "tests": {".py"},
}
ROOT_FILES = (".env.example", ".gitignore", "AGENTS.md", "README.md", "app.py",
              "requirements.txt", "research_grading.html")
DATASETS = (
    "dev/dev_12_cases.json", "exploratory/exp_10_cases.json", "formal/formal_36_cases.json",
    "protocol/case_review.csv", "protocol/exploratory_v2.json", "protocol/formal_v2.json",
    "protocol/schemes.json", "protocol/lock12.draft.json", "protocol/lock18.draft.json",
    "protocol/lock36.draft.json", "protocol/lockexploratory.draft.json",
)
HISTORICAL_RESULTS = (
    "dev_fixed.json", "dev_live_lite_controls.json", "dev_live_lite.json", "dev_live_probe.json",
    "exploratory_fixed.json", "exploratory_real_embeddings_sample.json", "exploratory_real_embeddings.json",
    "formal_fixed.json", "protocol_history_probe_20261128.json", "protocol_pilot_20261128.json",
)
PRIVATE_TEXT = re.compile(
    rb"AIza[\w-]{31,}|gsk_[A-Za-z0-9]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{30,}|"
    rb"[A-Z]:[/\\]Users[/\\]", re.ASCII
)


def release_paths():
    paths = set(map(Path, ROOT_FILES))
    paths.update(Path("datasets") / name for name in DATASETS)
    paths.update(Path("research_results") / name for name in HISTORICAL_RESULTS)
    for folder, extensions in SOURCES.items():
        for path in (ROOT / folder).rglob("*"):
            relative = path.relative_to(ROOT)
            if path.is_file() and path.suffix in extensions and not any(
                part.startswith((".", "__")) for part in relative.parts if part != path.name
            ):
                paths.add(relative)
    for path in sorted(paths):
        source = ROOT / path
        if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(ROOT):
            raise ValueError(f"Invalid release path: {path}")
        yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "Mori_GitHub.zip")
    args = parser.parse_args()
    paths = list(release_paths())
    review = ROOT / "datasets/protocol/case_review.csv"
    with review.open(encoding="utf-8-sig", newline="") as source:
        if any(any(row[key].strip() for key in ("評分者A", "評分者B", "裁定", "備註"))
               for row in csv.DictReader(source)):
            raise SystemExit("評分驗收表已有私人紀錄。請將實填檔另存至本機研究封存區，原路徑使用空白範本。")
    stage = args.output.with_suffix(".zip.writing")
    for path in paths:
        if PRIVATE_TEXT.search((ROOT / path).read_bytes()):
            raise SystemExit(f"交付清單中有疑似金鑰或本機使用者路徑：{path}")
    with ZipFile(stage, "w", compression=ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(ROOT / path, path.as_posix())
    with ZipFile(stage) as archive:
        if archive.testzip() is not None:
            raise SystemExit("ZIP 驗證失敗")
    stage.replace(args.output)
    print(f"{len(paths)} files: {args.output}")


if __name__ == "__main__":
    main()
