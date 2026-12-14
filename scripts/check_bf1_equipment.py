"""Offline check for operator-managed images. Run in a development environment."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="检查 BF1 本地装备索引与图片")
    parser.add_argument("assets", type=Path, help="BATTLEFIELD_IMAGE_ASSETS_DIR")
    args = parser.parse_args()

    import nonebot

    nonebot.init(driver="~websockets", _env_file=(), log_level="WARNING")
    from nonebot_plugin_battlefield.rendering.assets import MAX_LOCAL, _read_file
    from nonebot_plugin_battlefield.rendering.equipment import LOCAL_FILES, read_index

    folder = args.assets / "equipment"
    try:
        mapping = read_index(folder)
    except FileNotFoundError:
        mapping = {}
    except (OSError, ValueError, RecursionError):
        parser.error("index.json 格式错误、路径不安全或无法读取")
    names = set(mapping.values())
    for name in LOCAL_FILES:
        if (folder / name).exists():
            names.add(name)
    failures = 0
    for name in sorted(names):
        try:
            _read_file(folder / name, MAX_LOCAL)
        except (ValueError, OSError):
            print("缺失或无法解码", name)
            failures += 1
    print(f"映射 {len(mapping)} 条，图片通过 {len(names) - failures}/{len(names)}")
    return int(bool(failures or not names))


if __name__ == "__main__":
    raise SystemExit(main())
