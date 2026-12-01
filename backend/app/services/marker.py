"""界桩标识领域服务：界桩可作为巡护路线的途经点。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class MarkerService(BaseModuleService):
    MODULE = "marker"
    ENTITY = "界桩"
    OPERATION_TERM = "登记界桩"
    ACTION_HOLD = None
    LIST_FIELDS = ["界桩编号", "桩号", "经纬度", "设置位置", "设置日期", "维护状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["界桩编号", "经纬度", "设置日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记界桩": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def add_to_route(self, marker_id: int, route_id: int) -> bool:
        """将界桩添加为巡护路线的途经点。"""
        marker = store.find(self.MODULE, marker_id)
        route = store.find("patrol_route", route_id)
        if marker is None or route is None:
            return False
        store.link_marker_to_route(marker_id, route_id)
        return True