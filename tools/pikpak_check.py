"""PikPak 链路自检工具。

用途：在没有番剧订阅、也不动生产队列的情况下，用一条磁力链验证
「登录 → 取文件夹 → 提交离线任务 → 轮询完成 → 取直链 → 清理」整条链路。

用法：
    .venv/bin/python -m tools.pikpak_check                 # 只检查登录与配额
    .venv/bin/python -m tools.pikpak_check --magnet "magnet:?xt=urn:btih:..."
    .venv/bin/python -m tools.pikpak_check --token "<encoded_token>"
    .venv/bin/python -m tools.pikpak_check --magnet "..." --keep   # 不删云端文件

凭据来源优先级：--token > config.local.json 的 pikpak_username/password > data/pikpak_token.json
"""
import argparse
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from loguru import logger  # noqa: E402

from services.pikpak_service import PikPakService  # noqa: E402


def _load_config() -> dict:
    for name in ("config.local.json", "config.json"):
        if os.path.exists(name):
            try:
                with open(name, "r", encoding="utf-8-sig") as f:
                    return json.load(f)
            except Exception:
                logger.warning(f"配置文件解析失败 | path={name}")
    return {}


async def main() -> int:
    parser = argparse.ArgumentParser(description="PikPak 链路自检")
    parser.add_argument("--token", default="", help="浏览器导出的 encoded_token")
    parser.add_argument("--magnet", default="", help="测试用磁力链")
    parser.add_argument(
        "--keepshare", default="", help="Mikan 行里的在线观看链接，测分享转存"
    )
    parser.add_argument("--timeout", type=int, default=900, help="轮询超时秒数")
    parser.add_argument("--keep", action="store_true", help="保留云端文件，不删除")
    args = parser.parse_args()

    cfg = _load_config()
    svc = PikPakService(
        (cfg.get("pikpak_username") or "").strip(),
        (cfg.get("pikpak_password") or "").strip(),
    )

    ok = False
    if args.token:
        ok = await svc.set_encoded_token(args.token)
        print(f"[1] token 登录：{'成功' if ok else '失败'}")
    else:
        ok = await svc.login()
        print(f"[1] 登录：{'成功' if ok else '失败'}")
    if not ok:
        print("    没有可用凭据。先在 /pikpak_set_token 或 config.local.json 里配好。")
        return 2

    quota = await svc.quota()
    if quota:
        used = quota.get("quota", {}).get("usage", "?")
        total = quota.get("quota", {}).get("limit", "?")
        print(f"[2] 空间：已用 {used} / 总 {total}")
    else:
        print("[2] 空间：读取失败（不影响后续测试）")

    folder = await svc.ensure_folder()
    print(f"[3] 文件夹：{folder or '创建失败'}")

    if args.keepshare:
        share = await svc.resolve_share_link(args.keepshare)
        print(f"[4] 分享解析：{share or '失败'}")
        if not share:
            return 2
        fid, name = await svc.save_share_to_drive(share, folder)
        print(f"[5] 转存结果：file_id={fid or '-'} name={name or '-'}")
        if not fid:
            return 2
        url = await svc.get_download_url(fid)
        print(f"[6] 直链：{'拿到' if url else '为空'}")
        if not args.keep:
            print(f"[7] 清理云端文件：{'成功' if await svc.delete_file(fid) else '失败'}")
        await svc.close()
        return 0 if url else 2

    if not args.magnet:
        print("未提供 --magnet 或 --keepshare，只验证到登录与文件夹。")
        return 0

    task_id, file_id = await svc.offline_download(args.magnet)
    print(f"[4] 提交任务：task_id={task_id or '-'} file_id={file_id or '-'}")
    if not task_id and not file_id:
        print("    提交失败，看上面的日志。")
        return 2

    done, fid = await svc.wait_for_completion(task_id, file_id, timeout=args.timeout)
    print(f"[5] 下载完成：{done} file_id={fid or '-'}")
    if not done:
        return 2

    name = svc.last_name
    url = await svc.get_download_url(fid)
    print(f"[6] 直链：{'拿到' if url else '为空'} 名称={name or '-'}")
    if url:
        print(f"    {url[:100]}{'…' if len(url) > 100 else ''}")

    if not args.keep:
        deleted = await svc.delete_file(fid)
        print(f"[7] 清理云端文件：{'成功' if deleted else '失败'}")
    else:
        print("[7] 已保留云端文件")

    await svc.close()
    return 0 if (done and url) else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
