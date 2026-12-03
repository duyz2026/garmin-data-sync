#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""佳明数据本地同步 · 自包含主程序

一句话：把佳明云端的数据搬到你自己电脑，先存原始 JSON，再入库，
       入库分全量/增量两种，最后逐字段比对证明历史没被改动。

设计原则
--------
1. 自包含：只依赖 garminconnect 一个包，不依赖任何项目私有脚本。
2. 无硬编码：所有路径从 config.json 读，所有账号从环境变量读。
3. 先保不丢：原始数据先落到 raw/*.json，入库失败也能重算。
4. 历史零写入：增量模式只 INSERT 新 ID，老记录一个字节都不碰。

用法
----
    python scripts/garmin_sync.py                    # 同步到今天（增量，若已有库）
    python scripts/garmin_sync.py --mode full        # 强制全量重建
    python scripts/garmin_sync.py --to 2026-12-03    # 指定截止日
    python scripts/garmin_sync.py --dry-run          # 只看会做什么，不写文件
    python scripts/garmin_sync.py --check            # 只体检，不拉数据
"""
import argparse
import getpass
import json
import os
import shutil
import sqlite3
import sys
from datetime import date, datetime

try:
    from garminconnect import Garmin
except ImportError:
    sys.exit("缺少 garminconnect，请先运行：pip install garminconnect")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONFIG_PATH = os.path.join(ROOT, "config.json")

# 默认配置：所有路径相对仓库根，可被 config.json 覆盖
DEFAULTS = {
    "data_dir": os.path.join(ROOT, "data"),
    "from_date": "2013-01-01",
    "is_cn": "auto",          # auto / true / false
    "items": ["activities", "resting_hr", "sleep", "steps", "weights"],
}
TOKEN_STORE = os.path.join(os.path.expanduser("~"), ".garminconnect")

# 要拉的端点：名字 -> (garminconnect 方法, 是否按日期范围)
ENDPOINTS = {
    "activities":  ("get_activities_by_date", True),
    "resting_hr":  ("get_rhr_by_date",        True),
    "sleep":       ("get_sleep_by_date",      True),
    "steps":       ("get_daily_steps",        True),
    "weights":     ("get_weight_insights",    False),
}


def hr(title):
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    # data_dir 相对路径按仓库根解析
    if not os.path.isabs(cfg["data_dir"]):
        cfg["data_dir"] = os.path.join(ROOT, cfg["data_dir"])
    return cfg


def mfa_prompt():
    """两步验证：优先读环境变量（无人值守），否则交互式询问。"""
    code = (os.environ.get("GARMIN_MFA_CODE") or "").strip()
    if code:
        return code
    if sys.stdin.isatty():
        return input("请输入邮箱收到的验证码：").strip()
    raise RuntimeError("需要验证码，但当前不是交互终端；请设 GARMIN_MFA_CODE")


def decide_cn(cfg, email):
    # 环境变量（含 .env）优先，其次 config.json，默认 auto
    v = str(os.environ.get("GARMIN_IS_CN") or cfg.get("is_cn", "auto")).lower()
    if v in ("true", "1", "yes"):
        return True
    if v in ("false", "0", "no"):
        return False
    guess = email.lower().endswith(("@qq.com", "@163.com", "@126.com",
                                    "@sina.com", "@foxmail.com"))
    if sys.stdin.isatty():
        hint = "Y" if guess else "N"
        ans = input(f"是中国区佳明账号吗？(Y/N，回车按 {hint})：").strip().lower()
        return (ans == "y") or (ans == "" and guess)
    return guess


def load_dotenv():
    """读取仓库根目录的 .env（若存在），只填进尚未设置的环境变量。
    不依赖第三方包；环境变量优先级高于 .env；.env 已在 .gitignore 中绝不上传。
    """
    env_path = os.path.join(ROOT, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def login(cfg):
    """登录：优先用本机通行证（token），没有再走账号密码。密码只从环境变量/.env 读。"""
    email = os.environ.get("GARMIN_EMAIL", "").strip()
    password = os.environ.get("GARMIN_PASSWORD", "").strip()
    is_cn = decide_cn(cfg, email)

    # ① 已有通行证：免密，最省事
    if os.path.isdir(TOKEN_STORE):
        try:
            for cn in ((is_cn, not is_cn) if is_cn else (is_cn, True)):
                try:
                    g = Garmin(is_cn=cn, prompt_mfa=mfa_prompt)
                    g.login(TOKEN_STORE)
                    print(f"✓ 用本机通行证登录成功（{'中国区' if cn else '国际区'}）")
                    return g
                except Exception as e:
                    print(f"  通行证登录失败（{'中国区' if cn else '国际区'}）：{type(e).__name__}")
        except Exception:
            pass

    # ② 通行证过期或没有：读环境变量里的账号密码
    if not email or not password:
        raise RuntimeError(
            "需要账号密码。请设置环境变量 GARMIN_EMAIL 和 GARMIN_PASSWORD，\n"
            "  或把 .env.example 复制为 .env 并填好（.env 不会被上传）。\n"
            "  密码不会写进本工具的任何文件。"
        )
    g = Garmin(email, password, is_cn=is_cn, prompt_mfa=mfa_prompt)
    g.login(TOKEN_STORE)   # 成功后自动存通行证，下次免密
    print(f"✓ 登录成功，通行证已存到本机（{'中国区' if is_cn else '国际区'}）")
    return g


def fetch(g, key, start, end):
    """拉一个端点。方法名对不上就跳过，不让一项失败拖垮整体。"""
    method_name, by_range = ENDPOINTS[key]
    method = getattr(g, method_name, None)
    if method is None:
        print(f"  [{key}] 跳过：当前 garminconnect 版本没有 {method_name}")
        return None
    try:
        return method(start, end) if by_range else method()
    except Exception as e:
        print(f"  [{key}] 拉取失败：{type(e).__name__} {str(e)[:100]}")
        return None


def dump_raw(raw_dir, key, data):
    """原始数据先落盘，一字不改。这是重算的根。"""
    path = os.path.join(raw_dir, key + ".json")
    if data is None:
        return path, 0
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    n = len(data) if isinstance(data, list) else 1
    return path, n


def activity_rows(data):
    """把活动数组整理成入库行。字段缺失给空值，不强求。"""
    rows = []
    for a in data if isinstance(data, list) else []:
        if not isinstance(a, dict):
            continue
        rows.append({
            "activity_id": str(a.get("activityId") or a.get("activity_id") or ""),
            "start_time":  a.get("startTimeLocal") or a.get("startTime") or "",
            "activity_type": a.get("activityType", {}).get("typeKey", "") if isinstance(a.get("activityType"), dict) else (a.get("activity_type") or "other"),
            "distance_m":  a.get("distance") or 0,
            "duration_s":  a.get("duration") or 0,
            "avg_hr":      a.get("averageHR"),
        })
    return [r for r in rows if r["activity_id"]]


def init_db(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS activity (
        activity_id TEXT PRIMARY KEY, start_time TEXT, activity_type TEXT,
        distance_m REAL, duration_s REAL, avg_hr REAL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS sync_log (
        ts TEXT, mode TEXT, source TEXT, rows INTEGER, note TEXT)""")
    con.commit()
    return con


def write_incremental(con, rows, source):
    """只插入库里还没有的 ID。已有记录一个字段都不更新——历史零写入。"""
    existing = {r[0] for r in con.execute("SELECT activity_id FROM activity")}
    fresh = [r for r in rows if r["activity_id"] not in existing]
    con.executemany("""INSERT INTO activity
        (activity_id,start_time,activity_type,distance_m,duration_s,avg_hr)
        VALUES (:activity_id,:start_time,:activity_type,:distance_m,:duration_s,:avg_hr)""", fresh)
    con.execute("INSERT INTO sync_log VALUES (?,?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), "incremental",
                 source, len(fresh), f"新增 {len(fresh)}，跳过已有 {len(rows)-len(fresh)}"))
    con.commit()
    return len(fresh)


def write_full(con, rows, source):
    """全量重建：先备份旧库（调用方做），再清空活动表重写。"""
    con.execute("DELETE FROM activity")
    con.executemany("""INSERT INTO activity
        (activity_id,start_time,activity_type,distance_m,duration_s,avg_hr)
        VALUES (:activity_id,:start_time,:activity_type,:distance_m,:duration_s,:avg_hr)""", rows)
    con.execute("INSERT INTO sync_log VALUES (?,?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), "full", source,
                 len(rows), "全量重建"))
    con.commit()
    return len(rows)


def backup(path):
    """备份一律用 shutil.copy2 并校验大小——cp 在有些环境会产出 0 字节文件。"""
    if not os.path.exists(path):
        return None
    dst = path + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(path, dst)
    ok = os.path.getsize(dst) == os.path.getsize(path)
    print(f"  备份：{os.path.basename(dst)}  {'✓ 校验一致' if ok else '✗ 大小不一致！'}")
    return dst if ok else None


def verify(snapshot, current, report_path):
    """证据门：比对快照与当前库的历史段，证明老数据没被改动。"""
    import hashlib
    fields = ["start_time", "activity_type", "distance_m", "duration_s", "avg_hr"]
    def load(p):
        if not os.path.exists(p):
            return {}
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        rows = {r[0]: r[1:] for r in con.execute(
            "SELECT activity_id," + ",".join(fields) + " FROM activity")}
        con.close()
        return rows
    old, new = load(snapshot), load(current)
    common = set(old) & set(new)
    changed = {f: sum(1 for k in common if (old[k][i] or "") != (new[k][i] or ""))
               for i, f in enumerate(fields)}
    changed = {f: n for f, n in changed.items() if n}
    gone = len(set(old) - set(new))
    added = len(set(new) - set(old))
    ok = not changed and not gone
    lines = [
        "# 历史比对报告", "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 基准快照：{os.path.basename(snapshot)}",
        f"- 当前库：{os.path.basename(current)}",
        f"- 老记录消失：{gone} 条",
        f"- 新记录增加：{added} 条",
        f"- 字段变化：{changed if changed else '全部 0 条变化'}",
        f"- **结论：{'✓ 历史未被改动' if ok else '✗ 历史有变化，禁止交付'}**",
    ]
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join("  " + l for l in lines))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", default=date.today().isoformat())
    ap.add_argument("--mode", choices=["auto", "full", "incremental"], default="auto")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--no-verify", action="store_true", help="跳过历史比对")
    args = ap.parse_args()

    load_dotenv()          # 若用 .env 方式，先把里面的账号读进环境
    cfg = load_config()
    data_dir = cfg["data_dir"]
    raw_dir = os.path.join(data_dir, "raw")
    db_path = os.path.join(data_dir, "garmin.db")
    os.makedirs(raw_dir, exist_ok=True)

    hr("佳明数据本地同步")
    print(f"  数据目录：{data_dir}")
    print(f"  截止日期：{args.to}    模式：{args.mode}")

    if args.check:
        print(f"  原始目录：{'✓' if os.path.isdir(raw_dir) else '✗'} {raw_dir}")
        print(f"  数据库：  {'✓' if os.path.exists(db_path) else '✗（首次运行会创建）'} {db_path}")
        print(f"  通行证：  {'✓' if os.path.isdir(TOKEN_STORE) else '✗（首次运行会生成）'}")
        print(f"  账号环境变量：{'✓ 已设置' if os.environ.get('GARMIN_EMAIL') else '✗ 未设置'}")
        return 0

    g = login(cfg)
    hr("拉取原始数据")
    blobs = {}
    for key in cfg["items"]:
        data = fetch(g, key, cfg["from_date"], args.to)
        path, n = dump_raw(raw_dir, key, data)
        blobs[key] = data
        print(f"  [{key}] {n} 条 → {os.path.basename(path)}")

    if args.dry_run:
        print("\n--dry-run：原始数据已存，但未写入数据库。")
        return 0

    # 决定模式：库不存在必然全量；否则默认增量（历史零写入）
    mode = args.mode
    if mode == "auto":
        mode = "full" if not os.path.exists(db_path) else "incremental"
    print(f"\n实际入库模式：{mode}")

    if mode == "full":
        backup(db_path)
        con = init_db(db_path)
        rows = activity_rows(blobs.get("activities"))
        write_full(con, rows, "garmin")
        con.close()
        print(f"  全量写入 {len(rows)} 条活动")
    else:
        con = init_db(db_path)
        rows = activity_rows(blobs.get("activities"))
        added = write_incremental(con, rows, "garmin")
        con.close()
        print(f"  增量写入：新增 {added} 条，历史零写入")

    if not args.no_verify and mode == "incremental":
        snaps = sorted(f for f in os.listdir(data_dir) if f.startswith("garmin.db.snapshot-"))
        if snaps:
            hr("证据门：历史逐字段比对")
            verify(os.path.join(data_dir, snaps[-1]), db_path,
                   os.path.join(data_dir, "verify-report.md"))
        else:
            print("\n  提示：未找到基准快照，跳过历史比对。")
            print("  建议固化一份：把 garmin.db 复制为 garmin.db.snapshot-YYYYMMDD")

    hr("完成")
    print(f"  原始数据：{raw_dir}")
    print(f"  数据库：  {db_path}")
    print("  🔴 别忘了把整个数据目录拷两份到不同的移动硬盘。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
