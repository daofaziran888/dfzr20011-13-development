"""离线同步领域服务：真实实现离线队列，处理断网回传数据。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.marker_review import MarkerReviewService, ReviewError
from app.store import store

# 这几类离线数据要按业务规则入库（幂等、留档、迟到更正），不能直接追加。
REVIEW_MODULES = ("marker_batch", "marker_check", "marker_route_change")


class OfflineSyncService(BaseModuleService):
    MODULE = "offline_sync"
    ENTITY = "同步队列"
    OPERATION_TERM = "触发同步"
    ACTION_HOLD = None
    LIST_FIELDS = ["同步类型", "数据条数", "创建时间", "完成时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["同步类型", "数据条数", "创建时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"触发同步": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def receive_offline_batch(self, batch_data: list[dict[str, Any]]) -> dict[str, Any]:
        """接收离线批量数据：按模块分类暂存，逐条写入目标模块。

        `items` 与入参 batch 一一对应（第 i 项就是第 i 条队列数据），
        这样两台设备交错回传时，客户端仍能按队列项认领各自的回复。
        """
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        results: dict[str, Any] = {
            "received": len(batch_data), "synced": 0, "failed": 0, "errors": [],
            "items": [None] * len(batch_data),
        }
        review = MarkerReviewService()

        # 按模块分组，跳过无效项
        positions: dict[str, list[int]] = {}
        for index, item in enumerate(batch_data):
            module_name = item.get("_module", "")
            if not module_name:
                results["failed"] += 1
                results["errors"].append("缺少 _module 字段")
                results["items"][index] = {"ok": False, "index": index, "module": "",
                                           "message": "缺少 _module 字段"}
                continue
            if module_name not in store.module_names():
                results["failed"] += 1
                results["errors"].append(f"未知模块 {module_name}")
                results["items"][index] = {"ok": False, "index": index, "module": module_name,
                                           "message": f"未知模块 {module_name}"}
                continue
            if module_name in REVIEW_MODULES:
                # 界桩核对数据逐条按业务规则处理：重复回执不重复入库。
                outcome = review.handle_offline_item(item)
                outcome["index"] = index
                results["items"][index] = outcome
                if outcome["ok"]:
                    results["synced"] += 1
                else:
                    results["failed"] += 1
                    results["errors"].append(outcome["message"])
                continue
            positions.setdefault(module_name, []).append(index)

        # 逐模块写入（每个模块一个独立事务）
        cross_links = []  # [(module_name, entry_id, route_id)]
        for module_name, indexes in positions.items():
            items = [batch_data[index] for index in indexes]
            try:
                with store.edit(module_name):
                    rows = store.rows(module_name)
                    for position, item in zip(indexes, items):
                        values = {k: v for k, v in item.items() if not k.startswith("_")}
                        new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
                        entry = {"id": new_id, "status": "草稿", "pending": True, "abnormal": False}
                        entry.update(values)
                        for field in ["登记编号", "负责人", "生效版本", "备注说明"]:
                            if field not in entry:
                                entry[field] = f"离线同步-{new_id}"
                        rows.append(entry)
                        results["synced"] += 1
                        results["items"][position] = {
                            "ok": True, "index": position, "module": module_name,
                            "action": module_name, "id": new_id, "status": entry["status"],
                            "message": f"{module_name} 已入库 {new_id}",
                        }
                        route_id = item.get("_route_id")
                        if route_id:
                            cross_links.append((module_name, new_id, route_id))
            except Exception as e:
                results["failed"] += len(items)
                results["errors"].append(f"写入 {module_name} 失败：{str(e)}")
                for position in indexes:
                    results["items"][position] = {
                        "ok": False, "index": position, "module": module_name,
                        "message": f"写入 {module_name} 失败：{str(e)}",
                    }

        # 跨模块关联（在事务外进行）
        for module_name, entry_id, route_id in cross_links:
            try:
                if module_name == "water_sample":
                    store.link_sample_to_route(entry_id, route_id)
                elif module_name == "species":
                    store.link_species_to_route(entry_id, route_id)
            except Exception as e:
                results["errors"].append(f"关联失败 {module_name}:{entry_id}->{route_id}: {str(e)}")

        # 记录同步日志
        with store.edit(self.MODULE):
            sync_rows = store.rows(self.MODULE)
            sync_id = max((int(r.get("id", 0)) for r in sync_rows), default=0) + 1
            sync_record = {
                "id": sync_id,
                "status": "已确认",
                "pending": False,
                "abnormal": results["failed"] > 0,
                "同步类型": "批量回传",
                "数据条数": str(len(batch_data)),
                "创建时间": now,
                "完成时间": now,
                "登记编号": f"OFFL-{sync_id:04d}",
                "负责人": "离线客户端",
                "生效版本": "v1.0",
                "备注说明": f"同步成功{results['synced']}条，失败{results['failed']}条",
            }
            sync_rows.append(sync_record)
            results["sync_id"] = sync_id

        return results

    def get_pending_syncs(self) -> list[dict[str, Any]]:
        """获取等待同步的队列。"""
        rows = store.rows(self.MODULE)
        return [r for r in rows if r.get("status") in ("草稿", "待确认")]

    def get_latest_syncs(self, limit: int = 10) -> list[dict[str, Any]]:
        """获取最近的同步记录。"""
        rows = store.rows(self.MODULE)
        confirmed = [r for r in rows if r.get("status") == "已确认"]
        return sorted(confirmed, key=lambda r: r.get("创建时间", ""), reverse=True)[:limit]