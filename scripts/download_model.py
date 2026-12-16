"""Скачивает веса openbmb/VoxCPM2 в models/VoxCPM2."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="openbmb/VoxCPM2")
    parser.add_argument("--local-dir", default=str(ROOT / "models" / "VoxCPM2"))
    args = parser.parse_args()
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print(
            "Сначала установите зависимости: "
            r".venv\Scripts\python.exe -m pip install huggingface_hub",
            file=sys.stderr,
        )
        return 1
    local_dir = Path(args.local_dir)
    local_dir.mkdir(parents=True, exist_ok=True)
    print(f"Скачиваю {args.repo} → {local_dir}")
    snapshot_download(
        repo_id=args.repo,
        local_dir=str(local_dir),
        local_dir_use_symlinks=False,
    )
    print("Готово.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
