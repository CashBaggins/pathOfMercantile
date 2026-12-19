"""Laptop OCR recovery. The default mode only inspects package metadata."""
import argparse
import importlib.metadata as metadata
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
PACKAGES = ("docstrange", "watchdog", "numpy", "torch")


def versions(paths=None):
    found = {}
    for dist in metadata.distributions(**({} if paths is None else {"path": paths})):
        name = (dist.metadata.get("Name") or "").lower()
        if name in PACKAGES:
            found.setdefault(name, dist.version)
    return found


def describe(packages):
    return "  ".join(f"{key}={packages.get(key, '-')}" for key in PACKAGES)


def roots():
    home = Path.home()
    yield home, 1
    for drive in (Path("D:/"), Path("C:/"), home, home / "Documents", home / "Desktop"):
        for name in ("dev", "github", "projects", "repos", "venvs", "envs",
                     ".venvs", ".virtualenvs", "PycharmProjects", "source/repos"):
            yield drive / name, 4
    yield Path("D:/"), 1
    yield Path("D:/mercantile_processing"), 2
    yield Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")) / "Programs/Python", 1
    yield home / "AppData/Local/pypoetry/Cache/virtualenvs", 1
    yield home / ".conda/envs", 1
    for base in (home, Path("D:/"), Path("C:/"), Path("C:/ProgramData")):
        for folder in ("miniconda3", "anaconda3", "miniforge3"):
            yield base / folder, 0
            yield base / folder / "envs", 1


def candidates(root, depth):
    try:
        if root.stat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return
        if (root / "pyvenv.cfg").is_file() or (root / "python.exe").is_file():
            exe = root / "Scripts/python.exe" if (root / "pyvenv.cfg").is_file() else root / "python.exe"
            if exe.is_file():
                yield exe, root / "Lib/site-packages"
            return
        if depth > 0:
            for child in root.iterdir():
                if child.name.lower() not in {".git", "node_modules", "__pycache__", "site-packages",
                                             "build", "dist", "vendor", "appdata"} and child.is_dir():
                    yield from candidates(child, depth - 1)
    except OSError:
        return


def find(extra):
    current = versions()
    print("Current:", sys.executable, sys.version.split()[0], flush=True)
    print(describe(current), flush=True)
    seen = {Path(sys.executable)}
    matches = []
    if current.get("numpy", "").startswith("1.") and "docstrange" in current and "watchdog" in current:
        matches.append(Path(sys.executable))
    for root, depth in [*roots(), *((path, 4) for path in extra)]:
        for exe, packages in candidates(root, depth):
            if exe in seen:
                continue
            seen.add(exe)
            if not (packages / "docstrange").exists() and not any(packages.glob("docstrange-*.dist-info")):
                continue
            installed = versions([str(packages)])
            print("Found:", exe, describe(installed))
            if installed.get("numpy", "").startswith("1.") and "watchdog" in installed:
                matches.append(exe)
    if matches:
        print("NumPy 1.x OCR candidate(s). Run one familiar interpreter in PowerShell:")
        for exe in matches:
            print("& '" + str(exe).replace("'", "''") + r"' .\ocr_watchdog.py")
    else:
        print("No NumPy 1.x OCR candidate found in the checked locations.")
        if can_try_overlay(current):
            print(r"Optional isolated NumPy trial with this Python: python .\find_ocr.py --numpy1")


def can_try_overlay(current):
    return (sys.version_info[:2] in ((3, 9), (3, 10), (3, 11), (3, 12))
            and "docstrange" in current and "watchdog" in current
            and current.get("numpy", "").startswith("2."))


def trial():
    if not can_try_overlay(versions()) or not (HERE / "league.json").is_file() or not (HERE / "ocr_watchdog.py").is_file():
        raise SystemExit("Requires the staged league folder and Python 3.9-3.12 with DocStrange, watchdog and NumPy 2.")
    # Use a disposable wheel directory. Never replace packages in the working interpreter.
    with tempfile.TemporaryDirectory(prefix="ascan-numpy-") as target:
        subprocess.run([sys.executable, "-m", "pip", "--isolated", "install", "--only-binary=:all:",
                        "--no-deps", "--target", target, "numpy==1.26.4"], check=True)
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (target, env.get("PYTHONPATH"))))
        subprocess.run([sys.executable, "-c", "import numpy; print('OCR NumPy:', numpy.__version__); "
                        "raise SystemExit(numpy.__version__ != '1.26.4')"], env=env, cwd=HERE, check=True)
        try:
            return subprocess.call([sys.executable, str(HERE / "ocr_watchdog.py")], env=env, cwd=HERE)
        except KeyboardInterrupt:
            return 130


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="*", type=Path, help="Additional local project folders to inspect")
    parser.add_argument("--numpy1", action="store_true", help="Temporarily install a separate NumPy wheel and start OCR")
    args = parser.parse_args()
    if args.numpy1:
        sys.exit(trial())
    find(args.folders)
