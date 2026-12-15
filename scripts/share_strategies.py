"""Clone selected custom strategies from a source user to all active tenants (idempotent by name).

Usage:
    PYTHONPATH=. .venv/bin/python scripts/share_strategies.py [--from-user-id 1] [--apply]
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from strategies_store import CustomStrategiesDB  # noqa: E402
from strategies_store import CustomStrategyRecord  # noqa: E402
from users_store import UsersDB  # noqa: E402
from web import state as st  # noqa: E402

DEFAULT_STRATEGY_IDS = (
    "cust_u1_147f7c76",  # 神经动量 4H协同+保本分批
    "cust_u1_81f62ef6",  # 宽距防爆动态网格
    "cust_u1_aed33c51",  # 鳄鱼碎形 4H过滤+保本分批
    "cust_u1_69523de5",  # 顺日线回调快收 (高胜率)
)


def share_strategies_to_tenants(
    users_db: UsersDB,
    strategies_db: CustomStrategiesDB,
    *,
    from_user_id: int = 1,
    strategy_ids: list[str] | tuple[str, ...] = DEFAULT_STRATEGY_IDS,
    apply: bool = False,
) -> dict[str, Any]:
    """Copy ``strategy_ids`` from ``from_user_id`` into every other active user's library."""
    users_db.init_db()
    strategies_db.init_db()

    sources: list[CustomStrategyRecord] = []
    missing_ids: list[str] = []
    for raw_sid in strategy_ids:
        sid = str(raw_sid or "").strip()
        if not sid:
            continue
        rec = strategies_db.get_by_id(sid)
        if rec is None or int(rec.user_id) != int(from_user_id):
            missing_ids.append(sid)
            continue
        sources.append(rec)

    targets = [u for u in users_db.list_users() if u.is_active and int(u.id) != int(from_user_id)]
    actions: list[dict[str, Any]] = []
    created_cnt = 0
    skipped_cnt = 0

    for u in targets:
        existing_names = {r.name.strip() for r in strategies_db.list_by_user(u.id)}
        for src in sources:
            clean_name = src.name.strip()
            if clean_name in existing_names:
                skipped_cnt += 1
                actions.append(
                    {
                        "target_user_id": u.id,
                        "username": u.username,
                        "name": clean_name,
                        "status": "skipped",
                        "new_strategy_id": None,
                    }
                )
                continue

            new_sid: str | None = None
            status = "pending"
            if apply:
                created = strategies_db.create(
                    user_id=u.id,
                    name=src.name,
                    description=src.description,
                    engine_type=src.engine_type,
                    default_timeframe=src.default_timeframe,
                    definition=src.definition,
                )
                new_sid = created.strategy_id
                status = "created"
            created_cnt += 1
            existing_names.add(clean_name)
            actions.append(
                {
                    "target_user_id": u.id,
                    "username": u.username,
                    "name": clean_name,
                    "status": status,
                    "new_strategy_id": new_sid,
                }
            )

    return {
        "source_count": len(sources),
        "missing_ids": missing_ids,
        "target_users": len(targets),
        "created": created_cnt,
        "skipped": skipped_cnt,
        "actions": actions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="将指定自定义策略共享复制到全部其他活跃租户")
    parser.add_argument("--from-user-id", type=int, default=1, help="源用户 ID（默认 1）")
    parser.add_argument(
        "--strategy-ids",
        type=str,
        default=",".join(DEFAULT_STRATEGY_IDS),
        help="逗号分隔的策略 ID 列表",
    )
    parser.add_argument("--apply", action="store_true", help="确认写入数据库（默认仅预览 dry-run）")
    args = parser.parse_args()

    sids = [s.strip() for s in args.strategy_ids.split(",") if s.strip()]
    res = share_strategies_to_tenants(
        st.users_db,
        st.strategies_db,
        from_user_id=args.from_user_id,
        strategy_ids=sids,
        apply=args.apply,
    )

    mode = "执行写入 (--apply)" if args.apply else "预览模式 (dry-run，未改库)"
    print(f"=== 策略共享同步 [{mode}] ===")
    if res["missing_ids"]:
        print(f"提示: 未找到源策略（或不属于 user={args.from_user_id}）: {', '.join(res['missing_ids'])}")
    print(f"源策略 {res['source_count']} 套 -> 目标活跃租户 {res['target_users']} 个")
    for act in res["actions"]:
        if act["status"] == "skipped":
            print(f"  [跳过] user={act['target_user_id']} ({act['username']}): {act['name']}（已存在）")
        elif act["status"] == "created":
            print(f"  [新增] user={act['target_user_id']} ({act['username']}): {act['name']} -> {act['new_strategy_id']}")
        else:
            print(f"  [待复制] user={act['target_user_id']} ({act['username']}): {act['name']}")

    verb = "新增" if args.apply else "待新增"
    print(f"汇总: 目标租户 {res['target_users']} 个 | {verb} {res['created']} 条 | 跳过 {res['skipped']} 条")
    if not args.apply and res["created"] > 0:
        print("如需正式写入，请追加 --apply 参数运行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
