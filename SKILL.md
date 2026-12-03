---
name: garmin-data-sync
description: 把佳明（Garmin）运动与健康数据同步到本机、只写增量、并用逐字段比对证明历史未被改动。当用户说「同步佳明数据」「佳明更新一版」「把手表数据搬回来」「库里数据旧了」「只写增量」时使用。自包含，只依赖 garminconnect。
agent_created: true
---

# 佳明数据本地同步

## 解决什么

佳明原始数据在云端，本机库是副本，副本不会自己变新。本技能把云端数据搬到本机，
先存原始 JSON，再入库；入库默认增量（历史零写入），最后逐字段比对证明历史没被改动。

## 分角色

| 角色 | 做什么 |
|---|---|
| 操作人 | 填账号、选数据目录、把库拷两份、最后点头 |
| 智能体（你） | 判断模式、核对报告、决定清理 |
| 软件工具（脚本） | 拉数据、入库、比对，机械执行 |

## 快速流程

```bash
python scripts/garmin_sync.py --check      # 体检，只读
python scripts/garmin_sync.py --dry-run    # 预演
python scripts/garmin_sync.py              # 正式跑（已有库自动增量）
```

关键参数：`--mode full|incremental|auto`｜`--to YYYY-MM-DD`｜`--no-verify`｜`--check`

## 两条铁律

1. **先保不丢**：原始数据先落 `data/raw/*.json`，入库失败也能重算。
2. **历史零写入**：默认增量只 INSERT 新 ID；人工核验过的结论机器不许覆盖。
   要改处理规则才用 `--mode full`，会先自动备份。

## 你的边界

- 能判断模式、读比对报告、决定清理；**不能**替人保管密码、改原始数据、上传数据。
- 证据门结论为 ✗ 时禁止交付。
- 清理判据见 `docs/FOR_AI.md`；原始 JSON 和快照永不删。

## 出错对照表

| 报错 | 处理 |
|---|---|
| 缺少 garminconnect | `pip install garminconnect` |
| 需要账号密码 | 让人设 `GARMIN_EMAIL` / `GARMIN_PASSWORD` |
| 需要验证码 | 设 `GARMIN_MFA_CODE` 或交互输入 |
| 通行证登录失败 | 已自动回退账号密码，重登一次 |
| 某项拉取失败 | 单独跳过，检查 garminconnect 版本 |

## 详细文档

- 给人看：`README.md`
- 给智能体：`docs/FOR_AI.md`
- 方法论：`docs/METHOD.md`
